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


def test_preview_busy_has_retry_after(tmp_path, monkeypatch):
    from threading import Event
    start = datetime.now(UTC)-timedelta(minutes=2)
    monkeypatch.setattr('backend.main.load_catalog', lambda *_: [Segment(tmp_path/'a.ts', start, start+timedelta(seconds=60))])
    entered, release = Event(), Event()
    def generate(source, dest, **kwargs):
        entered.set()
        assert release.wait(5)
        dest.write_bytes(b'preview')
    monkeypatch.setattr('backend.main.generate_preview', generate)
    app = create_app(tmp_path)
    data = {'start':start.isoformat(),'end':(start+timedelta(seconds=10)).isoformat()}
    path = '/api/courts/court01/preview'
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(TestClient(app).post, path, json=data)
        try:
            assert entered.wait(5)
            denied = TestClient(app).post(path,json=data)
            assert denied.status_code == 429 and denied.headers['retry-after'] == '5'
        finally:
            release.set()
        assert first.result(timeout=5).status_code == 200
