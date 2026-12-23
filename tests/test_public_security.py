import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.public_security import MAX_BODY, RequestLimits, PublicGuard, CATALOG_ADMISSION_SLOTS
from recorder.catalog import Segment


def test_public_mode_disallows_test_payment(tmp_path):
    with pytest.raises(RuntimeError, match='simulated payments'):
        create_app(tmp_path, test_payments=True, public_mode=True)


def test_public_mode_allowlist_and_old_orders(tmp_path):
    client = TestClient(create_app(tmp_path, test_payments=False, public_mode=True))
    assert client.get('/api/courts').status_code == 200
    assert client.get('/api/checkout/config').json() == {'test_payments': False}
    identifier = uuid4()
    for method, path in [('GET', '/admin'), ('GET', '/docs'), ('GET', '/openapi.json'),
                         ('GET', '/storage/recordings/a.ts'), ('POST', '/api/courts/court01/orders'),
                         ('GET', f'/api/orders/{identifier}'), ('POST', f'/api/orders/{identifier}/simulate-payment'),
                         ('GET', f'/api/orders/{identifier}/files'), ('GET', f'/api/downloads/{identifier}/a.mp4')]:
        assert client.request(method, path).status_code == 404


def test_security_headers(tmp_path):
    client = TestClient(create_app(tmp_path))
    for path in ('/api/health', '/api/no-such-route'):
        response = client.get(path)
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert response.headers['referrer-policy'] == 'no-referrer'
        assert response.headers['x-frame-options'] == 'DENY'


def test_large_body_and_non_json(tmp_path):
    client = TestClient(create_app(tmp_path))
    path = '/api/courts/court01/quote'
    assert client.post(path, content=b'x'*(MAX_BODY+1), headers={'Content-Type':'application/json'}).status_code == 413
    assert client.post(path, content=b'{}', headers={'Content-Type':'text/plain'}).status_code == 415
    assert client.post(path, json={}).status_code == 422


def test_chunked_body_limit_without_length():
    async def run():
        async def app(*args):
            pytest.fail('oversized body reached endpoint')
        chunks = iter([{'type':'http.request','body':b'x'*MAX_BODY,'more_body':True},
                       {'type':'http.request','body':b'x','more_body':False}])
        sent = []
        async def receive(): return next(chunks)
        async def send(message): sent.append(message)
        scope = {'type':'http','method':'POST','path':'/api/courts/court01/quote','headers':[], 'client':('127.0.0.1',1)}
        await PublicGuard(app)(scope, receive, send)
        assert sent[0]['status'] == 413
    asyncio.run(run())


def test_preview_limit_ignores_spoofed_forwarding(tmp_path):
    client = TestClient(create_app(tmp_path))
    for i in range(24):
        assert client.post('/api/courts/court01/preview', json={},headers={'X-Forwarded-For':f'10.0.0.{i}'}).status_code == 422
    response = client.post('/api/courts/court01/preview', json={}, headers={'X-Forwarded-For':'10.0.0.99'})
    assert response.status_code == 429 and response.headers['retry-after'] == '60'


def test_limits_global_and_reset():
    now = [0]
    limits = RequestLimits(clock=lambda: now[0])
    for i in range(48): assert limits.allow(str(i), 'preview')
    assert not limits.allow('new', 'preview')
    now[0] = 60
    assert limits.allow('new', 'preview')


def test_preview_symlink_parent_blocked(tmp_path):
    target = tmp_path/'private'; target.mkdir()
    identifier = uuid4(); (target/f'{identifier}.mp4').write_bytes(b'private')
    (tmp_path/'previews').mkdir(); (tmp_path/'previews'/'api').symlink_to(target, target_is_directory=True)
    client = TestClient(create_app(tmp_path))
    assert client.get(f'/api/previews/{identifier}').status_code == 404


def test_normal_public_quote(tmp_path, monkeypatch):
    start = datetime(2026,11,26,tzinfo=UTC)
    monkeypatch.setattr('backend.main.load_catalog', lambda *_: [Segment(tmp_path/'a.ts',start,start+timedelta(seconds=60))])
    client = TestClient(create_app(tmp_path,public_mode=True,test_payments=False))
    assert client.post('/api/courts/court01/quote',json={'ranges':[{'start':start.isoformat(),'end':(start+timedelta(seconds=15)).isoformat()}]}).json()['price_cents'] == 500


def test_concurrency_rejection_and_release():
    async def run():
        from starlette.responses import JSONResponse
        async def app(scope, receive, send):
            await JSONResponse({'ok':True})(scope,receive,send)
        guard = PublicGuard(app)
        scope = {'type':'http','method':'GET','path':'/api/courts/court01/recordings','headers':[], 'client':('127.0.0.1',1)}
        async def receive(): return {'type':'http.request','body':b''}
        sent = []
        async def send(message): sent.append(message)
        for _ in range(CATALOG_ADMISSION_SLOTS): assert guard.catalog_slots.acquire(blocking=False)
        await guard(scope, receive, send)
        assert sent[0]['status']==503
        for _ in range(CATALOG_ADMISSION_SLOTS): guard.catalog_slots.release()
        sent.clear()
        await guard(scope, receive, send)
        assert sent[0]['status']==200
        for _ in range(32): assert guard.slots.acquire(blocking=False)
        for _ in range(32): guard.slots.release()
    asyncio.run(run())


def test_download_symlink_parent_blocked(tmp_path, monkeypatch):
    from backend.fulfillment import Tickets
    from backend.orders import OrderStore
    from uuid import UUID
    tickets = Tickets()
    monkeypatch.setattr('backend.main.Tickets', lambda: tickets)
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    token = uuid4()
    order = store.create(token, {'court':'court01','mode':'replay','delivery':'combined','ranges':[]},
                         {'duration_seconds':1,'price_cents':500,'currency':'BRL'})
    identifier = UUID(order['id'])
    store.mark_test_paid(identifier, token)
    store.claim(); store.finish(str(identifier), True)
    outside=tmp_path/'private';outside.mkdir();(outside/'melhores-momentos.mp4').write_bytes(b'secret')
    parent=tmp_path/'exports'/'orders';parent.mkdir(parents=True);(parent/str(identifier)).symlink_to(outside,target_is_directory=True)
    client=TestClient(create_app(tmp_path))
    assert client.get(tickets.issue(identifier,'melhores-momentos.mp4')).status_code==404
