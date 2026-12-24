"""Loopback-only pilot UI and API; never serve the storage tree."""
from pathlib import Path
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from backend.main import create_app


def create_pilot_app(dist: Path = Path('frontend/dist'), storage: Path = Path('storage'),
                     *, test_payments: bool | None = None, pix_provider=None, pix_webhook_secret: str | None = None):
    dist = dist.resolve(strict=True)
    index = dist / 'index.html'
    if not index.is_file() or index.is_symlink():
        raise RuntimeError('Build the frontend before starting the pilot site.')
    app = create_app(storage, test_payments=test_payments, pix_provider=pix_provider, pix_webhook_secret=pix_webhook_secret)
    app.mount('/assets', StaticFiles(directory=dist/'assets', follow_symlink=False), name='assets')

    @app.get('/', include_in_schema=False)
    def site():
        return FileResponse(index, media_type='text/html', headers={'Cache-Control': 'no-store'})

    return app
