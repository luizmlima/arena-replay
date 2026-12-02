"""Isolated failure injection: no live storage, no physical disk filling, no real payments."""
import errno
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.orders import OrderStore
from recorder.backup import create_snapshot, restore_latest, verify_snapshot
from recorder.catalog import Segment
from recorder.continuous import Camera
from recorder.maintenance import daily_tick, MARKER
from recorder.storage_manager import run, DELETION_STAGE
from video_worker import probe_video
from test_storage_manager import session, NOW

BASE = datetime(2026, 11, 26, 3, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    # Never use a configured external backup directory or production GPU.
    monkeypatch.setenv('ARENA_BACKUP_DIR', str(tmp_path / 'isolated-backups'))
    monkeypatch.setenv('ARENA_VIDEO_ENCODER', 'cpu')
    monkeypatch.setenv('ARENA_STREAM_COPY', 'off')
    monkeypatch.delenv('ARENA_PUBLIC_MODE', raising=False)


def make_paid(root):
    store = OrderStore(root / 'database' / 'orders.sqlite3')
    token = uuid4()
    selection = {'court': 'court01', 'mode': 'replay', 'delivery': 'combined',
                 'ranges': [{'start': BASE.isoformat(), 'end': (BASE + timedelta(seconds=2)).isoformat()}]}
    order = store.create(token, selection, {'duration_seconds': 2, 'price_cents': 500, 'currency': 'BRL'})
    store.mark_test_paid(order['id'], token)
    return store, token, order


def wait_until(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.05)
    pytest.fail('Timed out waiting for test process')


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='FFmpeg required')
def test_killed_worker_recovers_same_order_and_real_video(tmp_path, monkeypatch):
    root = tmp_path / 'storage'
    store, token, order = make_paid(root)
    marker = tmp_path / 'partial-created'
    # A real child executes the production worker; only its encoder is replaced
    # with a deterministic pause after producing an incomplete temporary file.
    script = '''
import sys, time
from pathlib import Path
from threading import Event
import backend.fulfillment as f
from backend.orders import OrderStore
root, marker = map(Path, sys.argv[1:])
def interrupted(segments, ranges, output):
    output.write_bytes(b'partial')
    marker.write_text('ready')
    time.sleep(120)
f.load_catalog = lambda *a: []
f.export_ranges = interrupted
with f.worker_lease(root):
    f.worker(root, OrderStore(root/'database'/'orders.sqlite3'), Event())
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(root), str(marker)],
                             cwd=Path(__file__).resolve().parents[1])
    try:
        wait_until(lambda: marker.exists() or child.poll() is not None)
        assert marker.exists() and child.poll() is None
        assert store.get(order['id'], token)['status'] == 'processing'
        assert not (root/'exports'/'orders'/order['id']).exists()
    finally:
        if child.poll() is None:
            child.kill()  # SIGKILL: no Python finally/temporary directory cleanup.
        child.wait(timeout=5)
    assert child.returncode == -9
    abandoned = list((root/'exports'/'orders').glob('job-*'))
    assert len(abandoned) == 1
    assert list(abandoned[0].rglob('*.mp4'))
    assert store.get(order['id'], token)['status'] == 'processing'
    source = tmp_path / 'fixture.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=160x120:rate=30',
                    '-t','3','-c:v','libx264','-pix_fmt','yuv420p',str(source)], check=True, timeout=20)
    monkeypatch.setattr('backend.fulfillment.load_catalog', lambda *a: [Segment(source, BASE, BASE+timedelta(seconds=3))])
    headers = {'X-Order-Token': str(token)}
    url = '/api/orders/' + order['id']
    with TestClient(create_app(root, test_payments=True, public_mode=False)) as client:
        wait_until(lambda: client.get(url, headers=headers).json()['status'] in ('ready','failed'))
        assert client.get(url, headers=headers).json()['status'] == 'ready'
        files = client.get(url+'/files', headers=headers).json()
        assert len(files) == 1
        response = client.get(files[0]['url'])
        assert response.status_code == 200
        output = tmp_path/'download.mp4'; output.write_bytes(response.content)
        assert abs(probe_video(output).duration - 2) < .15
        with store.connection() as db:
            assert db.execute('SELECT COUNT(*) FROM orders').fetchone()[0] == 1
    # Grace period preserves recent staging; the next safe maintenance removes it.
    now = datetime.now(UTC)
    assert abandoned[0].exists()
    run(root, now=now, apply=True)
    assert abandoned[0].exists()
    stamp = (now - timedelta(hours=2)).timestamp()
    for path in [*abandoned[0].rglob('*'), abandoned[0]]:
        os.utime(path, (stamp, stamp))
    assert abandoned[0] in [item.path for item in run(root, now=now)]
    run(root, now=now, apply=True)
    assert not abandoned[0].exists()
    assert (root/'exports'/'orders'/order['id']/'melhores-momentos.mp4').is_file()


def test_enospc_during_export_never_releases_partial_video(tmp_path, monkeypatch):
    root = tmp_path/'storage'
    store, token, order = make_paid(root)
    monkeypatch.setattr('backend.fulfillment.load_catalog', lambda *a: [])
    def no_space(segments, ranges, output):
        output.write_bytes(b'incomplete')
        raise OSError(errno.ENOSPC, 'simulated disk full')
    monkeypatch.setattr('backend.fulfillment.export_ranges', no_space)
    url = '/api/orders/'+order['id']; headers = {'X-Order-Token':str(token)}
    with TestClient(create_app(root,test_payments=True,public_mode=False)) as client:
        wait_until(lambda: client.get(url,headers=headers).json()['status']=='failed')
        assert client.get(url+'/files',headers=headers).status_code == 409
        assert not (root/'exports'/'orders'/order['id']).exists()
        assert not list((root/'exports'/'orders').glob('job-*'))
    assert store.get(order['id'],token)['status']=='failed'


def test_corrupt_live_copy_blocks_cleanup_then_restores(tmp_path):
    root=tmp_path/'storage'
    store,token,order=make_paid(root)
    old,_=session(root,8)
    backup=create_snapshot(root)
    # This is a disposable SQLite database, not the user's database.
    store.path.write_bytes(b'not a sqlite database')
    with pytest.raises((sqlite3.Error, ValueError)):
        run(root,now=NOW,apply=True)
    assert old.exists()
    selected,previous=restore_latest(root,apply=True)
    assert selected==backup and (previous/store.path.name).read_bytes()==b'not a sqlite database'
    assert store.get(order['id'],token)['status']=='paid'
    assert verify_snapshot(backup)


def test_maintenance_retries_after_interruption_between_items(tmp_path,monkeypatch):
    root=tmp_path/'storage'
    OrderStore(root/'database'/'orders.sqlite3')
    old1,_=session(root,9); old2,_=session(root,8); young,_=session(root,1)
    real_remove=shutil.rmtree
    staged2 = old2.parent / DELETION_STAGE / old2.name
    def interrupt(path,*a,**kw):
        if Path(path)==staged2:
            raise OSError('simulated interruption before second recording')
        return real_remove(path,*a,**kw)
    with monkeypatch.context() as m:
        m.setattr('recorder.storage_manager.shutil.rmtree',interrupt)
        with pytest.raises(OSError,match='simulated interruption'):
            daily_tick(root,NOW)
    assert not old1.exists() and not old2.exists() and staged2.exists() and young.exists()
    assert not (root/MARKER).exists()
    assert daily_tick(root,NOW)=='applied'
    assert not old2.exists() and not staged2.exists() and young.exists()
    assert (root/MARKER).exists()


def test_camera_supervisor_restarts_killed_capture_process(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    children=[]
    def fake_capture(*a,**kw):
        # Real OS process, not a real camera/RTSP connection.
        p=real_popen([sys.executable,'-c','import time; time.sleep(120)'])
        children.append(p)
        return p
    monkeypatch.setattr('recorder.continuous.subprocess.Popen',fake_capture)
    camera=Camera('court01','rtsp://localhost/unused')
    try:
        camera.tick(tmp_path,60,0)
        first=camera.process; first_session=camera.session
        first.kill(); first.wait(timeout=5)
        camera.tick(tmp_path,60,0)
        assert camera.process is not first and camera.process.poll() is None
        assert camera.session != first_session and first_session.exists()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def test_unauthorized_admin_cannot_modify_settings(tmp_path):
    from backend.admin_server import create_admin_app
    from backend.admin_auth import provision
    from recorder.settings import load_settings
    root=tmp_path/'storage'
    provision(root,'test-only-admin-password')
    before=load_settings(root)
    client=TestClient(create_admin_app(root,testing=True))
    change={'start':'17:00','end':'00:00','maintenance':'04:00'}
    assert client.put('/api/admin/settings',json=change,headers={'Origin':'http://testserver'}).status_code==401
    assert client.put('/api/admin/settings',json=change,headers={'Origin':'https://untrusted.invalid'}).status_code==403
    assert load_settings(root)==before


@pytest.mark.parametrize("first_removed", ["000000.ts", "segments.csv"])
def test_partial_recording_deletion_resumes_safely(tmp_path,monkeypatch,first_removed):
    root=tmp_path/'storage'
    OrderStore(root/'database'/'orders.sqlite3')
    old,_=session(root,8); young,_=session(root,1)
    real_remove=shutil.rmtree
    staged = old.parent / DELETION_STAGE / old.name
    def interrupt(path,*a,**kw):
        if Path(path)==staged:
            (staged/first_removed).unlink()
            raise OSError('simulated interruption within recording directory')
        return real_remove(path,*a,**kw)
    with monkeypatch.context() as m:
        m.setattr('recorder.storage_manager.shutil.rmtree',interrupt)
        with pytest.raises(OSError,match='simulated interruption'):
            daily_tick(root,NOW)
    assert not (root/MARKER).exists()
    assert not old.exists() and staged.exists()
    # The staged manifest is no longer discoverable, including by catalog glob.
    assert staged/'segments.csv' not in list((root/'recordings'/'court01').glob('*/*/segments.csv'))
    assert any(item.path == staged for item in run(root, now=NOW))
    daily_tick(root,NOW)
    assert young.exists()
    assert not staged.exists(), 'Partially deleted old recording was skipped on retry'
