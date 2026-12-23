"""Adversarial regressions: isolated storage and synthetic metadata only."""
from datetime import UTC, datetime, timedelta
import os
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.admin_server import create_admin_app
from backend.main import create_app
from backend.orders import OrderStore
from backend.public_security import PREVIEW_TTL_SECONDS
from recorder.catalog import Segment

BASE = datetime(2026, 11, 26, 3, tzinfo=UTC)
QUOTE = '/api/courts/court01/quote'
ORDER = '/api/courts/court01/orders'
PREVIEW = '/api/courts/court01/preview'


def selection(seconds=30):
    return {'start': BASE.isoformat(), 'end': (BASE + timedelta(seconds=seconds)).isoformat()}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.main.load_catalog', lambda *_: [
        Segment(tmp_path/'a.ts', BASE, BASE+timedelta(hours=2))])
    return TestClient(create_app(tmp_path, test_payments=False, public_mode=False),
                      raise_server_exceptions=False)


@pytest.mark.parametrize('field,value', [('price_cents', 0), ('price_cents', -500),
    ('status', 'paid'), ('currency', 'USD'), ('duration_seconds', 1)])
def test_checkout_rejects_client_authority(client, field, value):
    body = {'ranges': [selection(90)], field: value}
    assert client.post(QUOTE, json=body).status_code == 422
    assert client.post(ORDER, json=body, headers={'X-Order-Token': str(uuid4())}).status_code == 422
    body.pop(field)
    result = client.post(ORDER, json=body, headers={'X-Order-Token': str(uuid4())})
    assert result.status_code == 201
    assert result.json()['price_cents'] == 750
    assert result.json()['status'] == 'pending_payment'


def test_nested_injected_field_rejected(client):
    assert client.post(QUOTE, json={'ranges':[selection() | {'price_cents':0}]}).status_code == 422


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-Infinity'])
def test_nonfinite_input_is_not_internal_error(client, value):
    response = client.post(QUOTE, content='{"ranges":[{"start":'+value+',"end":0}]}',
                           headers={'Content-Type':'application/json'})
    assert response.status_code == 422
    assert response.json() == {'detail':'Invalid request data'}
    assert response.headers['cache-control'] == 'no-store'


def test_validation_does_not_echo_order_token(client):
    marker = 'secret-invalid-token'
    response = client.post(ORDER, json={'ranges':[selection()]}, headers={'X-Order-Token':marker})
    assert response.status_code == 422 and marker not in response.text


def test_admin_validation_does_not_echo_password(tmp_path):
    c = TestClient(create_admin_app(tmp_path, testing=True), raise_server_exceptions=False)
    password = 'private-password-' * 12
    response = c.post('/api/admin/login', json={'password':password}, headers={'Origin':'http://testserver'})
    assert response.status_code == 422 and password not in response.text


def test_extreme_calendar_day(client):
    assert client.get('/api/courts/court01/recordings?day=9999-12-31').status_code == 422


def test_preview_expiry_independent_of_cleanup(tmp_path, client):
    folder = tmp_path/'previews'/'api'; folder.mkdir(parents=True)
    identifier = uuid4(); path = folder/f'{identifier}.mp4'; path.write_bytes(b'preview')
    url = f'/api/previews/{identifier}'
    assert client.get(url).status_code == 200
    stamp = time.time() - PREVIEW_TTL_SECONDS - 1
    os.utime(path, (stamp, stamp))
    assert client.get(url).status_code == 404
    assert path.exists()


def test_single_range_supported_multi_range_rejected(tmp_path, client):
    folder = tmp_path/'previews'/'api'; folder.mkdir(parents=True)
    identifier = uuid4(); (folder/f'{identifier}.mp4').write_bytes(b'0123456789')
    url = f'/api/previews/{identifier}'
    for value, expected in [('bytes=0-2', b'012'), ('bytes=-3', b'789'), ('bytes=7-', b'789')]:
        response = client.get(url, headers={'Range':value})
        assert response.status_code == 206 and response.content == expected
    for value in ['bytes=0-2,5-7', 'bytes='+'9'*20+'-', 'not-a-range']:
        assert client.get(url, headers={'Range':value}).status_code == 400
    assert client.get(url, headers=[('Range','bytes=0-2'),('Range','bytes=5-7')]).status_code == 400


def test_preview_rejects_low_disk_before_export(client, monkeypatch):
    from collections import namedtuple
    Usage = namedtuple('Usage', 'total used free')
    monkeypatch.setattr('backend.public_security.shutil.disk_usage', lambda _: Usage(100,99,1))
    monkeypatch.setattr('backend.main.export_ranges', lambda *_: pytest.fail('export must not start'))
    monkeypatch.setattr('backend.main.generate_preview', lambda *a, **kw: pytest.fail('preview must not start'))
    assert client.post(PREVIEW, json=selection()).status_code == 503


def test_preview_cache_budget(tmp_path, client, monkeypatch):
    import backend.public_security as guard
    monkeypatch.setattr(guard, 'PREVIEW_CACHE_MAX_BYTES', 8)
    monkeypatch.setattr(guard, 'PREVIEW_FREE_RESERVE_BYTES', 0)
    folder = tmp_path/'previews'/'api'; folder.mkdir(parents=True)
    (folder/f'{uuid4()}.mp4').write_bytes(b'12345678')
    monkeypatch.setattr('backend.main.export_ranges', lambda *_: pytest.fail('export must not start'))
    monkeypatch.setattr('backend.main.generate_preview', lambda *a, **kw: pytest.fail('preview must not start'))
    assert client.post(PREVIEW, json=selection()).status_code == 503


def test_preview_budget_rechecked_after_generation(tmp_path, client, monkeypatch):
    import backend.public_security as guard
    monkeypatch.setattr(guard, 'PREVIEW_CACHE_MAX_BYTES', 8)
    monkeypatch.setattr(guard, 'PREVIEW_FREE_RESERVE_BYTES', 0)
    monkeypatch.setattr('backend.main.export_ranges', lambda *args: args[-1])
    monkeypatch.setattr('backend.main.generate_preview', lambda raw, dest, **kw: dest.write_bytes(b'123456789'))
    assert client.post(PREVIEW, json=selection()).status_code == 503
    assert list((tmp_path/'previews'/'api').iterdir()) == []


def test_preview_write_refuses_symlink_parent(tmp_path, client, monkeypatch):
    external = tmp_path/'external'; external.mkdir()
    (tmp_path/'previews').symlink_to(external, target_is_directory=True)
    monkeypatch.setattr('backend.main.export_ranges', lambda *_: pytest.fail('export must not start'))
    monkeypatch.setattr('backend.main.generate_preview', lambda *a, **kw: pytest.fail('preview must not start'))
    assert client.post(PREVIEW, json=selection()).status_code == 503
    assert list(external.iterdir()) == []


def test_cross_order_and_simulated_payment_disabled(tmp_path, client):
    token = str(uuid4()); wrong = str(uuid4())
    response = client.post(ORDER, json={'ranges':[selection()]}, headers={'X-Order-Token':token})
    url = '/api/orders/'+response.json()['id']
    assert client.get(url, headers={'X-Order-Token':wrong}).status_code == 404
    assert client.get(url+'/files', headers={'X-Order-Token':wrong}).status_code == 404
    assert client.get(url+'/files', headers={'X-Order-Token':token}).status_code == 409
    assert client.post(url+'/simulate-payment', headers={'X-Order-Token':token}).status_code == 404
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    with store.connection() as db:
        assert db.execute('SELECT status, price_cents FROM orders').fetchone()[:] == ('pending_payment',500)
