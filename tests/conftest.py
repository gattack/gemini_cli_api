import pytest
from fastapi.testclient import TestClient

from app.main import app, require_api_key


@pytest.fixture
def client() -> TestClient:
    # default fixture: auth disabled for the bulk of unit tests so they stay focused
    app.dependency_overrides[require_api_key] = lambda: None
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def auth_client(monkeypatch) -> TestClient:
    # auth enabled with a known key, for testing the auth layer itself
    monkeypatch.setenv("API_KEY", "test-secret-key")
    app.dependency_overrides.pop(require_api_key, None)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
