import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from backend.main import create_app
from backend.orders import OrderCapacity, OrderStore
from backend.public_security import PublicGuard
from recorder.benchmark import cpu_temperature_c
from recorder.catalog import Segment

SELECTION = {'court':'court01','mode':'replay','delivery':'combined','ranges':[]}
QUOTE = {'duration_seconds':1,'price_cents':500,'currency':'BRL'}


def test_pending_capacity_atomic_and_retryable(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.orders.MAX_PENDING_ORDERS', 3)
    store = OrderStore(tmp_path/'orders.db')
    tokens = [uuid4() for _ in range(12)]
    def create(token):
        try:
            return token, store.create(token, SELECTION, QUOTE)
        except OrderCapacity:
            return token, None
    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = [(t, o) for t, o in pool.map(create, tokens) if o]
    assert len(accepted) == 3
    token, order = accepted[0]
    assert store.create(token, SELECTION, QUOTE)['id'] == order['id']
    with store.connection() as db:
        db.execute('UPDATE orders SET created_at=? WHERE id=?', ((datetime.now(UTC)-timedelta(days=2)).isoformat(),order['id']))
    assert store.create(uuid4(), SELECTION, QUOTE)['status'] == 'pending_payment'
    assert store.get(UUID(order['id']), token)['status'] == 'expired'


def test_simulated_payment_queue_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.orders.MAX_TEST_PAID_QUEUE', 1)
    store = OrderStore(tmp_path/'orders.db')
    a, b = uuid4(), uuid4()
    first = UUID(store.create(a, SELECTION, QUOTE)['id'])
    second = UUID(store.create(b, SELECTION, QUOTE)['id'])
    assert store.mark_test_paid(first, a)['status'] == 'paid'
    assert store.mark_test_paid(first, a)['status'] == 'paid'
    with pytest.raises(OrderCapacity): store.mark_test_paid(second, b)
    assert store.get(second,b)['status'] == 'pending_payment'
    store.claim()
    with pytest.raises(OrderCapacity): store.mark_test_paid(second,b)
    store.finish(str(first),True)
    assert store.mark_test_paid(second,b)['status'] == 'paid'


def test_pending_capacity_http_response(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.orders.MAX_PENDING_ORDERS', 1)
    start = datetime.now(UTC)-timedelta(minutes=2)
    monkeypatch.setattr('backend.main.load_catalog', lambda *_: [Segment(tmp_path/'a.ts',start,start+timedelta(seconds=60))])
    client = TestClient(create_app(tmp_path))
    path = '/api/courts/court01/orders'
    data = {'ranges':[{'start':start.isoformat(),'end':(start+timedelta(seconds=10)).isoformat()}]}
    headers = {'X-Order-Token':str(uuid4())}
    first = client.post(path,json=data,headers=headers)
    assert first.status_code == 201
    assert client.post(path,json=data,headers=headers).json()['id'] == first.json()['id']
    denied = client.post(path,json=data,headers={'X-Order-Token':str(uuid4())})
    assert denied.status_code == 503 and denied.headers['retry-after'] == '60'


@pytest.mark.parametrize('slot,count,path,method', [
    ('write_slots',12,'/api/courts/court01/quote','POST'),
    ('order_slots',8,'/api/courts/court01/orders','POST'),
    ('order_read_slots',8,'/api/orders/test','GET'),
])
def test_saturated_group_preserves_health(slot,count,path,method):
    async def run():
        async def app(scope, receive, send):
            await JSONResponse({'ok':True})(scope,receive,send)
        guard = PublicGuard(app)
        semaphore = getattr(guard,slot)
        for _ in range(count): assert semaphore.acquire(blocking=False)
        async def call(path, method):
            sent = []
            async def receive(): return {'type':'http.request','body':b''}
            async def send(message): sent.append(message)
            await guard({'type':'http','path':path,'method':method,'headers':[],'client':('local',1)},receive,send)
            return sent[0]['status']
        assert await call(path,method) == 503
        assert await call('/api/health','GET') == 200
        for _ in range(count): semaphore.release()
        assert await call(path,method) == 200
        for _ in range(count): assert semaphore.acquire(blocking=False)
        for _ in range(count): semaphore.release()
    asyncio.run(run())


def test_temperature_sensor(tmp_path):
    assert cpu_temperature_c(tmp_path) is None
    sensor = tmp_path/'hwmon0'; sensor.mkdir()
    (sensor/'name').write_text('coretemp\n')
    (sensor/'temp1_input').write_text('47000\n')
    (sensor/'temp2_input').write_text('56000\n')
    (sensor/'temp3_input').write_text('invalid')
    assert cpu_temperature_c(tmp_path) == 56


def test_slow_request_bodies_are_bounded_and_release_on_cancel():
    async def run():
        async def app(scope, receive, send):
            await JSONResponse({'ok':True})(scope,receive,send)
        guard = PublicGuard(app)
        entered = asyncio.Queue()
        hold = asyncio.Event()
        async def call(path,method,slow=False):
            sent = []
            async def receive():
                if slow:
                    entered.put_nowait(True)
                    await hold.wait()
                return {'type':'http.request','body':b''}
            async def send(message): sent.append(message)
            await guard({'type':'http','path':path,'method':method,'headers':[],'client':('local',1)},receive,send)
            return sent[0]['status']
        tasks = [asyncio.create_task(call('/api/unknown','POST',True)) for _ in range(12)]
        try:
            for _ in tasks: await asyncio.wait_for(entered.get(),1)
            assert await call('/api/unknown','POST') == 503
            assert await call('/api/health','GET') == 200
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
        assert await call('/api/unknown','POST') == 200
    asyncio.run(run())


def test_simulated_payment_capacity_http_response(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.orders.MAX_TEST_PAID_QUEUE',1)
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    first_token, second_token = uuid4(), uuid4()
    first = UUID(store.create(first_token,SELECTION,QUOTE)['id'])
    second = UUID(store.create(second_token,SELECTION,QUOTE)['id'])
    store.mark_test_paid(first,first_token)
    client = TestClient(create_app(tmp_path,test_payments=True))
    headers = {'X-Order-Token':str(second_token)}
    denied = client.post(f'/api/orders/{second}/simulate-payment',headers=headers)
    assert denied.status_code == 503 and denied.headers['retry-after'] == '60'
    assert store.get(second,second_token)['status'] == 'pending_payment'


def test_eight_previews_same_ip_are_queued(tmp_path, monkeypatch):
    import httpx
    from threading import Lock
    start = datetime.now(UTC)-timedelta(minutes=2)
    monkeypatch.setattr('backend.main.load_catalog', lambda *_: [Segment(tmp_path/'a.ts', start, start+timedelta(seconds=60))])
    active = peak = 0
    mutex = Lock()
    def generate(source, dest, **kwargs):
        import time
        nonlocal active, peak
        with mutex:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.035)
            dest.write_bytes(b'preview')
        finally:
            with mutex: active -= 1
    monkeypatch.setattr('backend.main.generate_preview', generate)
    app = create_app(tmp_path)
    data = {'start':start.isoformat(),'end':(start+timedelta(seconds=10)).isoformat()}
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            responses = await asyncio.gather(*(client.post('/api/courts/court01/preview',json=data) for _ in range(8)))
            assert [r.status_code for r in responses] == [200]*8
            assert len({r.json()['id'] for r in responses}) == 8
            assert all(r.json()['watermarked'] for r in responses)
    asyncio.run(run())
    assert peak == 1


def test_preview_queue_bounded_and_separate_from_catalog():
    import httpx
    from backend.public_security import PREVIEW_ADMISSION_SLOTS
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        catalog_entered = asyncio.Queue()
        catalog_release = asyncio.Event()
        async def app(scope,receive,send):
            if scope['path'].endswith('/recordings'):
                catalog_entered.put_nowait(True)
                await catalog_release.wait()
            if scope['path'].endswith('/preview'):
                entered.set()
                await release.wait()
            await JSONResponse({'ok':True})(scope,receive,send)
        guard = PublicGuard(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guard),base_url='http://test') as client:
            path = '/api/courts/court01/preview'
            tasks = [asyncio.create_task(client.post(path,json={})) for _ in range(PREVIEW_ADMISSION_SLOTS)]
            try:
                await asyncio.wait_for(entered.wait(),1)
                await asyncio.sleep(0.05)
                denied = await client.post(path,json={})
                assert denied.status_code == 503 and denied.headers['retry-after']=='5'
                reads = [asyncio.create_task(client.get('/api/courts/court01/recordings')) for _ in range(8)]
                try:
                    for _ in reads: await asyncio.wait_for(catalog_entered.get(),1)
                    assert (await client.post('/api/courts/court01/orders',json={})).status_code == 200
                finally:
                    catalog_release.set()
                    assert all(r.status_code == 200 for r in await asyncio.gather(*reads))
                assert (await client.get('/api/health')).status_code == 200
            finally:
                release.set()
                results = await asyncio.gather(*tasks)
            assert all(r.status_code == 200 for r in results)
            assert (await client.post(path,json={})).status_code == 200
    asyncio.run(run())


def test_preview_queue_timeout_releases_slot(monkeypatch):
    import httpx
    monkeypatch.setattr('backend.public_security.PREVIEW_WAIT_SECONDS',0.05)
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        async def app(scope,receive,send):
            entered.set()
            await release.wait()
            await JSONResponse({'ok':True})(scope,receive,send)
        guard = PublicGuard(app)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guard),base_url='http://test') as client:
            path = '/api/courts/court01/preview'
            first = asyncio.create_task(client.post(path,json={}))
            try:
                await asyncio.wait_for(entered.wait(),1)
                response = await client.post(path,json={})
                assert response.status_code == 503 and response.headers['retry-after']=='5'
            finally:
                release.set()
                assert (await first).status_code == 200
            assert (await client.post(path,json={})).status_code == 200
    asyncio.run(run())


def test_preview_queue_disconnect_does_not_generate():
    async def run():
        guard = PublicGuard(lambda *args: None)
        await guard.preview_turn.acquire()
        called = []
        async def app(scope,receive,send):
            called.append(True)
            await JSONResponse({'ok':True})(scope,receive,send)
        guard.app = app
        messages = asyncio.Queue()
        messages.put_nowait({'type':'http.request','body':b'{}'})
        messages.put_nowait({'type':'http.disconnect'})
        sent = []
        async def send(message): sent.append(message)
        scope = {'type':'http','path':'/api/courts/court01/preview','method':'POST','headers':[(b'content-type',b'application/json')],'client':('local',1)}
        await asyncio.wait_for(guard(scope,messages.get,send),1)
        assert not called and not sent
        assert guard.preview_turn.locked()
        guard.preview_turn.release()
        assert not guard.preview_turn.locked()
        for _ in range(10): assert guard.preview_slots.acquire(blocking=False)
        for _ in range(10): guard.preview_slots.release()
    asyncio.run(run())
