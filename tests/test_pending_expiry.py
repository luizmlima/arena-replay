from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from backend.admin import snapshot
from backend.main import create_app
from backend.orders import OrderStore, payment_deadline
from recorder.storage_manager import run
from recorder.storage_lock import storage_lock
from test_storage_manager import NOW, session


@pytest.mark.parametrize('created,deadline', [
    ('2026-12-01T18:00:00-03:00', '2026-12-02T07:00:00+00:00'),
    ('2026-12-02T00:00:00-03:00', '2026-12-02T07:00:00+00:00'),
    ('2026-12-02T03:59:59-03:00', '2026-12-02T07:00:00+00:00'),
    ('2026-12-02T04:00:00-03:00', '2026-12-03T07:00:00+00:00'),
    ('2026-12-02T23:59:59+00:00', '2026-12-03T07:00:00+00:00'),
])
def test_deadline(created, deadline):
    assert payment_deadline(created).isoformat() == deadline


def create_order(root, start, created, status='pending_payment'):
    store = OrderStore(root/'database'/'orders.sqlite3')
    token = uuid4()
    order = store.create(token, {'court':'court01','mode':'replay','delivery':'combined',
        'ranges':[{'start':start.isoformat(),'end':(start+timedelta(seconds=10)).isoformat()}]},
        {'duration_seconds':10,'price_cents':500,'currency':'BRL'})
    with store.connection() as db:
        db.execute('UPDATE orders SET created_at=?,status=? WHERE id=?', (created.isoformat(), status, order['id']))
    return store, UUID(order['id']), token


def test_expiry_boundary_and_dry_run(tmp_path):
    old, start = session(tmp_path, 8)
    cutoff = NOW.replace(hour=7)
    store, identifier, token = create_order(tmp_path, start, cutoff-timedelta(hours=2))
    with store.connection() as db:
        row = db.execute('SELECT * FROM orders').fetchone()
    assert store.public(row, now=cutoff-timedelta(microseconds=1))['status']=='pending_payment'
    assert store.public(row, now=cutoff)['status']=='expired'
    assert not run(tmp_path, now=cutoff-timedelta(microseconds=1))
    assert [item.path for item in run(tmp_path, now=cutoff)] == [old]
    with store.connection() as db:
        assert db.execute('SELECT status FROM orders').fetchone()[0]=='pending_payment'
    assert old.exists()
    run(tmp_path, now=cutoff, apply=True)
    assert not old.exists()
    with store.connection() as db:
        assert tuple(db.execute('SELECT status, price_cents, ready_at FROM orders').fetchone())==('expired',500,None)
    assert store.get(identifier,token)['status']=='expired'
    assert store.mark_test_paid(identifier,token)['status']=='expired'
    assert store.claim() is None
    assert not run(tmp_path, now=cutoff, apply=True)


@pytest.mark.parametrize('status',['paid','processing','failed'])
def test_paid_hold_never_released_by_payment_cutoff(tmp_path,status):
    old,start=session(tmp_path,8)
    store,identifier,token=create_order(tmp_path,start,NOW-timedelta(days=2),status)
    assert not run(tmp_path,now=NOW,apply=True)
    assert old.exists()
    with store.connection() as db:
        assert db.execute('SELECT status FROM orders').fetchone()[0]==status


def test_unpaid_expiry_does_not_delete_young_recordings(tmp_path):
    young,start=session(tmp_path,1)
    store,identifier,token=create_order(tmp_path,start,NOW-timedelta(days=1))
    run(tmp_path,now=NOW,apply=True)
    assert young.exists()
    assert store.get(identifier,token)['status']=='expired'


def test_expired_order_api_cannot_pay_or_download(tmp_path):
    now=datetime.now(UTC)
    store,identifier,token=create_order(tmp_path,now-timedelta(days=2),now-timedelta(days=2))
    url=f'/api/orders/{identifier}'
    headers={'X-Order-Token':str(token)}
    with TestClient(create_app(tmp_path,test_payments=True)) as client:
        order=client.get(url,headers=headers).json()
        assert order['status']=='expired' and order['download_expires_at'] is None
        assert client.post(url+'/simulate-payment',headers=headers).json()['status']=='expired'
        assert client.get(url+'/files',headers=headers).status_code==410
        assert store.claim() is None
        assert client.get(url,headers={'X-Order-Token':str(uuid4())}).status_code==404
    assert not (tmp_path/'exports'/'orders'/str(identifier)).exists()


def test_admin_expired_unpaid_is_not_revenue(tmp_path):
    store,_,_=create_order(tmp_path,NOW-timedelta(days=2),NOW-timedelta(days=2))
    data=snapshot(tmp_path,store,10,now=NOW)
    assert data['counts']['expired']==1 and data['counts']['pending_payment']==0
    assert data['simulated_paid_cents']==0
