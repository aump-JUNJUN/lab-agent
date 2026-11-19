from pydantic import BaseModel, ConfigDict, Field, field_validator


class LabScheduleItem(BaseModel):
    weekday: int = Field(ge=1, le=7)
    is_open: int = Field(ge=0, le=1)
    open_time: str | None = None
    close_time: str | None = None

    model_config = ConfigDict(from_attributes=True)


class LabScheduleSaveRequest(BaseModel):
    schedules: list[LabScheduleItem]

    @field_validator("schedules")
    @classmethod
    def validate_weekdays(cls, value: list[LabScheduleItem]):
        weekdays = sorted(item.weekday for item in value)
        if weekdays != list(range(1, 8)):
            raise ValueError("必须提交周一至周日 7 天作息")
        return value


class LabOpenStatusResponse(BaseModel):
    lab_id: int
    lab_name: str | None = None
    date: str
    is_open: bool
    open_time: str | None = None
    close_time: str | None = None
    reason_code: str | None = None  # LAB_CLOSED / LAB_CLOSED_TEMP / LAB_NOT_OPEN_TODAY
    message: str | None = None
    closure_reason: str | None = None
