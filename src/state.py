from __future__ import annotations

from typing import Literal, Optional, TypedDict

from pydantic import BaseModel, Field

CallerType = Literal["human", "llm"]


class IntentInterpretation(BaseModel):
    confidence: float = Field(..., ge=0.0, le=1.0)
    needs_confirmation: bool
    paraphrased_spec: str
    assumptions_made: list[str] = Field(default_factory=list)
    clarifying_choices: Optional[list[str]] = None
    resolved_query: str


class ClarificationRequired(BaseModel):
    status: Literal["clarification_required"] = "clarification_required"
    question: str
    paraphrased_spec: str
    reasons: list[str]
    choices: list[str]
    assumptions: list[str]


class AgentState(TypedDict, total=False):
    question: str
    caller_type: CallerType
    resolved_query: str
    interpretation: dict | None
    gate_reasons: list[str]
    gate_source: str | None       # "rule", "llm", "rule+llm"
    sql: str | None
    error: str | None
    repairable: bool
    retries: int
    attempts: list[dict]
    status: str                   # ok | failed | clarification_required | cancelled
    columns: list[str]
    rows: list[list]
    truncated: bool
    warnings: list[str]
    explanation: str
    clarification: dict | None
    llm_calls: int
    prompt_tokens: int
    completion_tokens: int
    llm_latency_s: float
