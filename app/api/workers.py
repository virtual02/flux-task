from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.repository import task_repo, worker_repo
from app.schemas.task import (
    ClaimRequest,
    HeartbeatRequest,
    TaskResponse,
    WorkerResponse,
)

router = APIRouter()


def get_session(request: Request) -> Session:
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


@router.post("/workers/heartbeat", response_model=WorkerResponse)
def worker_heartbeat(request: HeartbeatRequest, db: Session = Depends(get_session)):
    """Worker 定期上报心跳；服务端据此判断 Worker 是否还活着。"""
    record = worker_repo.heartbeat(db, request.worker_id, request.status)
    return WorkerResponse.from_record(record, alive=True)


@router.get("/workers", response_model=list[WorkerResponse])
def list_workers(alive_seconds: int = 60, db: Session = Depends(get_session)):
    records = worker_repo.list_workers(db, alive_seconds)
    return [WorkerResponse.from_record(record, alive) for record, alive in records]


@router.post("/workers/claim", response_model=TaskResponse)
def claim_task(request: ClaimRequest, db: Session = Depends(get_session)):
    """领取一个任务并占用租约；没有可领取任务时返回 204。"""
    task = task_repo.claim_task(db, request.worker_id, request.lease_seconds)
    if task is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return TaskResponse.model_validate(task)
