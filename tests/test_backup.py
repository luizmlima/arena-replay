from datetime import UTC, datetime, timedelta
import sqlite3
from uuid import uuid4
import pytest
from backend.orders import OrderStore
from recorder.backup import create_snapshot, verify_snapshot, restore_latest, verified_snapshots, backup_status, snapshot_locked, DB, RESTORE_MARKER
from recorder.maintenance import daily_tick
from recorder.settings import Settings, save_settings, load_settings
from recorder.storage_lock import storage_lock, StorageBusy
from recorder.continuous import ARENA_ZONE


def populate(root):
    store=OrderStore(root/'database'/DB)
    token=uuid4()
    order=store.create(token,{'court':'court01','mode':'replay','delivery':'combined','ranges':[{'start':'2026-11-26T03:00:00+00:00','end':'2026-11-26T03:00:15+00:00'}]},{'duration_seconds':15,'price_cents':500,'currency':'BRL'})
    return store,token,order


def test_backup_includes_committed_wal_and_config(tmp_path):
    store,token,order=populate(tmp_path)
    settings=Settings('19:00','00:00','05:00');save_settings(tmp_path,settings)
    with sqlite3.connect(store.path) as db:
        db.execute('PRAGMA wal_autocheckpoint=0');db.execute("UPDATE orders SET status='paid'");db.commit()
        assert store.path.with_name(DB+'-wal').exists()
        folder=create_snapshot(tmp_path)
        assert verify_snapshot(folder)
    with sqlite3.connect(folder/DB) as db:
        assert db.execute('SELECT status FROM orders').fetchone()[0]=='paid'
    assert backup_status(tmp_path)['count']==1
    assert folder.stat().st_mode&0o077==0
    assert (folder/DB).stat().st_mode&0o077==0
    assert {p.name for p in folder.iterdir()}=={DB,'operations.json','manifest.json'}


def test_restore_falls_back_from_corrupt_newest_and_preserves_previous(tmp_path):
    store,token,order=populate(tmp_path)
    saved=Settings('19:00','00:00','05:00');save_settings(tmp_path,saved)
    first=create_snapshot(tmp_path)
    store.mark_test_paid(order['id'],token)
    second=create_snapshot(tmp_path)
    (second/DB).write_bytes(b'corrupt')
    save_settings(tmp_path,Settings())
    assert restore_latest(tmp_path)==(first,None)
    source,previous=restore_latest(tmp_path,apply=True)
    assert source==first and (previous/DB).is_file()
    assert load_settings(tmp_path)==saved
    assert store.get(order['id'],token)['status']=='pending_payment'
    with sqlite3.connect(previous/DB) as db:
        assert db.execute('SELECT status FROM orders').fetchone()[0]=='paid'


def test_daily_maintenance_creates_backup_once(tmp_path):
    populate(tmp_path)
    now=datetime(2026,12,1,4,tzinfo=ARENA_ZONE)
    assert daily_tick(tmp_path,now)=='applied'
    assert daily_tick(tmp_path,now+timedelta(minutes=1))=='already_done'
    assert [p.name for _,p in verified_snapshots(tmp_path)]==['daily-2026-12-01']


def test_backup_failure_prevents_cleanup(tmp_path,monkeypatch):
    populate(tmp_path)
    monkeypatch.setattr('recorder.maintenance.snapshot_locked',lambda *args: (_ for _ in ()).throw(OSError('disk full')))
    called=[];monkeypatch.setattr('recorder.maintenance.apply_plan',lambda *args: called.append(True))
    with pytest.raises(OSError):daily_tick(tmp_path,datetime(2026,12,1,4,tzinfo=ARENA_ZONE))
    assert not called and not (tmp_path/'.maintenance-last-success').exists()


def test_restore_refuses_busy_storage_and_missing_snapshot(tmp_path):
    populate(tmp_path)
    with storage_lock(tmp_path):
        with pytest.raises(StorageBusy):create_snapshot(tmp_path)
        with pytest.raises(StorageBusy):restore_latest(tmp_path,apply=True)
    with pytest.raises(ValueError,match='No verified backup'):restore_latest(tmp_path,apply=True)


def test_missing_database_not_silently_recreated(tmp_path):
    store,_,_=populate(tmp_path);create_snapshot(tmp_path);store.path.unlink()
    with pytest.raises(ValueError,match='backups exist'):OrderStore(store.path)
    restore_latest(tmp_path,apply=True)
    assert OrderStore(store.path).path.is_file()


def test_external_backup_and_isolated_restore(tmp_path,monkeypatch):
    original=tmp_path/'original';clone=tmp_path/'clone';external=tmp_path/'external'
    store,token,order=populate(original)
    monkeypatch.setenv('ARENA_BACKUP_DIR',str(external))
    folder=create_snapshot(original)
    assert folder.parent==external
    assert not (original/'backups').exists()
    restore_latest(clone,apply=True)
    assert OrderStore(clone/'database'/DB).get(order['id'],token)==order
    assert store.get(order['id'],token)==order


def test_interrupted_restore_blocks_db_open_until_recovery(tmp_path):
    store,_,_=populate(tmp_path);create_snapshot(tmp_path)
    (tmp_path/RESTORE_MARKER).write_text('interrupted')
    with pytest.raises(ValueError,match='Interrupted'):OrderStore(store.path)
    restore_latest(tmp_path,apply=True)
    assert not (tmp_path/RESTORE_MARKER).exists()


def test_daily_retention_keeps_fourteen(tmp_path):
    populate(tmp_path)
    now=datetime(2026,12,1,4,tzinfo=ARENA_ZONE)
    with storage_lock(tmp_path,exclusive=True):
        for i in range(15):
            day=now+timedelta(days=i);snapshot_locked(tmp_path,day,day.date())
    assert len(verified_snapshots(tmp_path))==14
