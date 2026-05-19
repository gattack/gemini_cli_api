import asyncio
import json
from unittest.mock import patch

import pytest

from app import gemini
from app.gemini import GeminiError, GeminiQuotaError, GeminiTimeoutError, run_gemini


class FakeProc:
    def __init__(self, stdout: bytes, stderr: bytes, returncode: int, hang: bool = False):
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._hang = hang
        self.terminated = False
        self.killed = False

    async def communicate(self):
        if self._hang:
            await asyncio.sleep(10)
        return self._stdout, self._stderr

    def terminate(self):
        self.terminated = True
        # Simulate the process responding to SIGTERM so wait() returns promptly.
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


def _patch_exec(fake: FakeProc):
    async def fake_exec(*_args, **_kwargs):
        return fake
    return patch.object(gemini.asyncio, "create_subprocess_exec", new=fake_exec)


SAMPLE_JSON = {
    "session_id": "abc-123",
    "response": "Hello world",
    "stats": {
        "models": {
            "gemini-3-flash-preview": {"api": {"totalRequests": 3}},
            "gemini-2.5-flash-lite": {"api": {"totalRequests": 1}},
        }
    },
}


async def test_happy_path_returns_parsed_dict():
    stdout = json.dumps(SAMPLE_JSON).encode()
    with _patch_exec(FakeProc(stdout, b"", 0)):
        result = await run_gemini("hi")
    assert result["response"] == "Hello world"
    assert result["session_id"] == "abc-123"
    assert result["_model"] == "gemini-3-flash-preview"
    assert isinstance(result["_exec_time"], float)
    assert result["_exec_time"] >= 0


async def test_parses_when_stdout_has_noise_prefix():
    noise = b"Ripgrep is not available. Falling back to GrepTool.\n"
    stdout = noise + json.dumps(SAMPLE_JSON).encode()
    with _patch_exec(FakeProc(stdout, b"", 0)):
        result = await run_gemini("hi")
    assert result["response"] == "Hello world"


async def test_non_zero_exit_raises_gemini_error():
    with _patch_exec(FakeProc(b"", b"boom", 2)):
        with pytest.raises(GeminiError) as ei:
            await run_gemini("hi")
    assert ei.value.returncode == 2
    assert "boom" in ei.value.stderr


async def test_garbage_stdout_raises_gemini_error():
    with _patch_exec(FakeProc(b"not json at all", b"", 0)):
        with pytest.raises(GeminiError):
            await run_gemini("hi")


async def test_non_zero_with_429_in_stderr_raises_quota_error():
    with _patch_exec(FakeProc(b"", b"got HTTP 429 from upstream", 1)):
        with pytest.raises(GeminiQuotaError):
            await run_gemini("hi")


async def test_non_zero_with_resource_exhausted_raises_quota_error():
    with _patch_exec(FakeProc(b"", b"status: RESOURCE_EXHAUSTED, retry later", 1)):
        with pytest.raises(GeminiQuotaError):
            await run_gemini("hi")


async def test_non_zero_quota_is_subclass_of_geminierror():
    # callers that catch GeminiError generically should still catch quota errors
    with _patch_exec(FakeProc(b"", b"rate limit reached", 1)):
        with pytest.raises(GeminiError):
            await run_gemini("hi")


async def test_empty_response_with_no_token_usage_raises_quota_error():
    silent = {
        "session_id": "s",
        "response": "",
        "stats": {"models": {}},
    }
    stdout = json.dumps(silent).encode()
    with _patch_exec(FakeProc(stdout, b"", 0)):
        with pytest.raises(GeminiQuotaError):
            await run_gemini("hi")


async def test_empty_response_with_token_usage_does_not_raise_quota_error():
    # legitimate edge case (e.g. model refused for safety) — should NOT be classed as quota
    with_tokens = {
        "session_id": "s",
        "response": "",
        "stats": {"models": {"m": {"api": {"totalRequests": 1}, "tokens": {"total": 42}}}},
    }
    stdout = json.dumps(with_tokens).encode()
    with _patch_exec(FakeProc(stdout, b"", 0)):
        result = await run_gemini("hi")  # returns parsed dict; HTTP layer handles empty
    assert result["response"] == ""


async def test_timeout_terminates_process_and_raises():
    fake = FakeProc(b"", b"", 0, hang=True)
    with _patch_exec(fake):
        with pytest.raises(GeminiTimeoutError):
            await run_gemini("hi", timeout=0.05)
    assert fake.terminated is True
