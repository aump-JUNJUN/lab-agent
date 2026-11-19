from pydantic import BaseModel, ConfigDict, Field, field_validator


class KbSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)

    @field_validator("query")
    @classmethod
    def _strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query 不能为空")
        return value


class KbHit(BaseModel):
    source: str
    score: float
    content: str


class KbSearchResponse(BaseModel):
    query: str
    has_candidates: bool
    hits: list[KbHit]
