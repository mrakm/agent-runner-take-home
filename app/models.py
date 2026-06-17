from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

AutonomyLevel = Literal["shadow", "supervised", "autonomous"]
ToolKind = Literal["read", "write"]
IntentType = Literal["tool_use", "final"]
RunStatus = Literal[
    "pending",
    "running",
    "awaiting_approval",
    "completed",
    "failed",
    "rejected",
]
StepType = Literal["thought", "tool_call", "tool_result", "gate", "final", "error"]


class AgentIntent(BaseModel):
    """The structured decision the model must produce on each turn.

    The model returns JSON text; the agent parses + validates it into this shape (with a
    parse-retry on malformed output). Invalid combinations are rejected here so a bad turn
    fails fast instead of corrupting the loop.
    """

    intent: IntentType
    thought: str = ""
    tool: Optional[str] = None
    args: dict[str, Any] = Field(default_factory=dict)
    answer: Optional[str] = None

    @model_validator(mode="after")
    def _check_shape(self) -> "AgentIntent":
        if self.intent == "tool_use" and not self.tool:
            raise ValueError("tool_use intent requires a 'tool'")
        if self.intent == "final" and self.answer is None:
            raise ValueError("final intent requires an 'answer'")
        return self


class ExpectedEffect(BaseModel):
    """A side effect the task is expected to produce. Used by the verifier to diff against
    what actually happened (a behaviour-equivalence check)."""

    tool: str
    # Subset of args that must match on an actual effect for it to count (exact match on these keys).
    match: dict[str, Any] = Field(default_factory=dict)


class Effect(BaseModel):
    """A side effect that actually occurred during a run (or was simulated, in shadow mode)."""

    tool: str
    args: dict[str, Any]
    simulated: bool = False


class TaskSpec(BaseModel):
    goal: str
    # Selects a deterministic model script (see app/seed.py). Real deployments wouldn't need this.
    scenario: str = "default"
    autonomy: AutonomyLevel = "autonomous"
    expected_effects: list[ExpectedEffect] = Field(default_factory=list)


class Task(TaskSpec):
    id: str


class Step(BaseModel):
    index: int
    type: StepType
    message: str = ""
    tool: Optional[str] = None
    args: dict[str, Any] = Field(default_factory=dict)
    result: Optional[Any] = None
    ok: bool = True
    # gate-specific
    gate_id: Optional[str] = None


class Verdict(BaseModel):
    passed: bool
    matched: list[ExpectedEffect] = Field(default_factory=list)
    missing: list[ExpectedEffect] = Field(default_factory=list)
    unexpected: list[Effect] = Field(default_factory=list)
    mode: AutonomyLevel = "autonomous"
    detail: str = ""


class Run(BaseModel):
    id: str
    task_id: str
    autonomy: AutonomyLevel
    status: RunStatus = "pending"
    steps: list[Step] = Field(default_factory=list)
    effects: list[Effect] = Field(default_factory=list)
    verdict: Optional[Verdict] = None
    error: Optional[str] = None


class GateDecision(BaseModel):
    """Policy output for a single tool call under a given autonomy level."""

    allow: bool  # may the tool proceed at all (vs. requires human input first)
    dry_run: bool = False  # execute as a simulation only (shadow mode)
    requires_input: bool = False  # pause and wait for a human approve/reject
    reason: str = ""
