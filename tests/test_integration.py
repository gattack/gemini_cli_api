import os
import shutil

import pytest

from app.gemini import run_gemini

pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    os.environ.get("RUN_INTEGRATION") != "1",
    reason="set RUN_INTEGRATION=1 to run real gemini CLI calls",
)
@pytest.mark.skipif(shutil.which("gemini") is None, reason="gemini CLI not installed")
async def test_real_gemini_responds():
    result = await run_gemini(
        "Reply with exactly the single word: pong. No punctuation.",
        timeout=180.0,
    )
    assert isinstance(result.get("response"), str)
    assert "pong" in result["response"].lower()
    assert result.get("session_id")
