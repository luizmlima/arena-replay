"""Local-only API prototype. Do not expose to the public internet."""
from contextlib import asynccontextmanager, ExitStack
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from typing import Literal
from uuid import UUID, uuid4
import logging
import os
import time

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, UUID4

from backend.pix_webhook import valid_signature
from backend.orders import OrderCapacity, OrderConflict, OrderStore
from backend.pix_sandbox import PixService, PixError, require_sandbox, MARKER, AMOUNT_CENTS
from backend.public_security import (PublicGuard, private_file, safe_validation_error,
                                     preview_capacity, PREVIEW_TTL_SECONDS)
from backend.fulfillment import Tickets, filenames, worker, worker_lease
from recorder.catalog import CatalogError, export_ranges, load_catalog, select_range, utc
from recorder.continuous import ARENA_ZONE, COURTS
from video_worker import ClipRange, generate_preview
from recorder.storage_lock import StorageBusy, storage_lock

log = logging.getLogger(__name__)


class TimeRange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start: datetime
    end: datetime


class QuoteRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['replay', 'full_hour'] = 'replay'
    ranges: list[TimeRange] = Field(min_length=1, max_length=30)


class OrderRequest(QuoteRequest):
    model_config = ConfigDict(extra='forbid')
    delivery: Literal['combined', 'individual', 'both'] = 'combined'


def create_app(storage: Path = Path('storage'), *, test_payments: bool | None = None,
               public_mode: bool | None = None, pix_provider=None, pix_webhook_secret: str | None = None) -> FastAPI:
    storage = Path(storage).resolve()
    enabled = os.getenv('ARENA_TEST_PAYMENTS') == '1' if test_payments is None else test_payments
    public_mode = os.getenv('ARENA_PUBLIC_MODE') == '1' if public_mode is None else public_mode
    if public_mode and enabled:
        raise RuntimeError('Public mode cannot be combined with simulated payments.')
    pix_enabled = pix_provider is not None
    if pix_enabled:
        if enabled or public_mode:
            raise RuntimeError('Pix sandbox cannot be combined with public or simulated mode')
        require_sandbox(storage)
    elif (storage / MARKER).exists():
        raise RuntimeError('Sandbox storage requires explicit Pix sandbox mode')
    if pix_webhook_secret and not pix_enabled:
        raise RuntimeError('Webhook secret requires sandbox mode')
    fulfill_enabled = enabled or pix_enabled
    pix = None
    tickets = Tickets()

    @asynccontextmanager
    async def lifespan(app):
        # Acquire ownership before recovering interrupted jobs; a second API
        # instance must never reset jobs that an active worker still owns.
        nonlocal pix
        with ExitStack() as owner:
            if fulfill_enabled:
                owner.enter_context(worker_lease(storage))
            with storage_lock(storage):
                store = order_store()
                if pix_enabled:
                    pix = PixService(store, pix_provider)
                    pix.recover()
                if fulfill_enabled:
                    store.recover_interrupted()
            if not fulfill_enabled:
                yield
                return
            stop = Event()
            thread = Thread(target=worker, args=(storage, store, stop), daemon=True)
            thread.start()
            reconciliation = Thread(target=pix.loop, args=(storage, stop), daemon=True) if pix is not None else None
            if reconciliation:
                reconciliation.start()
            try:
                yield
            finally:
                stop.set()
                thread.join()
                if reconciliation:
                    reconciliation.join()

    app = FastAPI(title='Arena Replay', version='0.3.0', description='Local prototype. Test payments only; never expose to the public internet.', lifespan=lifespan,
                  docs_url=None if public_mode else "/docs",
                  redoc_url=None if public_mode else "/redoc",
                  openapi_url=None if public_mode else "/openapi.json")

    class StorageMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope['type'] != 'http' or not scope['path'].startswith('/api/'):
                await self.app(scope, receive, send)
                return
            # ASGI-level guard lasts through streaming FileResponse, not just endpoint return.
            with ExitStack() as stack:
                try:
                    stack.enter_context(storage_lock(storage))
                except StorageBusy:
                    response = JSONResponse({'detail': 'Maintenance in progress. Please retry.'}, status_code=503,
                                            headers={'Retry-After': '5'})
                    await response(scope, receive, send)
                    return
                await self.app(scope, receive, send)

    app.add_exception_handler(RequestValidationError, safe_validation_error)
    app.add_middleware(StorageMiddleware)
    app.add_middleware(PublicGuard, public_mode=public_mode)
    previews = storage / 'previews' / 'api'
    preview_lock = Lock()
    # Initialize the store only once per app, even on concurrent first requests.
    # The store opens a separate SQLite connection for each operation.
    store_lock = Lock()
    cached_store: OrderStore | None = None

    def order_store() -> OrderStore:
        nonlocal cached_store
        with store_lock:
            if cached_store is None:
                cached_store = OrderStore(storage / 'database' / 'orders.sqlite3')
            return cached_store

    def catalog(court: str):
        if court not in COURTS:
            raise HTTPException(404, 'Unknown court')
        try:
            return load_catalog(storage / 'recordings', court)
        except (CatalogError, OSError):
            log.exception('Catalog unavailable')
            raise HTTPException(503, 'Recording catalog unavailable') from None

    def validate(segments, ranges):
        try:
            ordered = sorted((utc(r.start), utc(r.end)) for r in ranges)
            for index, (start, end) in enumerate(ordered):
                if end - start < timedelta(seconds=1):
                    raise CatalogError('Each range must be at least one second.')
                if index and start < ordered[index - 1][1]:
                    raise CatalogError('Selected ranges overlap.')
                select_range(segments, start, end)
            return ordered
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from None

    def effective_mode(mode, ordered):
        # Keep the clock-hour product identical to the explicit full-hour button.
        if len(ordered) == 1:
            a, b = ordered[0]
            local = a.astimezone(ARENA_ZONE)
            if b - a == timedelta(hours=1) and not (local.minute or local.second or local.microsecond):
                return 'full_hour'
        return mode

    @app.get('/api/health')
    def health():
        return {'status': 'ok'}

    @app.get('/api/courts')
    def courts():
        return [{'id': court, 'name': f'Quadra {i:02d}'} for i, court in enumerate(COURTS, 1)]

    @app.get('/api/courts/{court}/recordings')
    def recordings(court: str, day: date | None = None):
        if day == date.max:
            raise HTTPException(422, "Invalid recording day")
        segments = catalog(court)
        intervals = []
        for segment in segments:
            start = segment.start.astimezone(ARENA_ZONE)
            end = segment.end.astimezone(ARENA_ZONE)
            if day is not None:
                begin = datetime.combine(day, datetime.min.time(), ARENA_ZONE)
                finish = begin + timedelta(days=1)
                start, end = max(start, begin), min(end, finish)
                if start >= end:
                    continue
            intervals.append({'start': start.isoformat(), 'end': end.isoformat()})
        return {'court': court, 'estimated_timestamps': True, 'segments': intervals}

    @app.post('/api/courts/{court}/quote')
    def quote(court: str, request: QuoteRequest):
        ordered = validate(catalog(court), request.ranges)
        elapsed = sum((end - start for start, end in ordered), timedelta())
        micros = elapsed // timedelta(microseconds=1)
        mode = effective_mode(request.mode, ordered)
        if mode == 'full_hour':
            start = ordered[0][0].astimezone(ARENA_ZONE)
            if len(ordered) != 1 or elapsed != timedelta(hours=1) or start.minute or start.second or start.microsecond:
                raise HTTPException(422, 'Full hour must be one complete clock-hour block.')
            cents = 5000
        else:
            if elapsed > timedelta(hours=1):
                raise HTTPException(422, 'Replay selections are limited to 60 minutes in this prototype.')
            cents = max(500, int((Decimal(micros) * 500 / 60_000_000).quantize(Decimal('1'), rounding=ROUND_HALF_UP)))
        return {'mode': mode, 'duration_seconds': micros / 1_000_000, 'price_cents': cents, 'currency': 'BRL'}

    @app.post('/api/courts/{court}/orders', status_code=201)
    def create_order(court: str, request: OrderRequest, x_order_token: UUID4 = Header()):
        if court not in COURTS:
            raise HTTPException(404, 'Unknown court')
        if request.mode == 'full_hour' and request.delivery != 'combined':
            raise HTTPException(422, 'Full hour is delivered as one MP4.')
        try:
            ordered = sorted((utc(r.start), utc(r.end)) for r in request.ranges)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from None
        original = {'court': court, 'mode': request.mode, 'delivery': request.delivery,
                    'ranges': [{'start': a.isoformat(), 'end': b.isoformat()} for a, b in ordered]}
        mode = effective_mode(request.mode, ordered)
        selection = original | {'mode': mode, 'delivery': 'combined' if mode == 'full_hour' else request.delivery}
        try:
            store = order_store()
            # Preserve already-issued legacy replay orders and their original price.
            if original != selection:
                try:
                    existing = store.existing(x_order_token, original)
                except OrderConflict:
                    existing = None
                if existing is not None:
                    return existing
            existing = store.existing(x_order_token, selection)
            if existing is not None:
                return existing
            return store.create(x_order_token, selection, quote(court, request))
        except OrderCapacity as exc:
            raise HTTPException(503, str(exc), headers={'Retry-After': '60'}) from None
        except OrderConflict as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get('/api/orders/{identifier}')
    def get_order(identifier: UUID, x_order_token: UUID4 = Header()):
        order = order_store().get(identifier, x_order_token)
        if order is None:
            raise HTTPException(404, 'Order not found')
        if pix is not None:
            order['pix'] = pix.public(str(identifier))
        return order

    @app.get('/api/checkout/config')
    def checkout_config():
        return {'test_payments': enabled} | ({'pix_sandbox': True, 'pix_fixture_cents': AMOUNT_CENTS} if pix_enabled else {})

    @app.post('/api/orders/{identifier}/pix')
    def start_pix(identifier: UUID, x_order_token: UUID4 = Header()):
        if pix is None:
            raise HTTPException(404, 'Pix sandbox disabled')
        try:
            order = pix.start(identifier, x_order_token)
        except PixError as exc:
            raise HTTPException(409, str(exc)) from None
        if order is None:
            raise HTTPException(404, 'Order not found')
        return order | {'pix': pix.public(str(identifier))}

    @app.post('/api/pix/webhook')
    def pix_webhook(request: Request):
        if pix is None or not pix_webhook_secret:
            raise HTTPException(404, 'Webhook disabled')
        ids = request.query_params.getlist('data.id')
        signatures = request.headers.getlist('x-signature')
        request_ids = request.headers.getlist('x-request-id')
        if (len(ids) != 1 or len(signatures) != 1 or len(request_ids) != 1
                or not valid_signature(pix_webhook_secret, ids[0], request_ids[0], signatures[0])):
            raise HTTPException(401, 'Invalid notification')
        pix.notification(ids[0])
        return {'received': True}

    @app.post('/api/orders/{identifier}/simulate-payment')
    def simulate_payment(identifier: UUID, x_order_token: UUID4 = Header()):
        if not enabled:
            raise HTTPException(404, 'Test payments disabled')
        try:
            order = order_store().mark_test_paid(identifier, x_order_token)
        except OrderCapacity as exc:
            raise HTTPException(503, str(exc), headers={'Retry-After': '60'}) from None
        if order is None:
            raise HTTPException(404, 'Order not found')
        return order

    @app.get('/api/orders/{identifier}/files')
    def order_files(identifier: UUID, x_order_token: UUID4 = Header()):
        order = order_store().get(identifier, x_order_token)
        if order is None:
            raise HTTPException(404, 'Order not found')
        if order['status'] == 'expired':
            raise HTTPException(410, 'Prazo do pedido encerrado.' if not order['download_expires_at'] else 'Prazo de download encerrado.')
        if order['status'] != 'ready':
            raise HTTPException(409, 'Files not ready')
        if not order['download_expires_at']:
            raise HTTPException(503, 'Prazo de download indisponível.')
        deadline = int(datetime.fromisoformat(order['download_expires_at']).timestamp())
        files = []
        for name in filenames(order):
            path = storage / 'exports' / 'orders' / str(identifier) / name
            if not private_file(storage, path):
                raise HTTPException(404, 'Download unavailable')
            size = path.stat().st_size
            if size <= 0:
                raise HTTPException(404, 'Download unavailable')
            files.append({'name': name, 'url': tickets.issue(identifier, name, deadline), 'size_bytes': size})
        return files

    @app.get('/api/downloads/{identifier}/{filename}')
    def download(identifier: UUID, filename: str, expires: int, signature: str):
        if not tickets.valid(identifier, filename, expires, signature):
            raise HTTPException(404, 'Download unavailable')
        order = order_store().ready(identifier)
        if order is None or filename not in filenames(order):
            raise HTTPException(404, 'Download unavailable')
        path = storage / 'exports' / 'orders' / str(identifier) / filename
        if not private_file(storage, path):
            raise HTTPException(404, 'Download unavailable')
        return FileResponse(path, media_type='video/mp4', filename=filename,
                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.post('/api/courts/{court}/preview')
    def preview(court: str, request: TimeRange):
        segments = catalog(court)
        ranges = validate(segments, [request])
        if ranges[0][1] - ranges[0][0] > timedelta(seconds=60):
            raise HTTPException(422, 'Preview is limited to 60 seconds in this prototype.')
        if not preview_lock.acquire(blocking=False):
            raise HTTPException(429, 'Another preview is being generated.', headers={'Retry-After': '5'})
        try:
            if previews.is_symlink() or previews.parent.is_symlink():
                raise HTTPException(503, 'Preview storage unavailable')
            previews.mkdir(parents=True, exist_ok=True)
            if not preview_capacity(previews):
                raise HTTPException(503, 'Preview storage temporarily unavailable')
            identifier = uuid4()
            output = previews / f'{identifier}.mp4'
            pieces = select_range(segments, *ranges[0])
            if os.environ.get('ARENA_PREVIEW_SINGLE_PASS', '1') == '1' and len(pieces) == 1:
                piece = pieces[0]
                generate_preview(piece.segment.path, output, clip=ClipRange(piece.start, piece.end))
            else:
                with TemporaryDirectory(prefix='api-preview-', dir=previews) as temp:
                    raw = export_ranges(segments, ranges, Path(temp) / 'raw.mp4')
                    generate_preview(raw, output)
            if not preview_capacity(previews):
                output.unlink(missing_ok=True)
                raise HTTPException(503, 'Preview storage temporarily unavailable')
            return {'id': str(identifier), 'url': f'/api/previews/{identifier}', 'watermarked': True}
        except (ValueError, RuntimeError, OSError):
            log.exception('Preview generation failed')
            raise HTTPException(503, 'Could not generate preview') from None
        finally:
            preview_lock.release()

    @app.get('/api/previews/{identifier}')
    def get_preview(identifier: UUID):
        path = previews / f'{identifier}.mp4'
        if not private_file(storage, path) or path.stat().st_mtime <= time.time() - PREVIEW_TTL_SECONDS:
            raise HTTPException(404, 'Preview not found')
        return FileResponse(path, media_type='video/mp4', headers={'Cache-Control': 'no-store'})

    return app


app = create_app()
