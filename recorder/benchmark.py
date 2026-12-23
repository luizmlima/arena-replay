"""Isolated Linux benchmark: real-time H.264 copy publishers, recorder and test API.
Never uses production orders or recordings. Requires a local MediaMTX on port 8554.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

from recorder.health import COURTS, read_health

GIB = 1024 ** 3
HZ = os.sysconf('SC_CLK_TCK')


def estimated_bytes(mbps: float, seconds: float) -> int:
    # Four streams; 25% overhead/reserve for TS and outputs (not a hard bound).
    return math.ceil(len(COURTS) * mbps * 1_000_000 / 8 * seconds * 1.25)


def source_command(path: Path, mbps: float, size: str, fps: int) -> list[str]:
    rate = str(round(mbps * 1000)) + 'k'
    return ['ffmpeg', '-hide_banner', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi',
            '-i', f'testsrc2=size={size}:rate={fps}', '-t', '12', '-an', '-c:v', 'libx264',
            '-preset', 'veryfast', '-threads', '4', '-pix_fmt', 'yuv420p', '-g', str(fps * 2),
            '-keyint_min', str(fps * 2), '-sc_threshold', '0', '-bf', '0', '-b:v', rate,
            '-minrate', rate, '-maxrate', rate, '-bufsize', str(round(mbps * 2000)) + 'k',
            '-x264-params', 'nal-hrd=cbr:force-cfr=1', str(path)]


def publisher_command(path: Path, url: str) -> list[str]:
    # Encoding is deliberately outside the measurement window; publishers only remux.
    return ['ffmpeg', '-hide_banner', '-v', 'warning', '-nostdin', '-re', '-stream_loop', '-1',
            '-i', str(path), '-map', '0:v:0', '-an', '-c:v', 'copy', '-f', 'rtsp',
            '-rtsp_transport', 'tcp', url]


def host_stats():
    values = [int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:9]]
    mem = {k.rstrip(':'): int(v) for k, v, *_ in
           (line.split() for line in Path('/proc/meminfo').read_text().splitlines()) if k in ('MemTotal:', 'MemAvailable:')}
    return sum(values), values[3] + values[4], mem['MemTotal'], mem['MemAvailable'], values[4]


def cpu_temperature_c(root: Path = Path('/sys/class/hwmon')):
    """Highest Intel core/package temperature, or None if unavailable."""
    values = []
    for sensor in root.glob('hwmon*'):
        try:
            if (sensor / 'name').read_text().strip() != 'coretemp':
                continue
            for probe in sensor.glob('temp*_input'):
                try:
                    value = int(probe.read_text()) / 1000
                    if -20 <= value <= 150:
                        values.append(value)
                except (OSError, ValueError):
                    continue
        except OSError:
            continue
    return max(values, default=None)


def loopback_bytes():
    for line in Path('/proc/net/dev').read_text().splitlines():
        if line.split(':',1)[0].strip() == 'lo':
            fields = line.split(':',1)[1].split()
            return int(fields[0]), int(fields[8])
    return 0, 0


def process_snapshot():
    result = {}
    for p in Path('/proc').iterdir():
        if not p.name.isdecimal():
            continue
        try:
            fields = (p / 'stat').read_text().rsplit(')', 1)[1].split()
            # Includes CPU of reaped children; active descendants are added separately.
            result[int(p.name)] = (int(fields[1]), sum(int(fields[i]) for i in (11, 12, 13, 14)))
        except (OSError, ValueError, IndexError):
            continue
    return result


def tree_ticks(snapshot, roots):
    family = set(roots) & snapshot.keys()
    while True:
        new = family | {pid for pid, (parent, _) in snapshot.items() if parent in family}
        if new == family:
            return sum(snapshot[p][1] for p in family)
        family = new


def manifest_stats(storage):
    result = {}
    for court in COURTS:
        count, seconds = 0, 0.0
        for path in (storage / 'recordings' / court).glob('*/*/segments.csv'):
            try:
                with path.open(newline='') as f:
                    for row in csv.reader(f):
                        if len(row) != 3:
                            continue  # possible concurrent incomplete write
                        try:
                            a, b = float(row[1]), float(row[2])
                            if 0 <= a < b and (path.parent / row[0]).is_file() and (path.parent / row[0]).stat().st_size > 0:
                                count += 1
                                seconds += b - a
                        except ValueError:
                            continue
            except OSError:
                continue
        result[court] = (count, round(seconds, 2))
    return result


def api(base, path, body=None, token=None, download=False, timeout=120):
    headers = {'Content-Type': 'application/json'} if body is not None else {}
    if token:
        headers['X-Order-Token'] = token
    req = Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with urlopen(req, timeout=timeout) as response:
        if download:
            size = 0
            while data := response.read(256 * 1024):
                size += len(data)
            if not size:
                raise ValueError('Empty video download')
            return size
        return json.load(response)


def available_range(base, court, seconds):
    segments = api(base, f'/api/courts/{court}/recordings', timeout=20)['segments']
    # Use a finalized segment, leaving margins for frame rounding.
    for segment in reversed(segments):
        start = datetime.fromisoformat(segment['start']) + timedelta(seconds=1)
        end = start + timedelta(seconds=seconds)
        if end + timedelta(seconds=1) <= datetime.fromisoformat(segment['end']):
            return {'start': start.isoformat(), 'end': end.isoformat()}
    raise ValueError(f'No finalized {seconds}s range in {court}')


def preview_job(base, court, seconds):
    begin = time.monotonic()
    selection = available_range(base, court, seconds)
    preview = api(base, f'/api/courts/{court}/preview', selection, timeout=240)
    generated = time.monotonic() - begin
    size = api(base, preview['url'], download=True)
    return {'kind': 'preview', 'court': court, 'generated_s': round(generated, 2),
            'total_s': round(time.monotonic() - begin, 2), 'bytes': size}


def complete_hour(segments):
    """Find a complete clock-aligned hour without crossing a recording gap."""
    intervals = sorted((datetime.fromisoformat(s['start']), datetime.fromisoformat(s['end'])) for s in segments)
    merged = []
    for start, end in intervals:
        if merged and start == merged[-1][1]:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    for start, end in reversed(merged):
        hour = start.replace(minute=0, second=0, microsecond=0)
        if hour < start:
            hour += timedelta(hours=1)
        if hour + timedelta(hours=1) <= end:
            return {'start': hour.isoformat(), 'end': (hour + timedelta(hours=1)).isoformat()}
    return None


def order_job(base, court, seconds, selection=None, timeout=240):
    begin = time.monotonic()
    full_hour = selection is not None
    if selection is None:
        selection = available_range(base, court, seconds)
    token = str(uuid4())
    order = api(base, f'/api/courts/{court}/orders', {'mode': 'full_hour' if full_hour else 'replay', 'delivery': 'combined', 'ranges': [selection]}, token)
    path = '/api/orders/' + order['id']
    api(base, path + '/simulate-payment', {}, token)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = api(base, path, token=token, timeout=15)['status']
        if status == 'ready':
            break
        if status == 'failed':
            raise RuntimeError('Fulfillment failed')
        time.sleep(3)
    else:
        raise TimeoutError(f'Order not ready after {timeout} seconds')
    generated = time.monotonic() - begin
    files = api(base, path + '/files', token=token)
    if not files:
        raise RuntimeError('No purchased files')
    size = sum(api(base, f['url'], download=True) for f in files)
    return {'kind': 'full_hour' if full_hour else 'order', 'court': court, 'generated_s': round(generated, 2),
            'total_s': round(time.monotonic() - begin, 2), 'bytes': size}


def stop_process(proc, group=False):
    if proc.poll() is not None:
        return
    try:
        if group:
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.send_signal(signal.SIGINT)
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        if group:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
        proc.wait()
    except ProcessLookupError:
        pass


def run(args):
    parent = Path(args.output).resolve()
    # Refuse production storage as a direct destination: always a fresh run directory.
    parent.mkdir(parents=True, exist_ok=True)
    duration = args.minutes * 60
    reserve = args.reserve_gib * GIB
    needed = estimated_bytes(args.bitrate_mbps, duration + (2100 if args.full_hour else 300)) + reserve
    free = shutil.disk_usage(parent).free
    if free < needed:
        raise ValueError(f'Insufficient space: need about {needed/GIB:.1f} GiB including reserve, have {free/GIB:.1f} GiB')
    run_dir = parent / ('run-' + datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
    run_dir.mkdir()
    storage = run_dir / 'data'
    storage.mkdir()
    fixture = run_dir / 'source.mp4'
    print(f'Report directory: {run_dir}', flush=True)
    subprocess.run(source_command(fixture, args.bitrate_mbps, args.size, args.fps), check=True)
    actual_mbps = fixture.stat().st_size * 8 / 12 / 1_000_000
    print(f'Pre-encoded source: {args.size} {args.fps} FPS, measured {actual_mbps:.2f} Mbps', flush=True)
    prefix = 'rtsp://127.0.0.1:8554'
    if not args.standard_paths:
        prefix += '/bench-' + uuid4().hex[:10]
    base = f'http://127.0.0.1:{args.port}'
    # Verify the port is available before creating the isolated API.
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', args.port))
    children = []
    handles = []
    jobs = []
    results = []
    samples = []
    errors = []
    pool = ThreadPoolExecutor(max_workers=2)
    recorder = server = None
    publishers = []
    begin = None
    status = 'incomplete'

    def launch(name, cmd):
        handle = (run_dir / f'{name}.log').open('wb')
        handles.append(handle)
        process = subprocess.Popen(cmd, stdout=handle, stderr=subprocess.STDOUT, start_new_session=True)
        children.append(process)
        return process

    def collect():
        for future, label in list(jobs):
            if future.done():
                jobs.remove((future, label))
                try:
                    item = future.result()
                    results.append(item)
                    print('Job:', item, flush=True)
                except Exception as exc:
                    errors.append(f'{label}: {type(exc).__name__}: {exc}')
                    print('Job failed:', errors[-1], flush=True)

    try:
        for court in COURTS:
            publishers.append(launch('publisher-' + court, publisher_command(fixture, prefix + '/' + court)))
        time.sleep(3)
        if any(p.poll() is not None for p in publishers):
            raise RuntimeError('RTSP publisher stopped. Check MediaMTX and publisher logs.')
        recorder = launch('recorder', [sys.executable, '-m', 'recorder.continuous', '--root', str(storage / 'recordings'),
                                     '--segment-seconds', str(args.segment_seconds), '--rtsp-base', prefix])
        server = launch('api', [sys.executable, '-c',
                        'import sys,uvicorn; from pathlib import Path; from backend.main import create_app; '
                        'uvicorn.run(create_app(Path(sys.argv[1]),test_payments=True,public_mode=False),host="127.0.0.1",port=int(sys.argv[2]),proxy_headers=False,access_log=False)',
                        str(storage), str(args.port)])
        deadline = time.monotonic() + 30
        while True:
            if server.poll() is not None:
                raise RuntimeError('Benchmark API failed to start')
            try:
                api(base, '/api/health', timeout=2)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Benchmark API unavailable')
                time.sleep(1)
        begin = time.monotonic()
        previous_time = begin
        previous_host = host_stats()
        previous_net = loopback_bytes()
        snap = process_snapshot()
        groups = {'publisher': [p.pid for p in publishers], 'recorder': [recorder.pid], 'api': [server.pid]}
        previous_ticks = {k: tree_ticks(snap, v) for k, v in groups.items()}
        baseline_free = shutil.disk_usage(parent).free
        next_job = max(2 * args.segment_seconds + 10, 30)
        cycle = 0
        full_hour_started = False
        fields = ['elapsed_s', 'phase', 'host_cpu_pct', 'host_ram_used_mib', 'host_ram_available_mib',
                  'disk_free_gib', 'disk_growth_mib', 'cpu_temperature_c', 'host_iowait_pct', 'loopback_rx_mbps', 'loopback_tx_mbps', 'publisher_cpu_pct_one_core', 'recorder_cpu_pct_one_core', 'api_cpu_pct_one_core']
        for c in COURTS:
            fields += [c + '_state', c + '_segments', c + '_manifest_seconds']
        with (run_dir / 'metrics.csv').open('w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            while True:
                time.sleep(args.sample_seconds)
                now = time.monotonic()
                elapsed = now - begin
                collect()
                if any(p.poll() is not None for p in children):
                    raise RuntimeError('A benchmark process exited; see logs')
                total, idle, total_mem, avail_mem, iowait = host_stats()
                total_diff = total - previous_host[0]
                cpu = 100 * (1 - (idle - previous_host[1]) / total_diff) if total_diff > 0 else 0
                io_pct = 100 * (iowait-previous_host[4])/total_diff if total_diff>0 else 0
                previous_host = (total, idle, total_mem, avail_mem, iowait)
                net = loopback_bytes()
                rx,tx = [round(max(0, a-b)*8/(now-previous_time)/1_000_000,3) for a,b in zip(net,previous_net)]
                previous_net = net
                disk = shutil.disk_usage(parent).free
                snap = process_snapshot()
                ticks = {k: tree_ticks(snap, v) for k, v in groups.items()}
                row = {'elapsed_s': round(elapsed, 1), 'phase': 'load' if jobs else 'recording',
                       'host_cpu_pct': round(cpu, 2), 'host_ram_used_mib': round((total_mem - avail_mem)/1024, 1),
                       'host_ram_available_mib': round(avail_mem/1024, 1), 'disk_free_gib': round(disk/GIB, 3),
                       'disk_growth_mib': round((baseline_free-disk)/1024**2, 1),
                       'cpu_temperature_c': cpu_temperature_c(),
                       'host_iowait_pct': round(io_pct, 2), 'loopback_rx_mbps': rx, 'loopback_tx_mbps': tx}
                for k in groups:
                    row[k+'_cpu_pct_one_core'] = round(max(0, ticks[k]-previous_ticks[k])*100/HZ/(now-previous_time), 2)
                previous_ticks, previous_time = ticks, now
                health = read_health(storage, datetime.now(UTC))
                counts = manifest_stats(storage)
                for c in COURTS:
                    row.update({c+'_state': health[c], c+'_segments': counts[c][0], c+'_manifest_seconds': counts[c][1]})
                writer.writerow(row)
                f.flush()
                samples.append(row)
                if row['cpu_temperature_c'] is not None and row['cpu_temperature_c'] >= 95:
                    raise RuntimeError('CPU temperature reached 95 C; benchmark stopped for review')
                if disk < reserve:
                    raise RuntimeError('Free-space reserve reached; benchmark stopped safely')
                if elapsed >= duration and not jobs:
                    status = 'completed'
                    break
                if elapsed < duration and elapsed >= next_job and not jobs:
                    if all(counts[c][0] >= 2 for c in COURTS):
                        c1, c2 = COURTS[cycle % 4], COURTS[(cycle+1) % 4]
                        hour = None
                        if args.full_hour and not full_hour_started and elapsed >= 3600:
                            hour = complete_hour(api(base, f'/api/courts/{c2}/recordings', timeout=20)['segments'])
                        order_label = 'full_hour' if hour else 'order'
                        if hour:
                            full_hour_started = True
                        jobs = [(pool.submit(preview_job, base, c1, args.clip_seconds), 'preview'),
                                (pool.submit(order_job, base, c2, args.clip_seconds, hour, 1800 if hour else 240), order_label)]
                        cycle += 1
                        next_job = elapsed + args.job_interval
                    else:
                        next_job = elapsed + args.sample_seconds
                if len(samples) % max(1, round(30/args.sample_seconds)) == 0:
                    print(f'{elapsed:.0f}s CPU {cpu:.1f}% RAM available {avail_mem/1024:.0f} MiB; '
                          f'cameras {health}; jobs {len(results)}', flush=True)
    except KeyboardInterrupt:
        errors.append('Interrupted by operator')
    except Exception as exc:
        errors.append(f'{type(exc).__name__}: {exc}')
    finally:
        # Stop the API first so no new work is accepted, then stop recorder while publishers still run.
        if server is not None:
            stop_process(server, group=True)
        if recorder is not None:
            stop_process(recorder)
        for p in publishers:
            stop_process(p, group=True)
        pool.shutdown(wait=True, cancel_futures=True)
        collect()
        for h in handles:
            h.close()
        final_counts = manifest_stats(storage)
        # These are observations, not a certification or physical-camera result.
        elapsed = samples[-1]['elapsed_s'] if samples else 0
        coverage = {c: round(final_counts[c][1]/elapsed*100, 1) if elapsed else 0 for c in COURTS}
        if status == 'completed' and not results:
            errors.append('No workload completed')
        if status == 'completed' and any(not any(r['kind']==k for r in results) for k in ('order','preview')):
            errors.append('Missing successful preview or order')
        if status == 'completed' and args.full_hour and not any(r['kind']=='full_hour' for r in results):
            errors.append('Requested full-hour order was not completed')
        if status == 'completed' and any(v < 95 for v in coverage.values()):
            errors.append('Manifest coverage below 95% on at least one court (approximate)')
        nonrecording = {c:sum(r[c+'_state']!='recording' for r in samples if r['elapsed_s']>2*args.segment_seconds+15) for c in COURTS}
        if status == 'completed' and any(nonrecording.values()):
            errors.append('Non-recording samples after warmup; inspect recorder logs')
        temperatures = [r['cpu_temperature_c'] for r in samples if r['cpu_temperature_c'] is not None]
        report = {'status': status if not errors else 'review_required', 'synthetic': True,
                  'requested_minutes': args.minutes, 'sampled_seconds': elapsed,
                  'encoder_requested': os.getenv('ARENA_VIDEO_ENCODER', 'cpu'),
                  'video_concurrency_requested': os.getenv('ARENA_VIDEO_CONCURRENCY', '2'),
                  'cpu_temperature_peak_c': max(temperatures, default=None),
                  'cpu_temperature_samples': len(temperatures),
                  'source_size': args.size, 'fps': args.fps, 'requested_mbps_per_camera': args.bitrate_mbps,
                  'measured_fixture_mbps': round(actual_mbps, 3), 'segment_seconds': args.segment_seconds,
                  'host_cpu_peak_pct': max((r['host_cpu_pct'] for r in samples), default=None),
                  'host_cpu_mean_pct': round(sum(r['host_cpu_pct'] for r in samples)/len(samples),2) if samples else None,
                  'host_iowait_peak_pct': max((r['host_iowait_pct'] for r in samples),default=None),
                  'publisher_cpu_peak_pct_one_core': max((r['publisher_cpu_pct_one_core'] for r in samples),default=None),
                  'recorder_cpu_peak_pct_one_core': max((r['recorder_cpu_pct_one_core'] for r in samples),default=None),
                  'api_cpu_peak_pct_one_core': max((r['api_cpu_pct_one_core'] for r in samples),default=None),
                  'ram_available_min_mib': min((r['host_ram_available_mib'] for r in samples),default=None),
                  'disk_free_min_gib': min((r['disk_free_gib'] for r in samples),default=None),
                  'manifest_counts_and_seconds': final_counts, 'approximate_coverage_pct': coverage,
                  'camera_nonrecording_samples_after_warmup': nonrecording,
                  'jobs': results, 'errors': errors}
        (run_dir / 'summary.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2), flush=True)
        print(f'Reports: {run_dir}/summary.json and metrics.csv', flush=True)
    return 0 if status == 'completed' and not errors else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--minutes', type=float, default=15)
    p.add_argument('--bitrate-mbps', type=float, default=4)
    p.add_argument('--size', choices=['1920x1080','1280x720'], default='1920x1080')
    p.add_argument('--fps', type=int, choices=[15,25,30], default=30)
    p.add_argument('--segment-seconds', type=int, default=60)
    p.add_argument('--clip-seconds', type=int, default=30)
    p.add_argument('--job-interval', type=int, default=120)
    p.add_argument('--sample-seconds', type=int, default=5)
    p.add_argument('--reserve-gib', type=int, default=10)
    p.add_argument('--output', default='storage/benchmarks')
    p.add_argument('--port', type=int, default=8765)
    p.add_argument('--standard-paths', action='store_true', help='Use court01–04 instead of unique paths; stop all other camera publishers first')
    p.add_argument('--full-hour', action='store_true', help='Also buy one recorded aligned clock-hour; requires at least 130 minutes')
    a = p.parse_args()
    if not (math.isfinite(a.minutes) and math.isfinite(a.bitrate_mbps) and 0.2 <= a.bitrate_mbps <= 20 and
            a.minutes*60 >= 2*a.segment_seconds+30 and 5 <= a.segment_seconds <= 120 and
            1 <= a.clip_seconds <= min(60,a.segment_seconds-2) and a.job_interval>=60 and 1<=a.sample_seconds<=30 and
            a.reserve_gib>=5 and 1024<=a.port<=65535 and (not a.full_hour or a.minutes>=130)):
        p.error('Invalid parameters; duration must allow two finalized segments and workload')
    if not sys.platform.startswith('linux') or not all(shutil.which(x) for x in ('ffmpeg','ffprobe')):
        p.error('Linux, FFmpeg and FFprobe required')
    def terminate(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    try:
        return run(a)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        p.exit(1, f'Benchmark error: {exc}\n')

if __name__ == '__main__':
    raise SystemExit(main())
