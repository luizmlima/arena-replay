import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.admin_server import create_admin_app
from backend.fulfillment import worker_lease
from backend.main import create_app
from backend.orders import OrderStore
from backend.public_security import MAX_BODY
from recorder.backup import RESTORE_MARKER


def test_runtime_connection_does_not_recreate_missing_db(tmp_path):
    store = OrderStore(tmp_path / 'database' / 'orders.sqlite3')
    store.path.unlink()
    with pytest.raises(sqlite3.OperationalError):
        with store.connection():
            pytest.fail('Missing database opened')
    assert not store.path.exists()


def test_cached_store_respects_restore_marker(tmp_path):
    store = OrderStore(tmp_path / 'database' / 'orders.sqlite3')
    (tmp_path / RESTORE_MARKER).write_text('interrupted')
    with pytest.raises(ValueError, match='Interrupted'):
        store.get(uuid4(), uuid4())


def test_worker_lease_exclusive_and_released(tmp_path):
    with worker_lease(tmp_path):
        with pytest.raises(RuntimeError, match='Another fulfillment worker'):
            with worker_lease(tmp_path):
                pytest.fail('Duplicate worker acquired')
    with worker_lease(tmp_path):
        pass


def test_duplicate_api_does_not_reset_processing_job(tmp_path):
    store = OrderStore(tmp_path / 'database' / 'orders.sqlite3')
    token = uuid4()
    order = store.create(token, {'court':'court01','ranges':[]},
                         {'duration_seconds':10,'price_cents':500,'currency':'BRL'})
    with store.connection() as db:
        db.execute("UPDATE orders SET status='processing'")
    with worker_lease(tmp_path):
        with pytest.raises(RuntimeError, match='Another fulfillment worker'):
            with TestClient(create_app(tmp_path, test_payments=True)):
                pytest.fail('Duplicate API started')
        from uuid import UUID
        assert store.get(UUID(order['id']), token)['status'] == 'processing'


def test_admin_body_is_bounded(tmp_path):
    client = TestClient(create_admin_app(tmp_path, testing=True))
    response = client.post('/api/admin/login', content=b'x' * (MAX_BODY + 1),
                           headers={'Origin':'http://testserver','Content-Type':'application/json'})
    assert response.status_code == 413


def test_audit_reports_missing_database_without_creating_it(tmp_path):
    from recorder.audit import inspect
    result = inspect(tmp_path)
    assert result['status'] == 'fail'
    assert not (tmp_path/'database'/'orders.sqlite3').exists()


def test_audit_checks_backup_and_missing_purchased_file(tmp_path):
    from recorder.audit import inspect
    from recorder.backup import create_snapshot
    from uuid import UUID
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    token = uuid4()
    order = store.create(token, {'court':'court01','mode':'replay','delivery':'combined','ranges':[]},
                         {'duration_seconds':10,'price_cents':500,'currency':'BRL'})
    store.mark_test_paid(UUID(order['id']),token)
    store.claim()
    store.finish(order['id'],True)
    create_snapshot(tmp_path)
    result = inspect(tmp_path)
    checks = {c['check']:c for c in result['checks']}
    assert checks['database_integrity']['status']=='ok'
    assert checks['verified_backups']['valid']==1
    assert checks['purchased_files']['missing_or_invalid_orders']==1
    output=tmp_path/'exports'/'orders'/order['id']/'melhores-momentos.mp4'
    output.parent.mkdir(parents=True)
    output.write_bytes(b'fixture')
    assert next(c for c in inspect(tmp_path)['checks'] if c['check']=='purchased_files')['status']=='ok'
    assert output.exists()
