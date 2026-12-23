from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from backend.pilot_server import create_pilot_app
from recorder.deployment import StorageUnavailable, require_recordings_mount, require_recording_capacity
from recorder.storage_lock import StorageBusy, storage_lock


def test_mount_guard_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv('ARENA_RECORDINGS_MOUNT_ID', raising=False)
    require_recordings_mount(tmp_path)
    with storage_lock(tmp_path): pass


def test_missing_mount_no_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv('ARENA_RECORDINGS_MOUNT_ID', 'test-volume')
    storage = tmp_path/'storage'
    with pytest.raises(StorageUnavailable): require_recordings_mount(storage)
    with pytest.raises(StorageBusy):
        with storage_lock(storage): pytest.fail('Must not acquire lock')
    assert not storage.exists()


def test_mount_identity_and_unmount(tmp_path, monkeypatch):
    root = tmp_path/'recordings'; root.mkdir()
    marker = root/'.arena-recordings-id'; marker.write_text('test-volume\n')
    monkeypatch.setenv('ARENA_RECORDINGS_MOUNT_ID', 'test-volume')
    monkeypatch.setattr(Path, 'is_mount', lambda self: self == root)
    require_recordings_mount(tmp_path)
    marker.write_text('wrong-volume')
    with pytest.raises(StorageUnavailable): require_recordings_mount(tmp_path)
    marker.write_text('test-volume')
    monkeypatch.setattr(Path, 'is_mount', lambda self: False)
    with pytest.raises(StorageUnavailable): require_recordings_mount(tmp_path)


def test_mount_symlink_rejected(tmp_path, monkeypatch):
    target=tmp_path/'target'; target.mkdir()
    (target/'.arena-recordings-id').write_text('test-volume')
    (tmp_path/'recordings').symlink_to(target, target_is_directory=True)
    monkeypatch.setenv('ARENA_RECORDINGS_MOUNT_ID','test-volume')
    monkeypatch.setattr(Path,'is_mount',lambda self: True)
    with pytest.raises(StorageUnavailable): require_recordings_mount(tmp_path)


def test_reserve_does_not_block_maintenance(tmp_path, monkeypatch):
    monkeypatch.delenv('ARENA_RECORDINGS_MOUNT_ID', raising=False)
    (tmp_path/'recordings').mkdir()
    monkeypatch.setenv('ARENA_RECORDING_RESERVE_GIB','999999999')
    with pytest.raises(StorageUnavailable): require_recording_capacity(tmp_path)
    with storage_lock(tmp_path, exclusive=True): pass


def test_pilot_ui_only_build_and_api(tmp_path):
    dist=tmp_path/'dist'; dist.mkdir(); (dist/'assets').mkdir()
    (dist/'index.html').write_text('<html>pilot</html>')
    (dist/'assets'/'app.js').write_text('console.log(1)')
    storage=tmp_path/'storage'; storage.mkdir(); (storage/'secret.txt').write_text('private')
    (dist/'assets'/'escape.txt').symlink_to(storage/'secret.txt')
    with TestClient(create_pilot_app(dist,storage,test_payments=False)) as client:
        assert client.get('/?court=court02').text == '<html>pilot</html>'
        assert client.get('/assets/app.js').status_code==200
        assert client.get('/api/health').json()=={'status':'ok'}
        for path in ('/admin','/api/admin/overview','/storage/secret.txt','/assets/escape.txt','/assets/%2e%2e/index.html'):
            assert client.get(path).status_code==404


def test_missing_frontend_build(tmp_path):
    with pytest.raises((RuntimeError,OSError)):
        create_pilot_app(tmp_path, tmp_path/'storage',test_payments=False)
