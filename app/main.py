import json
import os
import re
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException

from app.gemini import GeminiError, GeminiQuotaError, GeminiTimeoutError, run_gemini
from app.schemas import AskRequest, AskResponse

app = FastAPI(title="Gemini CLI API", version="0.1.0")


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    expected = os.environ.get("API_KEY")
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="server misconfigured: API_KEY env var not set",
        )
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")

JSON_INSTRUCTION = (
    "\n\nReply with ONLY a single valid JSON value. "
    "Do not wrap in markdown code fences. Do not include any preamble or explanation."
)

_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)


def _strip_code_fence(text: str) -> str:
    m = _FENCE_RE.match(text)
    return m.group(1) if m else text.strip()


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse, dependencies=[Depends(require_api_key)])
async def ask(req: AskRequest) -> AskResponse:
    prompt = req.prompt
    if req.response_format == "json":
        prompt = prompt + JSON_INSTRUCTION

    try:
        parsed = await run_gemini(prompt, model=req.model)
    except GeminiTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc))
    except GeminiQuotaError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": "60"},
        )
    except GeminiError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    text = parsed.get("response")
    if not isinstance(text, str):
        raise HTTPException(status_code=502, detail="gemini returned no 'response' field")

    data = None
    if req.response_format == "json":
        cleaned = _strip_code_fence(text)
        try:
            data = json.loads(cleaned)
            text = cleaned
        except json.JSONDecodeError:
            # leave data=None, keep raw response so caller can inspect
            pass

    return AskResponse(
        response=text,
        data=data,
        session_id=parsed.get("session_id"),
        model=parsed.get("_model"),
        exec_time=parsed.get("_exec_time"),
    )
