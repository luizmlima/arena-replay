from datetime import date, datetime, timedelta
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from recorder.catalog import load_catalog
from recorder.continuous import ARENA_ZONE
from recorder.demo_hour import create_demo_hour


def test_demo_hour_and_order(tmp_path):
    day = date(2026, 11, 29)
    root = tmp_path / 'recordings'
    path = create_demo_hour(root, 'court01', day, 18)
    assert (path / 'DEMO_ONLY.txt').exists()
    segments = load_catalog(root, 'court01')
    assert len(segments) == 60
    start = datetime(2026, 11, 29, 18, tzinfo=ARENA_ZONE)
    end = start + timedelta(hours=1)
    assert segments[0].start == start and segments[-1].end == end
    assert all(a.end == b.start for a,b in zip(segments, segments[1:]))
    with pytest.raises(ValueError, match='overlaps'):
        create_demo_hour(root, 'court01', day, 18)
    body = {'mode': 'full_hour', 'ranges': [{'start': start.isoformat(), 'end': end.isoformat()}], 'delivery': 'combined'}
    with TestClient(create_app(tmp_path)) as client:
        r = client.post('/api/courts/court01/orders', json=body, headers={'X-Order-Token': str(uuid4())})
        assert r.status_code == 201, r.text
        assert r.json()['price_cents'] == 5000 and r.json()['duration_seconds'] == 3600
        segments[20].path.unlink()
        r = client.post('/api/courts/court01/orders', json=body, headers={'X-Order-Token': str(uuid4())})
        assert r.status_code == 422, r.text
