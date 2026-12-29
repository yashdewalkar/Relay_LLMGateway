from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator

class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=16000)

class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(default="general", max_length=64)
    messages: list[Message] = Field(min_length=1, max_length=32)
    max_tokens: int = Field(default=128, ge=1, le=2048)
    stream: Literal[False] = False

    @model_validator(mode="after")
    def validate_messages(self):
        if not any(m.role == "user" for m in self.messages):
            raise ValueError("At least one user message is required")
        if sum(len(m.content.encode("utf-8")) for m in self.messages) > 48000:
            raise ValueError("Conversation exceeds 48 KB")
        if any(m.role == "system" for m in self.messages[1:]):
            raise ValueError("Only one initial system message is supported")
        return self
