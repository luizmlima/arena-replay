from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4
import sqlite3

from fastapi.testclient import TestClient
from backend.main import create_app
from backend.orders import OrderStore
from backend.fulfillment import Tickets
from recorder.storage_lock import storage_lock
from recorder.storage_manager import run, expire_exports_tick


def purchase(root):
    store = OrderStore(root/'database'/'orders.sqlite3')
    token = uuid4()
    now = datetime.now(UTC)
    selection = {'court':'court01','mode':'replay','delivery':'combined','ranges':[
        {'start':(now-timedelta(hours=1)).isoformat(),'end':(now-timedelta(minutes=59)).isoformat()}]}
    order = store.create(token, selection, {'duration_seconds':60,'price_cents':500,'currency':'BRL'})
    identifier = UUID(order['id'])
    store.mark_test_paid(identifier,token)
    store.claim()
    path = root/'exports'/'orders'/str(identifier)/'melhores-momentos.mp4'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'video')
    store.finish(str(identifier),True)
    return store, identifier, token, path


def age(store, identifier, delta):
    with store.connection() as db:
        db.execute('UPDATE orders SET ready_at=? WHERE id=?', ((datetime.now(UTC)-delta).isoformat(),str(identifier)))


def test_window_from_publication_and_no_extension(tmp_path):
    store, identifier, token, _ = purchase(tmp_path)
    before = store.get(identifier,token)
    deadline = datetime.fromisoformat(before['download_expires_at'])
    with store.connection() as db:
        ready = datetime.fromisoformat(db.execute('SELECT ready_at FROM orders').fetchone()[0])
    assert deadline-ready == timedelta(hours=2)
    store.finish(str(identifier),True)
    assert store.get(identifier,token)['download_expires_at'] == before['download_expires_at']
    age(store,identifier,timedelta(hours=2,seconds=1))
    assert store.get(identifier,token)['status']=='expired'
    assert store.ready(identifier) is None
    assert store.mark_test_paid(identifier,token)['status']=='expired'


def test_download_ticket_cannot_outlive_purchase(tmp_path):
    store, identifier, token, path = purchase(tmp_path)
    age(store,identifier,timedelta(hours=1,minutes=59))
    headers={'X-Order-Token':str(token)}
    url=f'/api/orders/{identifier}'
    with TestClient(create_app(tmp_path,test_payments=False)) as client:
        order=client.get(url,headers=headers).json()
        files=client.get(url+'/files',headers=headers).json()
        link=files[0]['url']
        expiry=int(parse_qs(urlsplit(link).query)['expires'][0])
        assert expiry==int(datetime.fromisoformat(order['download_expires_at']).timestamp())
        assert client.get(link).status_code==200
        age(store,identifier,timedelta(hours=2,seconds=1))
        assert path.exists()  # authorization is independent of physical cleanup
        assert client.get(link).status_code==404
        assert client.get(url+'/files',headers=headers).status_code==410
        assert client.get(url,headers={'X-Order-Token':str(uuid4())}).status_code==404


def test_cleanup_preserves_active_downloads_and_order_history(tmp_path):
    store, identifier, token, path=purchase(tmp_path)
    now=datetime.now(UTC)
    assert not run(tmp_path,now=now)
    age(store,identifier,timedelta(hours=2,seconds=1))
    candidates=run(tmp_path,now=now)
    assert [(c.kind,c.path) for c in candidates]==[('export',path.parent)]
    with storage_lock(tmp_path):
        assert expire_exports_tick(tmp_path,now)=='busy'
        assert path.exists()
    assert expire_exports_tick(tmp_path,now)=='applied'
    assert not path.exists()
    assert expire_exports_tick(tmp_path,now)=='idle'
    assert store.get(identifier,token)['status']=='expired'
    with store.connection() as db:
        assert db.execute('SELECT price_cents,status FROM orders').fetchone()[:]==(500,'ready')


def test_unknown_export_contents_not_deleted(tmp_path):
    store,identifier,_,path=purchase(tmp_path)
    (path.parent/'unknown.txt').write_text('do not delete')
    age(store,identifier,timedelta(hours=3))
    assert expire_exports_tick(tmp_path,datetime.now(UTC))=='idle'
    assert path.exists()


def test_legacy_schema_migrates_without_reset(tmp_path):
    store,identifier,token,_=purchase(tmp_path)
    with sqlite3.connect(store.path) as db:
        db.execute('ALTER TABLE orders DROP COLUMN ready_at')
    migrated=OrderStore(store.path)
    order=migrated.get(identifier,token)
    assert order['status']=='ready'
    assert datetime.fromisoformat(order['download_expires_at'])>datetime.now(UTC)+timedelta(hours=1,minutes=59)
    assert OrderStore(store.path).get(identifier,token)['download_expires_at']==order['download_expires_at']
