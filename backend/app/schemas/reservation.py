from pydantic import BaseModel, ConfigDict, Field

from app.common.enums import Purpose


class ReservationItemCreateRequest(BaseModel):
    equipment_id: int
    quantity: int = Field(ge=1)


class ReservationCreateRequest(BaseModel):
    lab_id: int
    date: str
    start_time: str
    end_time: str
    purpose: Purpose
    people_count: int = Field(ge=1)
    course: str | None = None
    remark: str | None = None
    items: list[ReservationItemCreateRequest] = []


class ReservationResponse(BaseModel):
    id: int
    user_id: int
    user_name: str | None = None
    lab_id: int
    lab_name: str | None = None
    equipment_id: int | None = None
    equipment_name: str | None = None
    type: str | None = None
    date: str
    start_time: str
    end_time: str
    remark: str | None = None
    status: int

    model_config = ConfigDict(from_attributes=True)


class AuditReservationRequest(BaseModel):
    status: int  #  1 | 2
