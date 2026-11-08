from typing import Any

from pydantic import BaseModel, Field


class ReasonItem(BaseModel):
    reason_code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class EquipmentAvailability(BaseModel):
    equipment_id: int
    equipment_name: str
    require_training: bool
    maintenance: bool
    remaining_quantity: int
    available: bool
    training_status: str
    training_expires_at: str | None = None
    reasons: list[ReasonItem] = Field(default_factory=list)


class LabAvailability(BaseModel):
    lab_id: int
    lab_name: str
    lab_type: str
    capacity: int
    available: bool
    remaining_seats: int
    open_time: str | None = None
    close_time: str | None = None
    reasons: list[ReasonItem] = Field(default_factory=list)
    equipments: list[EquipmentAvailability] = Field(default_factory=list)
