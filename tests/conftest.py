from __future__ import annotations

import os
import tempfile
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def tmp_db_path(tmp_path):
    return str(tmp_path / "test_tomato.db")


@pytest.fixture
def app_factory(tmp_path):
    created_apps = []

    def _make(**overrides):
        db_file = str(tmp_path / f"db_{len(created_apps)}.sqlite")
        defaults = dict(
            database_path=db_file,
            enable_eval_hooks=True,
            payment_webhook_secret="whsec_aiopen_r2_test",
            payment_webhook_tolerance_seconds=300,
            offer_ttl_seconds=30.0,
            rider_offline_seconds=60.0,
            dispatch_poll_interval_seconds=0.05,
            offer_sweep_interval_seconds=0.1,
            dispatch_retry_delay_seconds=0.1,
            location_flush_interval_seconds=0.2,
            dispatch_workers=4,
            rate_limit_enabled=True,
            rate_limit_requests_per_minute=2000,
            rate_limit_location_per_minute=5000,
            openai_api_key="",
        )
        defaults.update(overrides)
        settings = Settings(**defaults)
        app = create_app(custom_settings=settings)
        created_apps.append(app)
        return app

    return _make


@pytest_asyncio.fixture
async def client_and_app(app_factory):
    app = app_factory()
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app
