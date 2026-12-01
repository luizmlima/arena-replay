from datetime import datetime, timedelta, time
from threading import Event, Thread
from unittest.mock import Mock
import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.orders import OrderStore
from backend.fulfillment import worker
from recorder.continuous import ARENA_ZONE
from recorder.maintenance import daily_tick, eligible, MARKER
from recorder.storage_lock import storage_lock
from test_storage_manager import session, NOW

@pytest.mark.parametrize('hour,minute,expected', [(3,59,False),(4,0,True),(12,0,True),(17,44,True),(17,45,False),(18,0,False),(0,0,False)])
def test_daily_window(hour,minute,expected):
    assert eligible(datetime(2026,12,1,hour,minute,tzinfo=ARENA_ZONE)) is expected


def test_daily_cleanup_checkpoint_survives_restart(tmp_path):
    OrderStore(tmp_path/'database'/'orders.sqlite3')
    old,_=session(tmp_path,8)
    assert daily_tick(tmp_path,NOW)=='applied'
    assert not old.exists()
    assert (tmp_path/MARKER).read_text().strip()=='2026-12-01'
    old2,_=session(tmp_path,9)
    assert daily_tick(tmp_path,NOW)=='already_done'
    assert old2.exists()
    assert daily_tick(tmp_path,NOW+timedelta(days=1))=='applied'
    assert not old2.exists()


def test_busy_retries_and_missing_db_not_marked(tmp_path):
    with storage_lock(tmp_path):
        assert daily_tick(tmp_path,NOW)=='busy'
    assert not (tmp_path/MARKER).exists()
    with pytest.raises(ValueError, match='database missing'):
        daily_tick(tmp_path,NOW)
    assert not (tmp_path/MARKER).exists()
    OrderStore(tmp_path/'database'/'orders.sqlite3')
    assert daily_tick(tmp_path,NOW)=='applied'


def test_idle_backend_allows_maintenance_and_busy_request_retries(tmp_path):
    with TestClient(create_app(tmp_path, test_payments=False)) as client:
        assert daily_tick(tmp_path,NOW)=='applied'
        with storage_lock(tmp_path,exclusive=True):
            response=client.get('/api/courts')
            assert response.status_code==503
            assert response.headers['Retry-After']=='5'
        assert client.get('/api/courts').status_code==200


def test_api_operation_holds_lock(tmp_path,monkeypatch):
    def check(*args):
        assert daily_tick(tmp_path,NOW)=='busy'
        return []
    monkeypatch.setattr('backend.main.load_catalog',check)
    with TestClient(create_app(tmp_path, test_payments=False)) as client:
        assert client.get('/api/courts/court01/recordings').status_code==200
    assert daily_tick(tmp_path,NOW)=='applied'


def test_worker_defers_claim_during_maintenance(tmp_path):
    stop=Event(); entered=Event()
    store=Mock()
    def claim():
        entered.set(); stop.set(); return None
    store.claim.side_effect=claim
    thread=Thread(target=worker,args=(tmp_path,store,stop))
    try:
        with storage_lock(tmp_path,exclusive=True):
            thread.start()
            assert not entered.wait(.2)
        assert entered.wait(3)
    finally:
        stop.set(); thread.join(timeout=4)
    assert not thread.is_alive()
    assert store.claim.call_count==1


def test_worker_holds_lock_while_processing(tmp_path,monkeypatch):
    stop=Event(); store=Mock()
    store.claim.return_value={'id':'test'}
    def fulfill(*args):
        assert daily_tick(tmp_path,NOW)=='busy'
        stop.set()
    monkeypatch.setattr('backend.fulfillment.fulfill',fulfill)
    worker(tmp_path,store,stop)
    store.finish.assert_called_once_with('test',True)
    assert not (tmp_path/MARKER).exists()
