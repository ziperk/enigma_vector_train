"""Схемы входящих запросов чата."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..dialogue.state import DialogueState


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=8000)


class UserTurn(Turn):
    role: Literal["user"]


class AssistantTurn(Turn):
    role: Literal["assistant"]
    dialogue_state: DialogueState | None = None
    diagnosis_ref: str | None = Field(default=None, max_length=14000, pattern=r"^[A-Za-z0-9_=-]+\.[0-9a-f]{64}$")


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=4000)
    history: list[UserTurn | AssistantTurn] = Field(default_factory=list, max_length=200)


class HandoffIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    question: str | None = Field(default=None, max_length=2000)
    checked: list[str] | None = None
    intent: str | None = None
