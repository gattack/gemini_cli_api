import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.gemini import GeminiError, GeminiQuotaError, GeminiTimeoutError


@pytest.fixture
def stub_gemini(monkeypatch):
    calls: list[dict] = []

    def make_stub(result=None, *, raises: Exception | None = None):
        async def fake_run(prompt: str, *, model: str | None = None, **_):
            calls.append({"prompt": prompt, "model": model})
            if raises is not None:
                raise raises
            return result

        monkeypatch.setattr(main_module, "run_gemini", fake_run)
        return calls

    return make_stub


def test_ask_happy_path(client, stub_gemini):
    calls = stub_gemini(result={
        "session_id": "sess-1",
        "response": "pong",
        "stats": {"models": {"gemini-3-flash-preview": {"api": {"totalRequests": 1}}}},
        "_model": "gemini-3-flash-preview",
        "_exec_time": 1.234,
    })
    r = client.post("/ask", json={"prompt": "ping"})
    assert r.status_code == 200
    body = r.json()
    assert body["response"] == "pong"
    assert body["session_id"] == "sess-1"
    assert body["model"] == "gemini-3-flash-preview"
    assert body["exec_time"] == 1.234
    assert calls == [{"prompt": "ping", "model": None}]


def test_ask_empty_prompt_is_422(client, stub_gemini):
    stub_gemini(result={"response": "should not be called"})
    r = client.post("/ask", json={"prompt": ""})
    assert r.status_code == 422


def test_ask_timeout_maps_to_504(client, stub_gemini):
    stub_gemini(raises=GeminiTimeoutError("timed out"))
    r = client.post("/ask", json={"prompt": "ping"})
    assert r.status_code == 504


def test_ask_gemini_error_maps_to_502(client, stub_gemini):
    stub_gemini(raises=GeminiError("boom"))
    r = client.post("/ask", json={"prompt": "ping"})
    assert r.status_code == 502


def test_ask_quota_error_maps_to_429_with_retry_after(client, stub_gemini):
    stub_gemini(raises=GeminiQuotaError("rate limit"))
    r = client.post("/ask", json={"prompt": "ping"})
    assert r.status_code == 429
    assert r.headers.get("retry-after") == "60"


def test_ask_json_format_strips_fence_and_populates_data(client, stub_gemini):
    fenced = "```json\n{\"cto\": \"Leonard Liau\"}\n```"
    calls = stub_gemini(result={
        "session_id": "sess-2",
        "response": fenced,
        "stats": {"models": {"gemini-3-flash-preview": {"api": {"totalRequests": 1}}}},
        "_model": "gemini-3-flash-preview",
        "_exec_time": 2.0,
    })
    r = client.post("/ask", json={"prompt": "who is the CTO", "response_format": "json"})
    assert r.status_code == 200
    body = r.json()
    assert body["data"] == {"cto": "Leonard Liau"}
    assert body["response"] == '{"cto": "Leonard Liau"}'
    # prompt was augmented with the JSON instruction before being sent to gemini
    assert calls[0]["prompt"].startswith("who is the CTO")
    assert "ONLY a single valid JSON" in calls[0]["prompt"]


def test_ask_json_format_falls_back_when_unparseable(client, stub_gemini):
    stub_gemini(result={
        "session_id": "sess-3",
        "response": "I am not JSON at all",
        "stats": {"models": {}},
        "_model": None,
        "_exec_time": 1.0,
    })
    r = client.post("/ask", json={"prompt": "x", "response_format": "json"})
    assert r.status_code == 200
    body = r.json()
    assert body["data"] is None
    assert body["response"] == "I am not JSON at all"


def test_ask_text_format_does_not_augment_prompt(client, stub_gemini):
    calls = stub_gemini(result={
        "session_id": "s",
        "response": "hi",
        "stats": {"models": {}},
        "_model": None,
        "_exec_time": 0.1,
    })
    r = client.post("/ask", json={"prompt": "hello"})  # default response_format=text
    assert r.status_code == 200
    assert calls[0]["prompt"] == "hello"
    assert r.json()["data"] is None


def test_auth_missing_key_returns_401(auth_client, stub_gemini):
    stub_gemini(result={"response": "should not be reached"})
    r = auth_client.post("/ask", json={"prompt": "ping"})
    assert r.status_code == 401


def test_auth_wrong_key_returns_401(auth_client, stub_gemini):
    stub_gemini(result={"response": "should not be reached"})
    r = auth_client.post("/ask", json={"prompt": "ping"}, headers={"X-API-Key": "nope"})
    assert r.status_code == 401


def test_auth_correct_key_returns_200(auth_client, stub_gemini):
    stub_gemini(result={
        "session_id": "s",
        "response": "ok",
        "stats": {"models": {}},
        "_model": None,
        "_exec_time": 0.1,
    })
    r = auth_client.post(
        "/ask", json={"prompt": "ping"}, headers={"X-API-Key": "test-secret-key"}
    )
    assert r.status_code == 200
    assert r.json()["response"] == "ok"


def test_auth_unset_env_returns_503(monkeypatch, stub_gemini):
    # API_KEY env not set, auth dep raises 503
    monkeypatch.delenv("API_KEY", raising=False)
    from app.main import app, require_api_key
    app.dependency_overrides.pop(require_api_key, None)
    try:
        client = TestClient(app)
        r = client.post("/ask", json={"prompt": "x"}, headers={"X-API-Key": "anything"})
        assert r.status_code == 503
    finally:
        app.dependency_overrides[require_api_key] = lambda: None


def test_healthz_does_not_invoke_gemini(client, stub_gemini):
    calls = stub_gemini(result={"response": "should not be called"})
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert calls == []
