"""Task API schemas."""

from datetime import datetime
from typing import Literal

from services.model_orchestration import SOURCE_PATTERN
from pydantic import ConfigDict, Field, field_validator, model_validator

from schemas.base import BaseSchema


class TaskCreationFields(BaseSchema):
    title: str = ""
    cwd: str | None = None
    description: str | None = None
    engine: str | None = None
    start_step_key: str | None = None
    auto_start: bool | None = None
    review_overrides: dict[str, object] | None = None
    workflow_id: str | None = None
    scheduled_start_at: datetime | None = None


class CreateTaskRequest(TaskCreationFields):
    execution_engine_override: str | None = None


class ScheduledTaskDraft(TaskCreationFields):
    """AI-generated creation parameters, validated before any task is persisted."""

    model_config = ConfigDict(extra="forbid")
    title: str
    description: str
    workflow_id: str

    @field_validator("title", "description", "workflow_id")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Scheduled task parameters cannot be blank")
        return value.strip()

    @model_validator(mode="after")
    def validate_start(self):
        if self.scheduled_start_at is not None:
            from models.fields import utc_now
            if self.scheduled_start_at.tzinfo is None:
                raise ValueError("scheduled_start_at must include a timezone")
            if self.scheduled_start_at <= utc_now():
                raise ValueError("scheduled_start_at must be in the future")
            if self.auto_start is True:
                raise ValueError("scheduled_start_at conflicts with auto_start")
        return self


class RunTaskRequest(BaseSchema):
    task_id: str
    prompt: str


class UpdateTaskRequest(BaseSchema):
    title: str | None = None
    description: str | None = None
    review_overrides: dict[str, object] | None = None

    @field_validator("title", mode="before")
    @classmethod
    def validate_title(cls, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Task title must not be empty")
        return value.strip()


class ScheduledStartRequest(BaseSchema):
    scheduled_start_at: datetime | None = None


class ReviewDecisionRequest(BaseSchema):
    review_run_id: str
    comment: str | None = None
    schedule_downstream: bool | None = None


class FailedStepCompletionRequest(BaseSchema):
    artifact_round: int = Field(ge=1)
    schedule_downstream: bool


class CoordinatorChatRequest(BaseSchema):
    content: str
    pending_insert_ids: list[str] = Field(default_factory=list)
    reset_session: bool = False


class StepMessageRequest(BaseSchema):
    content: str
    as_guidance: bool = False


class CoordinatorConfigRequest(BaseSchema):
    engine: str | None = None
    model: str | None = None
    fast_model: str | None = None
    vision_model: str | None = None
    thinking_effort: str | None = None
    provider_id: str | None = None
    model_source: str | None = Field(default=None, pattern=SOURCE_PATTERN)


class StepRetryRequest(BaseSchema):
    handoff: Literal["smart"] | None = None


class StepResumeRequest(BaseSchema):
    content: str
    handoff: Literal["smart"] | None = None
    request_id: str | None = Field(None, min_length=1, max_length=128)
    reset_step: bool = False
    allow_pending: bool = Field(False, description="Allow first execution of an existing pending step; does not bypass input rules")


class StepExecutionConfigRequest(BaseSchema):
    engine: str
    model: str | None = None
    config: dict[str, str] = Field(default_factory=dict)
    context_mode: Literal["smart", "full", "none"] | None = None
