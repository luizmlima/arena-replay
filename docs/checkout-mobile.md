# Checkout Mobile v0.1

Requires Order Engine v0.1 (API v0.2). No new dependencies. The checkout lives in the existing cart and uses the existing mobile layout. Full-hour orders require a complete uninterrupted clock-hour block and are delivered as one MP4. Replay orders offer combined, individual or both formats.

## Run

From `frontend/`, run `npm test` (10 tests) and `npm run build`, then `npm run dev`. Keep FastAPI running on port 8000. Use the existing local test recordings. Select one or two clips, wait for the quote, choose delivery, and create an order. Confirm the status is `Aguardando pagamento`. Reload the page and use the `Meus pedidos` header link to return to the checkout. Refresh the order status. No real payment or video delivery is enabled.

## Implementation

- The order amount is calculated only on the server. Quotes are tied to the current court, mode and cart to avoid displaying stale values.
- The browser creates a UUID v4 checkout token using `crypto.randomUUID()` and saves the exact request before submitting. Retries reuse the original token and payload.
- The server returns an order identifier; the browser persists it along with the token and uses the `X-Order-Token` header for future reads. Tokens are not put in URLs.
- A local order history is available on the same browser/origin. Clearing site data loses access. This is not a cross-device recovery mechanism; do not share a browser profile containing private orders. The token is a bearer credential. HTTPS is required for remote deployment.
- No account, Pix, production security, retention pinning, or fulfillment is added here. Local storage is not a production identity solution; concurrent browser tabs and XSS risks require review before launch.

## Validation

10 Node unit tests (4 timeline + 6 checkout) and 55 Python tests passed in the packaging environment. TSX transpilation syntax was checked. Full React type checking/build and interactive mobile testing must be performed on the user's machine because the npm dependencies were unavailable in the packaging environment.
