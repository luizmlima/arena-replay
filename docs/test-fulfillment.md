# Test payment and fulfillment v0.1

Local development only. Start one Uvicorn process from the repository root:

```sh
ARENA_TEST_PAYMENTS=1 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Never expose this test mode to the internet or use its database in production.
Do not run multiple Uvicorn workers or use automatic reload in this mode.
Start the existing frontend with npm run dev. Create or reopen a pending order,
choose Simular pagamento, wait for the ready status, then Liberar downloads.
The database schema and previous orders are preserved. No money is transferred.
The worker serializes jobs and resumes interrupted processing on startup.
Finished videos are in storage/exports/orders/<order-id>/ and are not tracked by Git.
Download links are bearer capabilities, expire in 10 minutes, and are invalidated
on restart. The order token stays in the request header. Never share download URLs.

The worker reuses the catalog encoder (30 FPS, no audio). Full-hour exports can
be slow; shutdown waits for the current job. Failed jobs require manual diagnosis;
no retry UI yet. Pending/paid source retention, disk limits, automatic cleanup,
real Pix verification, production access controls and production job supervision
remain to be implemented. Do not delete source recordings or paid outputs.

Tests: python -m pytest -q (60); npm test (14). TSX syntax checked; full React build
requires installed npm dependencies on the development machine.
