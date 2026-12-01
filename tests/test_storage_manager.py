from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4
import pytest
from backend.orders import OrderStore
from recorder.storage_manager import run
from recorder.storage_lock import storage_lock

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)

@pytest.fixture
def storage(tmp_path):
    OrderStore(tmp_path / 'database' / 'orders.sqlite3')
    return tmp_path


def session(root, age, court='court01', duration=60):
    start = NOW - timedelta(days=age)
    folder = root / 'recordings' / court / start.date().isoformat() / f'{start:%Y%m%dT%H%M%S.%fZ}-{uuid4().hex[:8]}'
    folder.mkdir(parents=True)
    (folder / '000000.ts').write_bytes(b'fixture')
    (folder / 'segments.csv').write_text(f'000000.ts,0,{duration}\n')
    for path in [folder, *folder.iterdir()]:
        os.utime(path, (start.timestamp(), start.timestamp()))
    return folder,start


def order(root,start,status):
    store = OrderStore(root/'database'/'orders.sqlite3')
    data = {'court':'court01','mode':'replay','delivery':'combined','ranges':[{'start':start.isoformat(),'end':(start+timedelta(seconds=10)).isoformat()}]}
    result=store.create(uuid4(),data,{'duration_seconds':10,'price_cents':500,'currency':'BRL'})
    with store.connection() as db:
        db.execute('UPDATE orders SET status=? WHERE id=?',(status,result['id']))
    return result['id']


def test_dry_run_and_apply(storage):
    old,_ = session(storage,8)
    young,_ = session(storage,6)
    assert [i.path for i in run(storage,now=NOW)] == [old]
    assert old.exists()
    run(storage,now=NOW,apply=True)
    assert not old.exists() and young.exists()
    assert (storage/'database'/'orders.sqlite3').exists()


@pytest.mark.parametrize('status',['pending_payment','paid','processing','failed','ready'])
def test_unresolved_or_missing_outputs_preserved(storage,status):
    old,start=session(storage,8)
    order(storage,start,status)
    assert run(storage,now=NOW,apply=True)==[]
    assert old.exists()


def test_completed_order_outputs_preserved(storage):
    old,start=session(storage,8)
    identifier=order(storage,start,'ready')
    output=storage/'exports'/'orders'/identifier/'melhores-momentos.mp4'
    output.parent.mkdir(parents=True)
    output.write_bytes(b'purchased')
    run(storage,now=NOW,apply=True)
    assert not old.exists() and output.read_bytes()==b'purchased'


def test_preview_and_unknown_files(storage):
    folder=storage/'previews'/'api'; folder.mkdir(parents=True)
    preview=folder/f'{uuid4()}.mp4'; preview.write_bytes(b'preview')
    other=folder/'unknown.mp4'; other.write_bytes(b'unknown')
    stamp=(NOW-timedelta(days=2)).timestamp()
    for p in (preview,other): os.utime(p,(stamp,stamp))
    run(storage,now=NOW,apply=True)
    assert not preview.exists() and other.exists()


def test_busy_storage(storage):
    with storage_lock(storage):
        with pytest.raises(RuntimeError,match='Storage busy'):
            run(storage,now=NOW,apply=True)


def test_missing_database(tmp_path):
    old,_=session(tmp_path,8)
    with pytest.raises(ValueError,match='database missing'):
        run(tmp_path,now=NOW,apply=True)
    assert old.exists()


def test_incomplete_and_recent_sessions_preserved(storage):
    old,_=session(storage,8)
    (old/'000001.ts').write_bytes(b'unindexed')
    recent,_=session(storage,9)
    os.utime(recent,(NOW.timestamp(),NOW.timestamp()))
    assert run(storage,now=NOW,apply=True)==[]
    assert old.exists() and recent.exists()


def test_session_crosses_cutoff(storage):
    old,_=session(storage,7,duration=60)
    assert run(storage,now=NOW)==[]
    assert old.exists()
