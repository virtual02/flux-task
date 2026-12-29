from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.timeutil import as_utc, utc_now
from app.models.worker import WorkerHeartbeat


def heartbeat(db: Session, worker_id: str, status: str = "ACTIVE") -> WorkerHeartbeat:
    """上报心跳：不存在则注册，存在则更新时间与状态。"""
    now = utc_now()
    record = db.get(WorkerHeartbeat, worker_id)
    if record is None:
        record = WorkerHeartbeat(
            worker_id=worker_id,
            status=status,
            last_heartbeat_at=now,
            started_at=now,
        )
        db.add(record)
    else:
        record.status = status
        record.last_heartbeat_at = now
    db.commit()
    db.refresh(record)
    return record


def list_workers(db: Session, alive_seconds: int = 60) -> list[tuple[WorkerHeartbeat, bool]]:
    """列出 Worker 并标记是否存活：超过 alive_seconds 没心跳即视为离线。"""
    now = utc_now()
    records = db.execute(
        select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_heartbeat_at.desc())
    ).scalars().all()

    result: list[tuple[WorkerHeartbeat, bool]] = []
    for record in records:
        last = as_utc(record.last_heartbeat_at)
        alive = last is not None and (now - last).total_seconds() <= alive_seconds
        result.append((record, alive))
    return result


def get_worker(db: Session, worker_id: str) -> Optional[WorkerHeartbeat]:
    return db.get(WorkerHeartbeat, worker_id)
