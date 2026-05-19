from typing import Any, Literal

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    model: str | None = None
    response_format: Literal["text", "json"] = "text"


class AskResponse(BaseModel):
    response: str
    data: Any | None = None  # populated when response_format="json" and parsing succeeds
    session_id: str | None = None
    model: str | None = None
    exec_time: float | None = None  # seconds spent in the gemini subprocess
