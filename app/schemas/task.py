from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.common.timeutil import as_utc


class CreateTaskRequest(BaseModel):
    job_type: str = Field(min_length=1, max_length=64)
    payload: dict = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=128)
    max_retries: int = Field(default=1, ge=0, le=10)


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    job_type: str
    payload: dict
    status: str
    idempotency_key: str
    max_retries: int
    retry_count: int
    worker_id: Optional[str]
    result: Optional[dict]
    last_error: Optional[str]
    leased_until: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class ClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    lease_seconds: int = Field(default=30, ge=1, le=600)


class CompleteRequest(BaseModel):
    # 上报方必须声明自己就是当前租约持有者，服务端据此拒绝过期 Worker 的结果
    worker_id: str = Field(min_length=1, max_length=128)
    result: dict = Field(default_factory=dict)


class FailRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    error: str = Field(min_length=1, max_length=1000)


class HeartbeatRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=128)
    status: str = Field(default="ACTIVE", max_length=16)


class WorkerResponse(BaseModel):
    worker_id: str
    status: str
    last_heartbeat_at: datetime
    started_at: datetime
    alive: bool

    @classmethod
    def from_record(cls, record, alive: bool) -> "WorkerResponse":
        return cls(
            worker_id=record.worker_id,
            status=record.status,
            last_heartbeat_at=as_utc(record.last_heartbeat_at),
            started_at=as_utc(record.started_at),
            alive=alive,
        )


class ReclaimResponse(BaseModel):
    reclaimed: int
    task_ids: list[str]
