"""One-command isolated sandbox drill; never changes the running systemd pilot."""
from __future__ import annotations

import argparse
import getpass
import os
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import uvicorn

from backend.main import create_app
from backend.pilot_server import create_pilot_app
from backend.pix_sandbox import MercadoPagoSandbox, MARKER, MARKER_TEXT, require_sandbox
from recorder.continuous import ARENA_ZONE
from recorder.demo_hour import create_demo_hour
from video_worker import probe_video


def run_drill(storage, provider, start):
    token = str(uuid4())
    headers = {'X-Order-Token': token}
    body = {'ranges': [{'start': start.isoformat(), 'end': (start + timedelta(minutes=10)).isoformat()}]}
    with TestClient(create_app(storage, test_payments=False, public_mode=False, pix_provider=provider)) as client:
        cfg = client.get('/api/checkout/config').json()
        assert cfg['pix_sandbox'] and not cfg['test_payments']
        r = client.post('/api/courts/court01/orders', json=body, headers=headers)
        assert r.status_code == 201, 'Local checkout failed'
        order = r.json()
        assert order['price_cents'] == 5000 and order['currency'] == 'BRL'
        url = '/api/orders/' + order['id']
        print('Arena reference:', order['id'], flush=True)
        assert client.get(url, headers={'X-Order-Token': str(uuid4())}).status_code == 404
        assert client.post(url+'/simulate-payment', headers=headers).status_code == 404
        assert client.get(url+'/files', headers=headers).status_code != 200
        print('PASS: server quote R$50, private order, no unpaid download or simulated approval', flush=True)
        r = client.post(url+'/pix', headers=headers)
        assert r.status_code == 200, 'Pix creation not verified; inspect same reference in test dashboard'
        pix = r.json()['pix']
        print('PASS: provider response verified; Pix state:', pix['state'], flush=True)
        print('QR code / image present:', bool(pix['qr_code']), bool(pix['qr_code_base64']), flush=True)
        again = client.post(url+'/pix', headers=headers)
        assert again.status_code == 200
        print('PASS: repeated checkout uses same persisted payment intent', flush=True)
        last = None
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            r = client.get(url, headers=headers)
            if r.status_code == 200:
                order = r.json()
                status = order['status']
                state = (order.get('pix') or {}).get('state')
                if (status, state) != last:
                    print('Arena / Pix:', status, '/', state, flush=True)
                    last = status, state
                if state == 'review' or status == 'failed':
                    raise RuntimeError('Payment or export requires review')
                if status == 'ready':
                    assert state == 'approved' and order['download_expires_at']
                    files = client.get(url+'/files', headers=headers)
                    assert files.status_code == 200 and len(files.json()) == 1
                    response = client.get(files.json()[0]['url'])
                    assert response.status_code == 200 and response.content
                    target = storage/'drill-download.mp4'
                    target.write_bytes(response.content)
                    duration = probe_video(target).duration
                    assert abs(duration-600) < 1, 'Unexpected download duration'
                    print(f'PASS: verified payment, export, signed download, {duration:.2f}s, {len(response.content)} bytes', flush=True)
                    print('DRILL COMPLETED; no real payment and no production data modified.', flush=True)
                    return
            time.sleep(5)
        raise RuntimeError('Timeout: inspect existing sandbox order before retrying')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true', help='New isolated browser test instead of automatic drill')
    parser.add_argument('--resume', type=Path, help='Resume an existing private sandbox; only with --serve')
    parser.add_argument('--webhook-test', action='store_true', help='Enable signed loopback notification endpoint; only with --serve')
    args = parser.parse_args()
    if (args.resume or args.webhook_test) and not args.serve:
        parser.error('--resume and --webhook-test require --serve')
    if args.resume:
        storage = args.resume.resolve(strict=True)
        require_sandbox(storage)
        db = storage/'database'/'orders.sqlite3'
        if not db.is_file() or db.is_symlink() or db.parent.is_symlink():
            parser.error('Existing sandbox database required')
    if not os.isatty(0):
        raise SystemExit('Run interactively; never pipe the credential into stdin.')
    if input('Confirm the Access Token is from the TESTE tab (type TESTE): ').strip() != 'TESTE':
        raise SystemExit('Aborted before provider requests.')
    provider = MercadoPagoSandbox(getpass.getpass('Access Token de TESTE (hidden): ').strip())
    # These settings only affect this process and its children.
    os.environ['ARENA_TEST_PAYMENTS'] = '0'
    os.environ['ARENA_PUBLIC_MODE'] = '0'
    os.environ.pop('ARENA_RECORDINGS_MOUNT_ID', None)
    os.umask(0o077)
    if not args.resume:
        storage = Path(tempfile.mkdtemp(prefix='.arena-pix-test-', dir=Path.home())).resolve()
        (storage/MARKER).write_text(MARKER_TEXT)
    day = datetime.now(ARENA_ZONE).date() - timedelta(days=1)
    start = datetime.combine(day, datetime.min.time(), ARENA_ZONE).replace(hour=18)
    print('Private sandbox:', storage, flush=True)
    if not args.resume:
        create_demo_hour(storage/'recordings', 'court01', day, 18)
        print('Synthetic court01:', day, '18:00–19:00', flush=True)
    if args.serve:
        secret = getpass.getpass('Webhook secret de TESTE (hidden): ').strip() if args.webhook_test else None
        if args.webhook_test and not secret:
            raise SystemExit('Webhook test requires a secret')
        app = create_pilot_app(storage=storage, test_payments=False, pix_provider=provider, pix_webhook_secret=secret)
        uvicorn.run(app, host='127.0.0.1', port=8002, proxy_headers=False, access_log=False)
    else:
        run_drill(storage, provider, start)


if __name__ == '__main__':
    main()
