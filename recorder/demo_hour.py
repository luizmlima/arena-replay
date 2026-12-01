"""Create one synthetic clock-hour for local testing; never run in production."""
from __future__ import annotations
import argparse
import shutil
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from recorder.catalog import load_catalog
from recorder.storage_lock import storage_lock
from recorder.continuous import ARENA_ZONE, COURTS


def create_demo_hour(root: Path, court: str, day: date, hour: int) -> Path:
    if court not in COURTS or not 0 <= hour <= 23:
        raise ValueError('Invalid court or hour')
    root = root.resolve()
    start = datetime.combine(day, datetime.min.time(), ARENA_ZONE).replace(hour=hour).astimezone(UTC)
    end = start + timedelta(hours=1)
    if any(s.start < end and start < s.end for s in load_catalog(root, court)):
        raise ValueError('The requested hour overlaps an existing recording; choose another date/hour.')
    parent = root / court / day.isoformat()
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / f'{start:%Y%m%dT%H%M%S.%fZ}-{uuid4().hex[:8]}'
    with TemporaryDirectory(prefix='.demo-', dir=root) as temp:
        work = Path(temp) / 'session'
        work.mkdir()
        source = work / '000000.ts'
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'testsrc2=size=160x120:rate=30', '-t', '60', '-an', '-c:v', 'libx264',
                        '-preset', 'ultrafast', '-g', '30', '-keyint_min', '30', '-sc_threshold', '0',
                        '-pix_fmt', 'yuv420p', '-f', 'mpegts', str(source)], check=True)
        rows = []
        for i in range(60):
            name = f'{i:06d}.ts'
            if i:
                shutil.copyfile(source, work / name)
            rows.append(f'{name},{i * 60},{(i + 1) * 60}\n')
        (work / 'segments.csv').write_text(''.join(rows), encoding='utf-8')
        (work / 'DEMO_ONLY.txt').write_text('Synthetic repeated test pattern; not a physical camera recording.\n', encoding='utf-8')
        work.rename(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, required=True)
    parser.add_argument('--court', choices=COURTS, default='court01')
    parser.add_argument('--hour', type=int, choices=range(24), default=18)
    parser.add_argument('--root', type=Path, default=Path('storage/recordings'))
    args = parser.parse_args()
    try:
        with storage_lock(args.root.resolve().parent):
            target = create_demo_hour(args.root, args.court, args.date, args.hour)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'Demo hour error: {exc}\n')
    print(f'Synthetic recording ready: {target}')

if __name__ == '__main__':
    main()
