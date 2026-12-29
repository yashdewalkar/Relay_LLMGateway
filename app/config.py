from __future__ import annotations
import os
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator

class Team(BaseModel):
    key_env: str
    demo_key: str | None = None
    rpm: int = Field(gt=0)
    burst: int = Field(gt=0)
    monthly_budget_microusd: int = Field(ge=0, le=10**12)
    allowed_routes: list[str]

class Target(BaseModel):
    kind: Literal["mock", "openai", "anthropic", "ollama", "groq"]
    model: str
    model_env: str | None = None
    url: str | None = None
    key_env: str | None = None
    input_microusd_per_token: float = Field(ge=0, le=100000)
    output_microusd_per_token: float = Field(ge=0, le=100000)
    mock_mode: Literal["ok", "unavailable", "rate_limit", "bad_request", "timeout"] = "ok"

    @model_validator(mode="after")
    def check(self):
        if self.kind in ("openai", "anthropic", "groq") and not self.key_env:
            raise ValueError("Cloud targets require key_env")
        return self

    def model_id(self) -> str:
        return os.getenv(self.model_env, self.model) if self.model_env else self.model

class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    demo: bool = False
    timeout_seconds: float = Field(default=5, gt=0, le=120)
    circuit_failures: int = Field(default=3, gt=0)
    circuit_cooldown_seconds: float = Field(default=30, gt=0)
    teams: dict[str, Team]
    targets: dict[str, Target]
    routes: dict[str, list[str]]

    @model_validator(mode="after")
    def validate_refs(self):
        import re
        for group in (self.teams, self.targets, self.routes):
            if any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) for name in group):
                raise ValueError("Configuration names must be simple identifiers")
        for route, names in self.routes.items():
            if not names or len(names) != len(set(names)) or any(n not in self.targets for n in names):
                raise ValueError(f"Invalid targets for {route}")
        for team in self.teams.values():
            if any(r not in self.routes for r in team.allowed_routes):
                raise ValueError("Unknown allowed route")
        return self

def load_settings() -> Settings:
    default = Path(__file__).resolve().parent.parent / "config" / "demo.json"
    return Settings.model_validate(json.loads(Path(os.getenv("GATEWAY_CONFIG", str(default))).read_text()))
