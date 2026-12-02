from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
import subprocess
import time

from fastapi.testclient import TestClient
from backend.main import create_app
from backend.orders import OrderStore
from backend.fulfillment import Tickets
from recorder.catalog import Segment
from video_worker import probe_video

BASE = datetime(2026, 11, 26, 3, tzinfo=UTC)


def create(client, delivery='both', token=None):
    headers = {'X-Order-Token': token or str(uuid4())}
    ranges = [{'start': (BASE+timedelta(seconds=a)).isoformat(), 'end': (BASE+timedelta(seconds=b)).isoformat()} for a,b in [(1,3),(4,6)]]
    response = client.post('/api/courts/court01/orders', headers=headers, json={'delivery':delivery,'ranges':ranges})
    assert response.status_code == 201, response.text
    return '/api/orders/'+response.json()['id'], headers


def test_real_export_and_protected_download(tmp_path, monkeypatch):
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=160x120:rate=30','-t','8','-c:v','libx264','-pix_fmt','yuv420p',str(source)], check=True)
    segments = [Segment(source, BASE, BASE+timedelta(seconds=8))]
    for module in ('backend.main','backend.fulfillment'):
        monkeypatch.setattr(module+'.load_catalog',lambda root,court:segments)
    with TestClient(create_app(tmp_path,test_payments=True)) as client:
        url,headers=create(client)
        wrong={'X-Order-Token':str(uuid4())}
        assert client.get(url+'/files',headers=headers).status_code==409
        assert client.post(url+'/simulate-payment',headers=wrong).status_code==404
        assert client.post(url+'/simulate-payment',headers=headers).status_code==200
        assert client.post(url+'/simulate-payment',headers=headers).status_code==200
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            state=client.get(url,headers=headers).json()['status']
            if state in ('ready','failed'):break
            time.sleep(.1)
        assert state=='ready'
        assert client.get(url+'/files',headers=wrong).status_code==404
        files=client.get(url+'/files',headers=headers).json()
        assert len(files)==3
        for f in files:
            response=client.get(f['url']);assert response.status_code==200
            assert response.headers['content-type']=='video/mp4'
            assert f['size_bytes']==len(response.content)==int(response.headers['content-length'])
            partial=client.get(f['url'],headers={'Range':'bytes=0-15'})
            assert partial.status_code==206 and partial.content==response.content[:16]
            assert partial.headers['content-range']==f"bytes 0-15/{f['size_bytes']}"
            dest=tmp_path/f['name'];dest.write_bytes(response.content)
            assert abs(probe_video(dest).duration-(4 if f['name']=='melhores-momentos.mp4' else 2))<.15
            assert client.get(f['url']+'x').status_code==404
            assert client.get(f['url'].split('?')[0]+'?expires=1&signature=x').status_code==404
        assert client.post(url+'/simulate-payment',headers=headers).json()['status']=='ready'


def test_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv('ARENA_TEST_PAYMENTS',raising=False)
    monkeypatch.setattr('backend.main.load_catalog',lambda root,court:[Segment(tmp_path/'a.ts',BASE,BASE+timedelta(seconds=8))])
    with TestClient(create_app(tmp_path)) as client:
        url,headers=create(client)
        assert client.get('/api/checkout/config').json()=={'test_payments':False}
        assert client.post(url+'/simulate-payment',headers=headers).status_code==404
        assert client.get(url,headers=headers).json()['status']=='pending_payment'


def test_worker_failure_never_releases_files(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.main.load_catalog',lambda root,court:[Segment(tmp_path/'a.ts',BASE,BASE+timedelta(seconds=8))])
    def fail(*args):raise RuntimeError('missing source')
    monkeypatch.setattr('backend.fulfillment.fulfill',fail)
    with TestClient(create_app(tmp_path,test_payments=True)) as client:
        url,headers=create(client)
        client.post(url+'/simulate-payment',headers=headers)
        for _ in range(100):
            state=client.get(url,headers=headers).json()['status']
            if state=='failed':break
            time.sleep(.05)
        assert state=='failed'
        assert client.get(url+'/files',headers=headers).status_code==409


def test_recovery_and_exclusive_claim(tmp_path):
    store=OrderStore(tmp_path/'orders.sqlite3')
    token=uuid4()
    order=store.create(token,{'court':'court01','mode':'replay','delivery':'combined','ranges':[]},{'duration_seconds':2,'price_cents':500,'currency':'BRL'})
    from uuid import UUID
    store.mark_test_paid(UUID(order['id']),token)
    assert store.claim()['id']==order['id']
    assert store.claim() is None
    store.recover_interrupted()
    assert store.claim()['id']==order['id']
    store.finish(order['id'],True)
    assert store.claim() is None


def test_expired_and_cross_file_tickets():
    tickets=Tickets();identifier=uuid4();expires=int(time.time())-1
    assert not tickets.valid(identifier,'a.mp4',expires,tickets.signature(identifier,'a.mp4',expires))
    expires+=1000
    assert not tickets.valid(identifier,'b.mp4',expires,tickets.signature(identifier,'a.mp4',expires))
