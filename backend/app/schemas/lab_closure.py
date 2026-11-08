from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LabClosureCreateRequest(BaseModel):
    lab_id: int
    date: str
    reason: str = Field(min_length=1, max_length=255)


class LabClosureResponse(BaseModel):
    id: int
    lab_id: int
    lab_name: str | None = None
    date: str
    reason: str
    created_by: int
    creator_name: str | None = None
    create_time: datetime

    model_config = ConfigDict(from_attributes=True)
