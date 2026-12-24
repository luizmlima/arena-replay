"""Bounded API guard for a single Uvicorn process; not a replacement for a firewall."""
import asyncio
import re
import shutil
import time
from pathlib import Path
from threading import BoundedSemaphore, Lock

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse

MAX_BODY = 16 * 1024
# Provisional pilot limits. Keep free space for recording and paid exports.
PREVIEW_CACHE_MAX_BYTES = 2 * 1024**3
PREVIEW_FREE_RESERVE_BYTES = 10 * 1024**3
PREVIEW_TTL_SECONDS = 24 * 60 * 60
SINGLE_RANGE = re.compile(rb'bytes=(?:[0-9]{1,19}-[0-9]{0,19}|-[0-9]{1,19})')


async def safe_validation_error(request: Request, exc: RequestValidationError):
    # Do not echo untrusted data (including passwords or order tokens), and
    # avoid serializing non-finite floats from invalid JSON/model input.
    return JSONResponse({'detail': 'Invalid request data'}, status_code=422)


def preview_capacity(root: Path) -> bool:
    """Bound retained preview bytes; this is admission control, not a disk quota."""
    if root.is_symlink() or root.parent.is_symlink():
        return False
    if shutil.disk_usage(root).free < PREVIEW_FREE_RESERVE_BYTES:
        return False
    total = 0
    for path in root.iterdir():
        if path.is_symlink():
            return False
        if path.is_file():
            total += path.stat().st_size
            if total >= PREVIEW_CACHE_MAX_BYTES:
                return False
    return True


# (per-client, across all clients), per fixed 60-second window.
LIMITS = {'all': (240, 1200), 'preview': (24, 48), 'catalog': (60, 240), 'order': (30, 120)}
# One active encoder and up to nine admitted preview requests waiting/reading.
# Separate from catalog and checkout slots; all requests still share the global cap.
CATALOG_ADMISSION_SLOTS = 12
PREVIEW_ADMISSION_SLOTS = 10
PREVIEW_WAIT_SECONDS = 60
PUBLIC_READ = re.compile(r'/api/(?:health|courts|checkout/config|courts/court0[1-4]/recordings|previews/[0-9a-fA-F-]{36})')
PUBLIC_POST = re.compile(r'/api/courts/court0[1-4]/(?:preview|quote)')


class RequestLimits:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = Lock()
        self.window = -1
        self.total = {}
        self.clients = {}

    def allow(self, ip, group):
        with self.lock:
            window = int(self.clock() // 60)
            if window != self.window:
                self.window = window
                self.total.clear()
                self.clients.clear()
            groups = ('all',) if group == 'all' else ('all', group)
            for g in groups:
                per_ip, global_limit = LIMITS[g]
                if self.total.get(g, 0) >= global_limit or self.clients.get((ip, g), 0) >= per_ip:
                    return False
            for g in groups:
                self.total[g] = self.total.get(g, 0) + 1
                self.clients[ip, g] = self.clients.get((ip, g), 0) + 1
            return True


def group_for(path, method):
    if method == 'POST' and path.endswith('/preview'):
        return 'preview'
    if path.endswith(('/recordings', '/quote')):
        return 'catalog'
    if method == 'POST' and path.endswith(('/orders', '/simulate-payment', '/pix')):
        return 'order'
    return 'all'


def private_file(root: Path, path: Path) -> bool:
    """Do not serve symlinked files or directories beneath the resolved storage root."""
    try:
        relative = path.relative_to(root)
        candidate = root
        for part in relative.parts:
            if part in ('.', '..'):
                return False
            candidate = candidate / part
            if candidate.is_symlink():
                return False
        return candidate.resolve(strict=True).is_relative_to(root) and candidate.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


class PublicGuard:
    def __init__(self, app, *, public_mode=False):
        self.app = app
        self.public_mode = public_mode
        self.limits = RequestLimits()
        self.slots = BoundedSemaphore(32)
        self.catalog_slots = BoundedSemaphore(CATALOG_ADMISSION_SLOTS)
        self.preview_slots = BoundedSemaphore(PREVIEW_ADMISSION_SLOTS)
        self.preview_turn = asyncio.Lock()
        self.media_slots = BoundedSemaphore(8)
        # Slow uploads and checkout writes must not exhaust all API slots.
        self.write_slots = BoundedSemaphore(12)
        self.order_slots = BoundedSemaphore(8)
        self.order_read_slots = BoundedSemaphore(8)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not scope['path'].startswith('/api/'):
            return await self._handle(scope, receive, send)
        path = scope['path']
        acquired = []
        needed = [self.slots]
        method = scope['method']
        group = group_for(path, method)
        if group == 'preview':
            needed.append(self.preview_slots)
        elif method in ('POST', 'PUT', 'PATCH'):
            needed.append(self.write_slots)
        if group == 'order':
            needed.append(self.order_slots)
        if method in ('GET', 'HEAD') and path.startswith('/api/orders/'):
            needed.append(self.order_read_slots)
        if group == 'catalog':
            needed.append(self.catalog_slots)
        if path.startswith(('/api/previews/', '/api/downloads/')):
            needed.append(self.media_slots)
        try:
            for semaphore in needed:
                if not semaphore.acquire(blocking=False):
                    return await JSONResponse({'detail': 'Server busy. Please retry.'}, status_code=503,
                        headers={'Retry-After': '5', 'Cache-Control': 'no-store',
                                 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
                                 'X-Frame-Options': 'DENY'})(scope, receive, send)
                acquired.append(semaphore)
            return await self._handle(scope, receive, send)
        finally:
            for semaphore in reversed(acquired):
                semaphore.release()

    async def _handle(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path, method = scope['path'], scope['method']

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                headers = list(message.get('headers', []))
                security = [(b'cache-control', b'no-store'), (b'x-content-type-options', b'nosniff'),
                            (b'referrer-policy', b'no-referrer'), (b'x-frame-options', b'DENY')]
                names = {k for k, _ in security}
                message = dict(message, headers=[(k, v) for k, v in headers if k.lower() not in names] + security)
            await send(message)

        async def reject(status, detail, headers=None):
            await JSONResponse({'detail': detail}, status_code=status, headers=headers)(scope, receive, secured_send)

        # In public trial mode, no checkout, payment, order or purchased download route is reachable.
        if self.public_mode and not ((method in ('GET', 'HEAD') and PUBLIC_READ.fullmatch(path))
                                     or (method == 'POST' and PUBLIC_POST.fullmatch(path))):
            return await reject(404, 'Not found')
        if not path.startswith('/api/'):
            return await self.app(scope, receive, secured_send)
        # Use the peer supplied by the ASGI server, never arbitrary forwarding headers.
        ip = (scope.get('client') or ('unknown', 0))[0]
        if not self.limits.allow(ip, group_for(path, method)):
            return await reject(429, 'Too many requests. Try again shortly.', {'Retry-After': '60'})
        if path.startswith(('/api/previews/', '/api/downloads/')):
            ranges = [v for k, v in scope['headers'] if k.lower() == b'range']
            # Browser playback and resume need a single byte range, not multipart.
            if ranges and (len(ranges) != 1 or not SINGLE_RANGE.fullmatch(ranges[0])):
                return await reject(400, 'Invalid or unsupported byte range')
        disconnect_receive = receive
        if method in ('POST', 'PUT', 'PATCH'):
            lengths = [v for k, v in scope['headers'] if k.lower() == b'content-length']
            if lengths:
                if len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 10:
                    return await reject(400, 'Invalid content length')
                if int(lengths[0]) > MAX_BODY:
                    return await reject(413, 'Request too large')
            body = bytearray()
            deadline = time.monotonic() + 10
            while True:
                try:
                    chunk = await asyncio.wait_for(receive(), timeout=max(0, deadline - time.monotonic()))
                except TimeoutError:
                    return await reject(408, 'Request timeout')
                if chunk['type'] == 'http.disconnect':
                    return
                if chunk['type'] != 'http.request':
                    return await reject(400, 'Invalid request')
                data = chunk.get('body', b'')
                if len(body) + len(data) > MAX_BODY:
                    return await reject(413, 'Request too large')
                body.extend(data)
                if not chunk.get('more_body', False):
                    break
            if body:
                types = [v.split(b';', 1)[0].strip().lower() for k, v in scope['headers'] if k.lower() == b'content-type']
                if types != [b'application/json']:
                    return await reject(415, 'Expected application/json')
            original_receive = receive
            delivered = False

            async def replay_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
                return await original_receive()
            receive = replay_receive
        if group_for(path, method) != 'preview':
            return await self.app(scope, receive, secured_send)

        # Queue only after body validation and peer/global rate admission. Waiting
        # is async, before the storage lock and before Starlette's worker thread.
        # The lock is FIFO on the single ASGI event loop; the outer semaphore
        # bounds queued+active requests and preserves catalog/checkout capacity.
        async def wait_disconnect():
            while True:
                if (await disconnect_receive())['type'] == 'http.disconnect':
                    return
                await asyncio.sleep(0.05)

        turn = asyncio.create_task(self.preview_turn.acquire())
        disconnected = asyncio.create_task(wait_disconnect())
        try:
            done, _ = await asyncio.wait((turn, disconnected),
                timeout=PREVIEW_WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED)
            if disconnected in done:
                disconnected.result()
                return
            if turn not in done:
                return await reject(503, 'Preview queue busy. Please retry.', {'Retry-After': '5'})
            await turn
            disconnected.cancel()
            await asyncio.gather(disconnected, return_exceptions=True)
            return await self.app(scope, receive, secured_send)
        finally:
            # Also release if a timeout/disconnect races with acquiring the lock.
            turn.cancel()
            disconnected.cancel()
            await asyncio.gather(turn, disconnected, return_exceptions=True)
            if not turn.cancelled() and turn.exception() is None and turn.result():
                self.preview_turn.release()
