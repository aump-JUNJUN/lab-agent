from datetime import datetime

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


class ReservationItemResponse(BaseModel):
    equipment_id: int
    equipment_name: str | None = None
    quantity: int

    model_config = ConfigDict(from_attributes=True)


class ReservationResponse(BaseModel):
    id: int
    user_id: int
    user_name: str | None = None
    lab_id: int
    lab_name: str | None = None
    date: str
    start_time: str
    end_time: str
    purpose: str
    people_count: int
    course: str | None = None
    remark: str | None = None
    reason: str | None = None
    cancel_source: str | None = None
    status: int
    check_in_time: datetime | None = None
    check_out_time: datetime | None = None
    usage_note: str | None = None
    auto_closed: int = 0
    no_show_voided: int = 0
    void_reason: str | None = None
    voided_by: int | None = None
    voided_by_name: str | None = None
    voided_at: datetime | None = None
    items: list[ReservationItemResponse] = []
    remaining_seats: int | None = None

    model_config = ConfigDict(from_attributes=True)


class CheckOutReservationRequest(BaseModel):
    usage_note: str | None = None


class VoidNoShowRequest(BaseModel):
    reason: str


class AuditReservationRequest(BaseModel):
    status: int  # 1 通过 | 2 拒绝
    reason: str | None = None
