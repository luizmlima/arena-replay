from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
import os

from fastapi.testclient import TestClient

from backend.admin import last_segment, snapshot
from backend.main import create_app
from backend.admin_server import create_admin_app
from backend.admin_auth import provision
from backend.orders import OrderStore

PASSWORD = 'local-admin-test-1234'
AUTH = {'Origin':'http://testserver'}

def admin(tmp_path):
    provision(tmp_path,PASSWORD)
    return TestClient(create_admin_app(tmp_path,testing=True))

def login(client):
    return client.post('/api/admin/login',headers=AUTH,json={'password':PASSWORD})


def test_admin_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv('ARENA_ADMIN_PASSWORD', raising=False)
    client = TestClient(create_app(tmp_path))
    assert client.get('/admin').status_code == 404
    assert client.get('/api/admin/overview', headers=AUTH).status_code == 404


def test_short_password_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv('ARENA_ADMIN_PASSWORD', 'short')
    assert TestClient(create_app(tmp_path)).get('/admin').status_code == 404


def test_admin_auth_and_assets(tmp_path, monkeypatch):
    client=admin(tmp_path)
    assert client.get('/api/admin/overview').status_code==401
    assert client.post('/api/admin/login',json={'password':PASSWORD}).status_code==403
    for path in ['/admin','/admin/app.js','/admin/style.css']:
        result=client.get(path)
        assert result.status_code==200 and PASSWORD not in result.text
        assert result.headers['cache-control']=='no-store'
    result=login(client)
    assert result.status_code==200 and 'HttpOnly' in result.headers['set-cookie']
    result=client.get('/api/admin/overview')
    assert result.status_code==200 and len(result.json()['cameras'])==4
    assert result.json()['disk']['total_bytes']>0
    assert client.post('/api/admin/logout',headers=AUTH).status_code==200
    assert client.get('/api/admin/overview').status_code==401


def make_order(store, status):
    token = uuid4()
    order = store.create(token, {'court':'court01','mode':'replay','delivery':'both','ranges':[]},
                         {'duration_seconds':30,'price_cents':500,'currency':'BRL'})
    if status != 'pending_payment':
        with store.connection() as db:
            db.execute('UPDATE orders SET status=? WHERE id=?', (status, order['id']))
    return token, order


def test_admin_counts_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv('ARENA_ADMIN_PASSWORD', PASSWORD)
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    tokens = [make_order(store,s)[0] for s in ['pending_payment','ready','failed','expired']]
    client=admin(tmp_path)
    assert login(client).status_code==200
    response=client.get('/api/admin/overview')
    d=response.json()
    assert d['simulated_paid_cents']==1000
    assert sum(d['counts'].values())==4
    assert len(d['orders'])==4
    assert d['counts']['pending_payment']==1
    assert 'token_hash' not in response.text and 'ranges' not in response.text
    for token in tokens:
        assert str(token) not in response.text and store.digest(token) not in response.text


def test_last_segment_not_unfinished(tmp_path):
    folder=tmp_path/'recordings'/'court01'/'2026-11-30'/'session'
    folder.mkdir(parents=True)
    (folder/'000000.ts').write_bytes(b'x')
    (folder/'000001.ts').write_bytes(b'x')
    (folder/'segments.csv').write_text('000000.ts,0,60\n')
    now=datetime.now(UTC)
    previous=(now-timedelta(seconds=5)).timestamp()
    os.utime(folder/'000000.ts',(previous,previous))
    assert abs(last_segment(tmp_path,'court01').timestamp()-previous)<0.01
    store=OrderStore(tmp_path/'database'/'orders.sqlite3')
    d=snapshot(tmp_path,store,30,now)
    assert d['cameras'][0]['recent_segment'] is True
    assert d['cameras'][1]['last_segment_at'] is None
    assert snapshot(tmp_path,store,30,now+timedelta(minutes=3))['cameras'][0]['recent_segment'] is False


def test_maintenance_marker(tmp_path):
    store=OrderStore(tmp_path/'database'/'orders.sqlite3')
    marker=tmp_path/'.maintenance-last-success'
    marker.write_text('2026-11-30\n')
    assert snapshot(tmp_path,store,30)['last_maintenance']=='2026-11-30'
    marker.write_text('bad')
    assert snapshot(tmp_path,store,30)['last_maintenance'] is None
