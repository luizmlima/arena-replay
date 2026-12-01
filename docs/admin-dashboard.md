# Private administration v0.2.1

## Install and start
Stop both old backend and scheduled recorder/maintenance before extracting the update.
Run `uv run python -m pytest -q`. This update does not modify the React player UI.

From the repository root, run once:

    uv run python -m backend.admin_auth

Choose a unique 16–128 character password and confirm it. No authenticator is
required in this local-only password mode. Never share the password or the
credentials file. Credentials are kept in `storage/config/admin-credentials.json`
(0600), outside Git. Password uses scrypt with a random salt. If migrating from
v0.2 credentials (TOTP), stop admin service and run the same command with
`--reset`. Legacy credentials are rejected until explicitly replaced; the reset
replaces only the credentials file, not operational settings or orders.

Private administration:

    uv run python -m uvicorn backend.admin_server:app --host 127.0.0.1 --port 8001 --no-proxy-headers

Open http://127.0.0.1:8001/admin. Public API on port 8000 has NO administrative
routes. No public proxy must forward to port 8001. Use the local computer only
for now. For future remote administration, configure an authenticated private
SSH tunnel or equivalent private VPN and test firewall/network isolation. Never
bind the admin service to 0.0.0.0. Use HTTPS if serving over a network. HTTP
loopback cookies intentionally omit Secure, so remote HTTP access is unsupported.
Sessions expire after 30 minutes; login/logout and attempts are logged, in-memory
rate limiting after five failures in five minutes. Only one active session.
Rate limits and sessions are process-local; restarting
clears them. A real production security review, host/service privilege isolation,
HTTPS for the customer-facing API, backup and security tests remain mandatory.

Public API (local simulation only):

    ARENA_TEST_PAYMENTS=1 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

## Operation
The three editable times are saved atomically in `storage/config/operations.json`.
Default 18:00–00:00, maintenance 04:00, seven-day retention. Maintenance must be
outside recording and more than 15 minutes before recording starts. Settings are
read every two seconds by scheduled recorder and every 30 seconds by maintenance.
Explicit CLI `--start`/`--end` override respective configured settings; do not use
those overrides during normal operation. The services must run independently;
saving settings does not launch stopped processes.

    uv run python -m recorder.continuous --check-schedule
    uv run python -m recorder.continuous --scheduled
    uv run python -m recorder.maintenance --scheduled --apply

Keep maintenance and recording on the same storage root as the APIs. Changing the
maintenance hour does not force a second execution on an already completed date.
The dashboard shows filtered simulated sales by order creation date, not bank
settlement date; it never exposes buyer tokens. Details show selection ranges,
order status, duration, delivery format and price. No manual payment approval,
cancellation, deletion, reprocessing, real payment or price editing is added.
Disk numbers use decimal GB from the API's byte fields. Last segment is not live
camera connectivity. The existing SQLite orders and media are not replaced.

## Validation
Check public `/admin` and `/api/admin/overview` return 404; private APIs reject
unauthenticated access. Test password-only login, logout, filters and details, valid
and invalid schedule changes, refresh/restart persistence, mobile layout at 390px.
Restore the default schedule after testing if desired. Do not expose either server
to the internet while test payments are enabled.

Password-only authentication is intentionally weaker than MFA. Keep the private
service on loopback; do not publish it. Reassess MFA before remote administration.
