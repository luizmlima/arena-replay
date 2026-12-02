import os
from pathlib import Path
import subprocess
from datetime import datetime, timedelta, UTC

import pytest

from recorder.benchmark import (estimated_bytes, source_command, publisher_command,
                                host_stats, process_snapshot, tree_ticks, manifest_stats, complete_hour, loopback_bytes)
from video_worker import probe_video


def test_estimate_four_streams_includes_margin():
    assert estimated_bytes(4, 3600) == 9_000_000_000
    assert estimated_bytes(.5, 72*3600) == 81_000_000_000


def test_publisher_never_encodes():
    cmd = publisher_command(Path('fixture.mp4'), 'rtsp://127.0.0.1:8554/benchmark/court01')
    assert cmd[cmd.index('-c:v') + 1] == 'copy'
    assert '-re' in cmd and '-stream_loop' in cmd


def test_fixture_video_real_h264(tmp_path):
    path = tmp_path / 'fixture.mp4'
    subprocess.run(source_command(path, .5, '320x240', 15), check=True)
    video = probe_video(path)
    assert video.codec == 'h264'
    assert video.width == 320 and video.height == 240
    assert video.duration == pytest.approx(12, abs=.15)


def test_process_tree_and_host_metrics():
    assert tree_ticks({1:(0,5),2:(1,12),3:(2,7),4:(0,90)}, [1]) == 24
    assert tree_ticks({1:(0,5)}, [999]) == 0
    assert tree_ticks(process_snapshot(), [os.getpid()]) >= 0
    total,idle,ram,available,iowait=host_stats()
    assert total >= idle >= iowait >= 0 and ram >= available > 0
    assert all(n >= 0 for n in loopback_bytes())


def test_manifest_only_counts_finalized_files(tmp_path):
    session=tmp_path/'recordings'/'court01'/'2026-11-30'/'test'
    session.mkdir(parents=True)
    (session/'000000.ts').write_bytes(b'test')
    (session/'000001.ts').write_bytes(b'test')
    (session/'segments.csv').write_text('000000.ts,0,10\n000001.ts,10,20\n000002.ts,20,30\npartial,')
    assert manifest_stats(tmp_path)['court01'] == (2,20)
    assert manifest_stats(tmp_path)['court02'] == (0,0)


def test_clock_hour_detection_preserves_gaps():
    base=datetime(2026,11,30,21,tzinfo=UTC)
    rows=[{'start':(base+timedelta(minutes=i)).isoformat(),'end':(base+timedelta(minutes=i+1)).isoformat()} for i in range(60)]
    assert complete_hour(rows)=={'start':base.isoformat(),'end':(base+timedelta(hours=1)).isoformat()}
    assert complete_hour(rows[:20]+rows[21:]) is None
    assert complete_hour(rows[1:]) is None


def test_api_jobs_concurrently_with_real_recorded_segments(tmp_path):
    import socket
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor
    from recorder.benchmark import api, preview_job, order_job
    from recorder.continuous import ffmpeg_command, new_session
    source = tmp_path / 'source.mp4'
    subprocess.run(source_command(source, .5, '320x240', 30), check=True)
    for court in ['court01', 'court02']:
        session = new_session(tmp_path/'recordings', court)
        cmd = ffmpeg_command('unused', session, 6)
        cmd[cmd.index('-rtsp_transport'):cmd.index('-map')] = ['-i', str(source)]
        subprocess.run(cmd, check=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    server = subprocess.Popen([sys.executable, '-c',
        'import sys,uvicorn; from pathlib import Path; from backend.main import create_app; '
        'uvicorn.run(create_app(Path(sys.argv[1]),test_payments=True,public_mode=False),host="127.0.0.1",port=int(sys.argv[2]),proxy_headers=False,access_log=False)',
        str(tmp_path),str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f'http://127.0.0.1:{port}'
    try:
        deadline = time.monotonic()+15
        while True:
            try:
                api(base, '/api/health', timeout=1)
                break
            except OSError:
                if server.poll() is not None or time.monotonic()>deadline:
                    raise
                time.sleep(.1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            preview = pool.submit(preview_job,base,'court01',2)
            order = pool.submit(order_job,base,'court02',2)
            assert preview.result(timeout=30)['bytes'] > 0
            assert order.result(timeout=30)['bytes'] > 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill(); server.wait()
