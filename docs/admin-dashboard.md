# Admin dashboard v0.1

Read-only mobile-first dashboard, served directly by FastAPI at `/admin` (port 8000). No frontend changes or new dependencies. Local development only.

## Run

From the project root in zsh, choose an ASCII password of at least 16 characters (letters, digits, punctuation; no spaces). Enter it without echoing it to the terminal:

```sh
read -rs 'ARENA_ADMIN_PASSWORD?Admin password: '
echo
export ARENA_ADMIN_PASSWORD
ARENA_TEST_PAYMENTS=1 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Visit http://127.0.0.1:8000/admin. Enter the same password. The admin API expects `Authorization: Bearer <password>`; it is disabled when the environment variable is absent or shorter than 16 characters. Keep the server bound to loopback. Do not use this authentication design on the public internet. The page stores credentials in memory only; reloading requires login again. To disable, stop the server, run `unset ARENA_ADMIN_PASSWORD`, and restart.

## Scope

- Read-only order counts and last 30 orders (API limit up to 100). No checkout tokens or hashes are returned.
- Amounts are simulated, not actual revenue. Paid, processing, ready and failed statuses represent simulated paid orders in the current prototype.
- Four courts show the last completed segment by file modification time; a recent segment means no more than 120 seconds old. This is not live camera connectivity or a validated video integrity check. Demo recordings may show recent modification times regardless of their synthetic timestamps.
- Disk capacity refers to the filesystem containing the storage directory, not just Arena Replay usage.
- Last successful scheduled maintenance is read from its existing marker; manual cleanup does not update that marker.
- Schedule and retention are displayed as reference defaults, not detected active process configuration.
- No changes to orders, prices, schedule, retention or recording control. No production authentication, rate limiting, user management, real payment reconciliation or operational alerts yet.

## Validation

`uv run python -m pytest -q` (103 tests expected). Open the dashboard in Firefox responsive mode and verify the login, four courts, orders, refresh and logout at mobile width.
