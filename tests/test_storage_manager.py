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


def test_abandoned_work_only_safe_stale_private_video_directories(storage):
    from recorder.storage_manager import TEMP_GRACE
    old = NOW - TEMP_GRACE - timedelta(minutes=1)
    roots = [storage/'exports'/'orders', storage/'previews'/'api']
    for root in roots:
        root.mkdir(parents=True)
    stale = [roots[0]/'job-1234abcd', roots[1]/'api-preview-abcd1234', roots[1]/'preview-abcd1234']
    recent = roots[0]/'job-abcd1234'
    unknown = roots[0]/'job-important'
    unsafe = roots[0]/'job-00000000'
    mixed = roots[0]/'job-11111111'
    fresh_child = roots[0]/'job-22222222'
    outside = storage/'keep.mp4'; outside.write_bytes(b'keep')
    for path in [*stale, recent, unknown, unsafe, mixed, fresh_child]:
        path.mkdir()
        (path/'partial.mp4').write_bytes(b'partial')
    (unsafe/'link.mp4').symlink_to(outside)
    (mixed/'keep.db').write_bytes(b'keep')
    nested=stale[0]/'output'/'catalog-1234abcd'
    nested.mkdir(parents=True)
    (nested/'piece00000.mp4').write_bytes(b'partial')
    for path in [*stale, unknown, unsafe, mixed]:
        for entry in [*path.rglob('*'), path]:
            if not entry.is_symlink():
                os.utime(entry, (old.timestamp(), old.timestamp()))
    os.utime(fresh_child, (old.timestamp(), old.timestamp()))
    os.utime(fresh_child/'partial.mp4', (NOW.timestamp(), NOW.timestamp()))
    for entry in [*recent.iterdir(), recent]:
        os.utime(entry, (NOW.timestamp(), NOW.timestamp()))
    assert set(i.path for i in run(storage,now=NOW)) == set(stale)
    assert all(p.exists() for p in stale)
    with storage_lock(storage):
        with pytest.raises(RuntimeError,match='Storage busy'):
            run(storage,now=NOW,apply=True)
    run(storage,now=NOW,apply=True)
    assert all(not p.exists() for p in stale)
    assert all(p.exists() for p in (recent,unknown,unsafe,mixed,fresh_child,outside))
    assert outside.read_bytes() == b'keep'


def test_staging_symlink_aborts_without_touching_source(storage):
    from recorder.storage_manager import DELETION_STAGE
    old,_ = session(storage,8)
    external=storage/'outside'; external.mkdir()
    (old.parent/DELETION_STAGE).symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError,match='Unsafe recording deletion stage'):
        run(storage,now=NOW,apply=True)
    assert old.exists() and not list(external.iterdir())
