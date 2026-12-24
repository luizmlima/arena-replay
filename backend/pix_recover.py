"""Inspect/reconcile existing sandbox intent without ever creating a new charge."""
import argparse
import getpass
import os
from pathlib import Path
from uuid import UUID

from backend.fulfillment import worker_lease
from backend.orders import OrderStore
from backend.pix_sandbox import MercadoPagoSandbox, PixService, require_sandbox, PixError
from recorder.storage_lock import storage_lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('storage', type=Path)
    parser.add_argument('--bind-order', type=UUID)
    parser.add_argument('--provider-id')
    args = parser.parse_args()
    if bool(args.bind_order) != bool(args.provider_id):
        parser.error('Supply both --bind-order and --provider-id or neither')
    storage = args.storage.resolve(strict=True)
    require_sandbox(storage)
    db = storage/'database'/'orders.sqlite3'
    if not db.is_file() or db.is_symlink() or db.parent.is_symlink():
        raise SystemExit('Existing sandbox database required')
    if not os.isatty(0) or input('Confirm TESTE credential (type TESTE): ').strip() != 'TESTE':
        raise SystemExit('Aborted')
    provider = MercadoPagoSandbox(getpass.getpass('Access Token de TESTE (hidden): ').strip())
    with worker_lease(storage), storage_lock(storage):
        service = PixService(OrderStore(db), provider)
        service.recover()
        if args.bind_order:
            try:
                service.bind_missing(str(args.bind_order), args.provider_id)
            except PixError:
                raise SystemExit('Binding not verified; source hold retained') from None
        service.reconcile()
        with service.store.connection() as conn:
            for row in conn.execute('SELECT o.id,o.status,o.payment_hold,p.state,p.provider_id FROM orders o JOIN pix_sandbox p ON o.id=p.order_id'):
                print(dict(row))
    print('Reconciliation complete; no new charge or export started.')


if __name__ == '__main__':
    main()
