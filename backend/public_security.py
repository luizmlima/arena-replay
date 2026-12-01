"""Bounded API guard for a single Uvicorn process; not a replacement for a firewall."""
import asyncio
import re
import time
from pathlib import Path
from threading import BoundedSemaphore, Lock

from starlette.responses import JSONResponse

MAX_BODY = 16 * 1024
# (per-client, across all clients), per fixed 60-second window.
LIMITS = {'all': (240, 1200), 'preview': (6, 24), 'catalog': (60, 240), 'order': (30, 120)}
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
    if method == 'POST' and path.endswith(('/orders', '/simulate-payment')):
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
        self.catalog_slots = BoundedSemaphore(4)
        self.media_slots = BoundedSemaphore(8)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not scope['path'].startswith('/api/'):
            return await self._handle(scope, receive, send)
        path = scope['path']
        acquired = []
        needed = [self.slots]
        if group_for(path, scope['method']) in ('catalog', 'preview'):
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
        return await self.app(scope, receive, secured_send)
