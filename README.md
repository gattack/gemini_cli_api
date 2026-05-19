# geminicli-api

A small, focused HTTP API that wraps the [`gemini`](https://geminicli.com) CLI so other services can ask Gemini questions over plain HTTP — single endpoint, JSON in / JSON out, with optional structured-output parsing.

```
client ──► FastAPI (POST /ask)
              │
              └──► `gemini -p <prompt> -o json` (subprocess)
                       │
                       └──► Google Gemini (via your CLI auth)
```

---

## Why this exists

The `gemini` CLI is great interactively but awkward to integrate from other services. This wrapper gives you:

- **HTTP semantics** — `POST /ask`, real status codes, clean JSON.
- **Structured output** — set `"response_format": "json"` and you get a parsed object back, not a string.
- **Proper error mapping** — quota hits become `429` with `Retry-After`, timeouts become `504`, malformed CLI output becomes `502`.
- **API-key auth** — one header, one env var. Safe to expose behind a tunnel.

It's intentionally tiny: ~150 lines of app code, ~23 tests.

---

## Requirements

- Python 3.11+
- [`gemini`](https://geminicli.com) CLI installed and authenticated (run `gemini` once interactively and log in with your Google account)
- [`uv`](https://docs.astral.sh/uv/) for dep management (or `pip`/`venv` — adapt the commands)

---

## Install

```bash
git clone https://github.com/gattack/gemini_cli_api.git
cd gemini_cli_api
uv venv
uv pip install -e ".[dev]"
```

This creates a `.venv/` and installs FastAPI, uvicorn, pydantic, and the dev test deps (pytest, httpx).

---

## Run

```bash
API_KEY="$(openssl rand -base64 32)" \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`API_KEY` is **required** — the server returns `503` for any `/ask` call if it's unset. Keep it on `127.0.0.1` unless you're explicitly publishing the service (see [Public exposure](#public-exposure)).

Optional env vars:

| Variable | Default | Purpose |
|---|---|---|
| `API_KEY` | _(required)_ | Value clients must send as `X-API-Key` |
| `GEMINI_TIMEOUT_SECONDS` | `600` | Max wall-clock seconds the subprocess can run before the wrapper kills it and returns 504 |

---

## API reference

### `GET /healthz`

Lightweight liveness probe. Does not invoke `gemini`. Always returns `200`:

```json
{ "status": "ok" }
```

No auth required (so it's safe to point a load balancer health check at it).

### `POST /ask`

Send a prompt to Gemini and get its response.

**Headers**

| Header | Required | Value |
|---|---|---|
| `Content-Type` | yes | `application/json` |
| `X-API-Key` | yes | Must match the server's `API_KEY` env var |

**Request body**

```json
{
  "prompt": "string (1–8000 chars)",
  "model": "string (optional, forwarded to gemini -m)",
  "response_format": "text" | "json"
}
```

- `prompt` — what to send to Gemini. Required, non-empty.
- `model` — optional, passes through as `gemini -m <model>` (e.g. `"gemini-2.5-flash"`).
- `response_format` — `"text"` (default) returns Gemini's raw output. `"json"` appends a "reply with raw JSON only, no fences" instruction to the prompt, strips markdown code fences from the response, and parses the result into the `data` field.

**Response body**

```json
{
  "response": "string (raw text, possibly multi-line)",
  "data": null | object | array | string | number,
  "session_id": "string",
  "model": "string (the model the answer came from)",
  "exec_time": 18.42
}
```

- `response` — the text Gemini produced (with markdown fences stripped when `response_format="json"`).
- `data` — populated only when `response_format="json"` **and** the response was valid JSON. Otherwise `null`.
- `session_id` — gemini's session ID, useful for log correlation.
- `model` — the model that actually generated the answer (gemini may auto-route).
- `exec_time` — wall-clock seconds the subprocess ran. Typical: 15–60s.

### Status codes

| Code | Meaning |
|---|---|
| `200` | OK |
| `401` | Missing or wrong `X-API-Key` header |
| `422` | Invalid request body (e.g. empty `prompt`) |
| `429` | Gemini quota / rate limit hit. Response includes `Retry-After: 60`. Detected via stderr keywords (`429`, `RESOURCE_EXHAUSTED`, `quota exceeded`, `rate limit`, `too many requests`) **or** empty response with zero token usage (silent quota cap) |
| `502` | `gemini` exited non-zero or returned unparseable output (non-quota errors only) |
| `503` | Server misconfigured (`API_KEY` env var not set) |
| `504` | `gemini` ran longer than `GEMINI_TIMEOUT_SECONDS` (default 600s) |

---

## Examples

Replace `YOUR_API_KEY` with the value of your `API_KEY` env var.

### Text response

```bash
curl -X POST http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_API_KEY' \
  -d '{"prompt": "who is airpaz.com CTO"}'
```

### Structured JSON response

Tell Gemini exactly what fields you want — explicit schema in the prompt makes `data` reliable:

```bash
curl -X POST http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_API_KEY' \
  -d '{
    "prompt": "Details about Swissotel Jakarta PIK Avenue. Return JSON with fields: name (string), address (object with street, district, city, postal_code, country), phone (string), website (string), star_rating (int), facilities (array of strings).",
    "response_format": "json"
  }'
```

Response shape (truncated):

```json
{
  "data": {
    "name": "Swissôtel Jakarta PIK Avenue",
    "address": {
      "street": "PIK Avenue Mall, Pantai Indah Kapuk Boulevard",
      "city": "Jakarta",
      "postal_code": "14470",
      "country": "Indonesia"
    },
    "phone": "+62 21 2257 1188",
    "star_rating": 5,
    "facilities": ["pool", "spa", "gym", "restaurants"]
  },
  "session_id": "...",
  "model": "gemini-3-flash-preview",
  "exec_time": 31.5
}
```

### Pick a specific model

```bash
curl -X POST http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_API_KEY' \
  -d '{"prompt": "summarize quantum entanglement in one paragraph", "model": "gemini-2.5-flash"}'
```

### Handle 429 (quota) in a client

```python
import time, httpx

def ask(prompt: str, *, max_retries: int = 3) -> dict:
    for attempt in range(max_retries):
        r = httpx.post(
            "http://127.0.0.1:8000/ask",
            headers={"X-API-Key": API_KEY},
            json={"prompt": prompt, "response_format": "json"},
            timeout=620,
        )
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(int(r.headers.get("Retry-After", "60")))
    raise RuntimeError("quota exhausted after retries")
```

---

## Tests

```bash
.venv/bin/pytest                                    # 22 unit tests, no real gemini calls (~0.1s)
RUN_INTEGRATION=1 .venv/bin/pytest -m integration   # 1 real gemini call (~15s)
```

The `integration` marker is opt-in via `RUN_INTEGRATION=1` and excluded by default via `pyproject.toml`'s `addopts`. This keeps the suite free and fast unless you explicitly want to verify the live CLI contract.

Coverage:

- `tests/test_gemini_unit.py` — subprocess wrapper: happy path, noise prefix handling, non-zero exits, garbage output, timeout, quota signal in stderr, `RESOURCE_EXHAUSTED`, silent-quota empty response.
- `tests/test_api_unit.py` — HTTP layer: auth (missing/wrong/correct key, 503 when env unset), error mapping, `response_format="json"` parsing + fence stripping + parse-failure fallback, `/healthz` does not invoke gemini.
- `tests/test_integration.py` — one real `gemini` call asserting non-empty response.

---

## Public exposure

The local-only default is deliberate. To publish:

### Option 1 — Cloudflare Quick Tunnel (zero setup)

```bash
cloudflared tunnel --url http://127.0.0.1:8000 --no-autoupdate
```

Outputs a `https://<random>.trycloudflare.com` URL. Caveats:

- URL is **random and ephemeral** — changes every time `cloudflared` restarts.
- `--no-autoupdate` is important: cloudflared auto-updates every 24h on free tier and **shuts itself down** to apply the update, killing your tunnel.
- For a stable URL, switch to a [named tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) on a domain you own.

### Option 2 — reverse proxy on a public VM

Bind uvicorn to `127.0.0.1` and front it with nginx/Caddy. Standard setup, not covered here.

### Security checklist before exposing

- [ ] `API_KEY` is set and strong (≥32 random bytes — `openssl rand -base64 32`)
- [ ] Don't commit `API_KEY` to git or paste it in screenshots/issues
- [ ] Consider per-IP rate limiting (e.g. [`slowapi`](https://slowapi.readthedocs.io/)) — your `gemini` quota is the bottleneck and a tight loop can drain it in seconds
- [ ] Consider a daily request counter so a single bad actor can't drain a day's free-tier quota

---

## Gemini quota notes (free tier)

If `gemini` is authenticated via personal Google OAuth (the default), you're on Google's free Code Assist quota. Approximate limits (these change — verify in [Google AI Studio Quotas](https://aistudio.google.com)):

| Model tier | Typical daily cap |
|---|---|
| **Pro** (Gemini 2.5 Pro, Gemini 3 Pro) | ~50–100 req/day |
| **Flash** (Gemini 2.5/3 Flash) | ~500–1,500 req/day |
| **Flash-Lite** / utility router | 10,000+/day |
| **Preview** models | Separate, often lower quotas |

Each `/ask` call typically consumes **3–5 underlying Gemini API requests** (utility routing + tool calls + final answer), so the daily cap translates to roughly **200–300 `/ask` calls/day** before you start getting `429`s. The 429 will name the model that ran out — usually Pro first, then Preview.

To upgrade to paid quotas, configure the CLI with a Vertex AI / GCP billing project or a Gemini API key from AI Studio.

---

## Project layout

```
app/
├── gemini.py     # async subprocess wrapper around `gemini -p ... -o json`
├── main.py       # FastAPI app, POST /ask, auth dependency
└── schemas.py    # Pydantic request/response models

tests/
├── conftest.py            # TestClient fixtures (auth-on / auth-off)
├── test_gemini_unit.py    # subprocess wrapper unit tests (mocked)
├── test_api_unit.py       # HTTP layer unit tests (mocked wrapper)
└── test_integration.py    # real CLI integration test (opt-in)
```

---

## License

MIT.
