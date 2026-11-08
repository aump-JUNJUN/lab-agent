from pydantic import BaseModel, ConfigDict


class TrainingCreateRequest(BaseModel):
    user_id: int
    equipment_id: int
    passed_at: str
    expires_at: str
    remark: str | None = None


class TrainingUpdateRequest(BaseModel):
    passed_at: str | None = None
    expires_at: str | None = None
    remark: str | None = None


class TrainingResponse(BaseModel):
    id: int
    user_id: int
    user_name: str | None = None
    equipment_id: int
    equipment_name: str | None = None
    lab_id: int | None = None
    lab_name: str | None = None
    require_training: bool = False
    passed_at: str
    expires_at: str
    status: str = ""
    remark: str | None = None
    created_by: int
    creator_name: str | None = None

    model_config = ConfigDict(from_attributes=True)
