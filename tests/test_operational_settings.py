from datetime import datetime
import pytest
from recorder.settings import Settings,save_settings,load_settings
from recorder.continuous import RecordingWindow,parse_wall_time,ARENA_ZONE
from recorder.maintenance import eligible,maintenance_day,daily_tick
from backend.orders import OrderStore
from test_admin import admin,login,AUTH,make_order,PASSWORD
from backend.admin_auth import credentials_path, provision
from backend.main import create_app
from fastapi.testclient import TestClient
import time

def local(day,h,m=0):return datetime(2026,12,day,h,m,tzinfo=ARENA_ZONE)

def test_config_defaults_and_atomic_save(tmp_path):
    assert load_settings(tmp_path)==Settings()
    s=Settings('20:00','02:00','04:00');save_settings(tmp_path,s);assert load_settings(tmp_path)==s
    w=RecordingWindow(parse_wall_time(s.start),parse_wall_time(s.end))
    assert w.includes(local(1,21)) and not w.includes(local(1,18)) and not w.includes(local(2,2))

@pytest.mark.parametrize('args',[('18:00','18:00','04:00'),('18:00','00:00','23:00'),('18:00','00:00','17:45'),('24:00','00:00','04:00')])
def test_invalid_config(args):
    with pytest.raises(ValueError):Settings(*args)

def test_maintenance_crosses_midnight(tmp_path):
    s=Settings('08:00','20:00','22:00');save_settings(tmp_path,s)
    assert not eligible(local(1,21),s) and eligible(local(1,22),s)
    assert maintenance_day(local(2,4),s)==local(1,22).date()
    assert not eligible(local(2,7,45),s)
    OrderStore(tmp_path/'database'/'orders.sqlite3')
    assert daily_tick(tmp_path,local(1,22))=='applied'
    assert daily_tick(tmp_path,local(2,4))=='already_done'

def test_recorder_cli_reads_saved_schedule(tmp_path):
    import subprocess,sys
    save_settings(tmp_path,Settings('20:00','02:00','04:00'))
    r=subprocess.run([sys.executable,'-m','recorder.continuous','--root',str(tmp_path/'recordings'),'--check-schedule'],capture_output=True,text=True,check=True)
    assert '20:00-02:00' in r.stdout

def test_settings_auth_origin_persistence(tmp_path):
    c=admin(tmp_path);body={'start':'19:00','end':'01:00','maintenance':'05:00'}
    assert c.put('/api/admin/settings',headers=AUTH,json=body).status_code==401
    assert login(c).status_code==200
    assert c.put('/api/admin/settings',headers={'Origin':'http://evil.example'},json=body).status_code==403
    assert c.put('/api/admin/settings',headers=AUTH,json=body).status_code==200
    assert load_settings(tmp_path).start=='19:00' and c.get('/api/admin/overview').json()['defaults']['maintenance']=='05:00'
    assert c.put('/api/admin/settings',headers=AUTH,json=body|{'maintenance':'20:00'}).status_code==422
    assert load_settings(tmp_path).maintenance=='05:00'

def test_filter_and_detail(tmp_path):
    c=admin(tmp_path);assert login(c).status_code==200
    store=OrderStore(tmp_path/'database'/'orders.sqlite3');token,o=make_order(store,'ready');make_order(store,'pending_payment')
    with store.connection() as db:db.execute('UPDATE orders SET created_at=? WHERE id=?',('2026-12-01T01:00:00+00:00',o['id']))
    r=c.get('/api/admin/orders?court=court01&status=ready&start=2026-11-30&end=2026-11-30');assert r.json()['total']==1 and r.json()['simulated_paid_cents']==500
    r=c.get('/api/admin/orders/'+o['id']);assert r.status_code==200 and 'ranges' in r.json() and str(token) not in r.text and 'token_hash' not in r.text

def test_limit_and_repeated_password_login(tmp_path):
    c=admin(tmp_path)
    assert login(c).status_code==200
    assert c.post('/api/admin/logout',headers=AUTH).status_code==200
    assert login(c).status_code==200
    assert c.post('/api/admin/logout',headers=AUTH).status_code==200
    for _ in range(5):
        assert c.post('/api/admin/login',headers=AUTH,json={'password':'wrong password 1234'}).status_code==401
    assert login(c).status_code==429


def test_legacy_credentials_require_explicit_reset(tmp_path):
    import json
    c=admin(tmp_path);p=credentials_path(tmp_path)
    old=json.loads(p.read_text());old.pop('mode');old['totp']='OLDSEED';p.write_text(json.dumps(old))
    assert login(c).status_code==503
    with pytest.raises(ValueError):provision(tmp_path,PASSWORD)
    provision(tmp_path,PASSWORD,reset=True)
    assert 'totp' not in json.loads(p.read_text())
    assert login(c).status_code==200


def test_login_form_password_only(tmp_path):
    c=admin(tmp_path)
    html=c.get('/admin').text
    assert 'id="password"' in html and 'id="code"' not in html
    assert login(c).status_code==200
    assert c.get('/api/admin/overview').status_code==200

def test_credentials_private_and_public_routes_absent(tmp_path,monkeypatch):
    admin(tmp_path);p=credentials_path(tmp_path);assert p.stat().st_mode&0o777==0o600 and PASSWORD not in p.read_text()
    monkeypatch.setenv('ARENA_ADMIN_PASSWORD',PASSWORD)
    c=TestClient(create_app(tmp_path));assert c.get('/admin').status_code==404 and c.put('/api/admin/settings',json={}).status_code==404

def test_session_expires(tmp_path,monkeypatch):
    import backend.admin_server as mod
    c=admin(tmp_path);assert login(c).status_code==200
    future=time.monotonic()+1801;monkeypatch.setattr(mod.time,'monotonic',lambda:future)
    assert c.get('/api/admin/overview').status_code==401
