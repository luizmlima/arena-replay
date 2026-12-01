from datetime import UTC, datetime, timedelta
from uuid import uuid4
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from recorder.catalog import Segment

BASE = datetime(2026, 11, 26, 3, tzinfo=UTC)


def rng(a, b):
    return {'start': (BASE + timedelta(seconds=a)).isoformat(), 'end': (BASE + timedelta(seconds=b)).isoformat()}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.main.load_catalog', lambda root, court: [Segment(tmp_path / 'a.ts', BASE, BASE + timedelta(hours=2))] if court == 'court01' else [])
    return tmp_path, TestClient(create_app(tmp_path))


def create(client, token=None, **overrides):
    token = token or str(uuid4())
    body = {'ranges': [rng(70, 100), rng(0, 60)], 'delivery': 'both', **overrides}
    return client.post('/api/courts/court01/orders', headers={'X-Order-Token': token}, json=body)


def test_order_persists_and_price_is_authoritative(setup):
    root, client = setup
    token = str(uuid4())
    result = create(client, token)
    assert result.status_code == 201, result.text
    order = result.json()
    assert order['price_cents'] == 750 and order['duration_seconds'] == 90
    assert order['status'] == 'pending_payment' and order['delivery'] == 'both'
    assert order['ranges'][0] == rng(0, 60)
    new_client = TestClient(create_app(root))
    assert new_client.get('/api/orders/' + order['id'], headers={'X-Order-Token': token}).json() == order
    with sqlite3.connect(root / 'database' / 'orders.sqlite3') as db:
        saved = db.execute('SELECT token_hash FROM orders').fetchone()[0]
        assert len(saved) == 64 and saved != token


def test_retry_and_conflict(setup):
    _, client = setup
    token = str(uuid4())
    first = create(client, token).json()
    retry = create(client, token, ranges=[rng(0, 60), rng(70, 100)])
    assert retry.status_code == 201 and retry.json() == first
    assert create(client, token, delivery='individual').status_code == 409


def test_retry_without_recordings(setup, monkeypatch):
    _, client = setup
    token = str(uuid4())
    first = create(client, token).json()
    monkeypatch.setattr('backend.main.load_catalog', lambda root, court: [])
    assert create(client, token).json() == first


def test_order_requires_correct_token(setup):
    _, client = setup
    order = create(client).json()
    url = '/api/orders/' + order['id']
    assert client.get(url, headers={'X-Order-Token': str(uuid4())}).status_code == 404
    assert client.get(url).status_code == 422
    assert client.get('/api/orders/' + str(uuid4()), headers={'X-Order-Token': str(uuid4())}).status_code == 404


@pytest.mark.parametrize('overrides', [{'price_cents': 1}, {'status': 'paid'}, {'ranges': [rng(0, 10), rng(5, 15)]}, {'ranges': [rng(-1, 10)]}, {'delivery': 'unknown'}])
def test_invalid_order(setup, overrides):
    _, client = setup
    assert create(client, **overrides).status_code == 422


def test_full_hour(setup):
    _, client = setup
    result = create(client, mode='full_hour', ranges=[rng(0, 3600)], delivery='combined')
    assert result.status_code == 201 and result.json()['price_cents'] == 5000
    assert create(client, mode='full_hour', ranges=[rng(0, 3600)], delivery='both').status_code == 422


def test_no_payment_or_download_routes(setup):
    _, client = setup
    order = create(client).json()
    assert client.post('/api/orders/' + order['id'] + '/pay').status_code == 404
    assert client.get('/api/orders/' + order['id'] + '/download').status_code == 404


def test_concurrent_retry_creates_one_order(setup):
    from concurrent.futures import ThreadPoolExecutor
    root, client = setup
    token = str(uuid4())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: create(client, token), range(4)))
    assert all(r.status_code == 201 for r in results)
    assert len({r.json()['id'] for r in results}) == 1
    with sqlite3.connect(root / 'database' / 'orders.sqlite3') as db:
        assert db.execute('SELECT count(*) FROM orders').fetchone()[0] == 1


def test_real_recording_checkout(tmp_path):
    import subprocess
    root = tmp_path / 'recordings' / 'court01' / '2026-11-26' / '20261126T030000.000000Z-12345678'
    root.mkdir(parents=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=30', '-t', '3', '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '30', '-f', 'mpegts', str(root / '000000.ts')], check=True)
    (root / 'segments.csv').write_text('000000.ts,0,3\n')
    client = TestClient(create_app(tmp_path))
    result = create(client, ranges=[rng(0, 2)], delivery='combined')
    assert result.status_code == 201, result.text
    assert result.json()['price_cents'] == 500


def test_concurrent_initialization_reuses_store(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock
    from backend.orders import OrderStore
    import time

    calls = []
    calls_lock = Lock()
    start = Barrier(8)

    def tracked_store(path):
        with calls_lock:
            calls.append(path)
        time.sleep(0.03)
        return OrderStore(path)

    monkeypatch.setattr('backend.main.OrderStore', tracked_store)
    monkeypatch.setattr('backend.main.load_catalog', lambda root, court: [
        Segment(tmp_path / 'a.ts', BASE, BASE + timedelta(hours=2))
    ])
    client = TestClient(create_app(tmp_path))
    tokens = [str(uuid4()) for _ in range(8)]

    def request(token):
        start.wait(timeout=10)
        return create(client, token)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(request, tokens))
    assert all(r.status_code == 201 for r in results)
    assert len({r.json()['id'] for r in results}) == 8
    assert len(calls) == 1
    with sqlite3.connect(tmp_path / 'database' / 'orders.sqlite3') as db:
        assert db.execute('SELECT count(*) FROM orders').fetchone()[0] == 8
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'


def test_auto_full_hour_authoritative_and_idempotent(setup):
    _,client=setup
    token=str(uuid4())
    body={'mode':'replay','ranges':[rng(0,3600)]}
    quote=client.post('/api/courts/court01/quote',json=body).json()
    assert quote['mode']=='full_hour' and quote['price_cents']==5000
    result=create(client,token,**body,delivery='individual')
    assert result.status_code==201
    order=result.json()
    assert order['mode']=='full_hour' and order['delivery']=='combined' and order['price_cents']==5000
    assert create(client,token,**body,delivery='individual').json()==order
    assert create(client,token,mode='full_hour',ranges=body['ranges'],delivery='combined').json()==order


def test_unaligned_and_disjoint_hour_are_not_full_hour(setup):
    _,client=setup
    for ranges in ([rng(1,3601)],[rng(0,1800),rng(1801,3601)]):
        q=client.post('/api/courts/court01/quote',json={'ranges':ranges}).json()
        assert q['mode']=='replay' and q['price_cents']==30000


def test_legacy_hour_order_retry_keeps_original_price(setup):
    from backend.orders import OrderStore
    from uuid import UUID
    root,client=setup
    token=uuid4()
    selection={'court':'court01','mode':'replay','delivery':'both','ranges':[rng(0,3600)]}
    previous=OrderStore(root/'database'/'orders.sqlite3').create(token,selection,{'duration_seconds':3600,'price_cents':30000,'currency':'BRL'})
    assert create(client,str(token),mode='replay',ranges=selection['ranges'],delivery='both').json()==previous
