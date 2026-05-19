import asyncio
import json
import os
import re
import shutil
import time


DEFAULT_TIMEOUT = float(os.environ.get("GEMINI_TIMEOUT_SECONDS", "600"))


class GeminiError(RuntimeError):
    def __init__(self, message: str, *, returncode: int | None = None, stderr: str = "", stdout: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout


class GeminiTimeoutError(GeminiError):
    pass


class GeminiQuotaError(GeminiError):
    """Raised when gemini reports a rate limit / quota exhaustion (HTTP 429)."""
    pass


_QUOTA_RE = re.compile(
    r"(?i)(?:\b429\b|RESOURCE_EXHAUSTED|quota\s+exceeded|rate[\s_-]?limit|too\s+many\s+requests)"
)


def _looks_like_quota(*texts: str) -> bool:
    return any(_QUOTA_RE.search(t) for t in texts if t)


def _extract_json(stdout: str) -> dict:
    # gemini may prepend informational lines (e.g. "Ripgrep is not available...")
    # before the JSON body. Locate the first '{' and parse from there.
    idx = stdout.find("{")
    if idx == -1:
        raise GeminiError("no JSON object found in gemini stdout", stdout=stdout)
    try:
        return json.loads(stdout[idx:])
    except json.JSONDecodeError as exc:
        raise GeminiError(f"failed to parse gemini JSON: {exc}", stdout=stdout) from exc


def _primary_model(parsed: dict) -> str | None:
    models = parsed.get("stats", {}).get("models", {})
    if not isinstance(models, dict) or not models:
        return None
    # Pick the model with the most total requests; tie-break by name.
    def req_count(name: str) -> int:
        return models[name].get("api", {}).get("totalRequests", 0) or 0
    return max(models.keys(), key=lambda n: (req_count(n), n))


def _total_requests(parsed: dict) -> int:
    models = parsed.get("stats", {}).get("models", {})
    if not isinstance(models, dict):
        return 0
    return sum(int(m.get("api", {}).get("totalRequests", 0) or 0) for m in models.values())


def _total_tokens(parsed: dict) -> int:
    models = parsed.get("stats", {}).get("models", {})
    if not isinstance(models, dict):
        return 0
    return sum(int(m.get("tokens", {}).get("total", 0) or 0) for m in models.values())


async def run_gemini(
    prompt: str,
    *,
    model: str | None = None,
    timeout: float | None = None,
    binary: str | None = None,
) -> dict:
    """Run `gemini -p <prompt> -o json` and return the parsed response dict.

    Raises GeminiTimeoutError on timeout, GeminiError on non-zero exit or
    unparseable output.
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    exe = binary or shutil.which("gemini") or "gemini"
    args = [exe, "-p", prompt, "-o", "json"]
    if model:
        args.extend(["-m", model])

    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        raise GeminiTimeoutError(f"gemini timed out after {timeout}s") from exc

    elapsed = time.monotonic() - started

    stdout = stdout_b.decode("utf-8", errors="replace")
    stderr = stderr_b.decode("utf-8", errors="replace")

    if proc.returncode != 0:
        if _looks_like_quota(stderr, stdout):
            raise GeminiQuotaError(
                "gemini reported quota / rate-limit exhaustion",
                returncode=proc.returncode,
                stderr=stderr,
                stdout=stdout,
            )
        raise GeminiError(
            f"gemini exited with code {proc.returncode}",
            returncode=proc.returncode,
            stderr=stderr,
            stdout=stdout,
        )

    parsed = _extract_json(stdout)
    parsed.setdefault("_model", _primary_model(parsed))
    parsed["_exec_time"] = round(elapsed, 3)

    # Detect silent failure: empty response AND no real model work.
    # Most common cause is a rate-limit/quota hit that didn't propagate as a non-zero exit.
    response_text = parsed.get("response")
    if not response_text or not isinstance(response_text, str) or not response_text.strip():
        if _total_requests(parsed) == 0 or _total_tokens(parsed) == 0:
            raise GeminiQuotaError(
                "gemini returned empty response with no token usage "
                "(likely quota / rate-limit hit)",
                returncode=proc.returncode,
                stderr=stderr,
                stdout=stdout,
            )

    return parsed
