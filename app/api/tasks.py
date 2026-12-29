from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.repository import task_repo
from app.schemas.task import (
    CompleteRequest,
    CreateTaskRequest,
    FailRequest,
    ReclaimResponse,
    TaskResponse,
)

router = APIRouter()


def get_session(request: Request) -> Session:
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
def create_task(request: CreateTaskRequest, db: Session = Depends(get_session)):
    try:
        task, _ = task_repo.create_task(db, request)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return TaskResponse.model_validate(task)


@router.get("/tasks", response_model=list[TaskResponse])
def list_tasks(db: Session = Depends(get_session)):
    return [TaskResponse.model_validate(task) for task in task_repo.list_tasks(db)]


@router.get("/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, db: Session = Depends(get_session)):
    task = task_repo.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="task not found")
    return TaskResponse.model_validate(task)


@router.post("/executions/{task_id}/complete", response_model=TaskResponse)
def complete_task(task_id: str, request: CompleteRequest, db: Session = Depends(get_session)):
    try:
        task = task_repo.complete_task(db, task_id, request.result, request.worker_id)
    except task_repo.LeaseConflictError as exc:
        # 租约已被回收并转交给别的 Worker，当前 Worker 的结果必须丢弃
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return TaskResponse.model_validate(task)


@router.post("/executions/{task_id}/fail", response_model=TaskResponse)
def fail_task(task_id: str, request: FailRequest, db: Session = Depends(get_session)):
    try:
        task = task_repo.fail_task(db, task_id, request.error, request.worker_id)
    except task_repo.LeaseConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return TaskResponse.model_validate(task)


@router.post("/admin/reap", response_model=ReclaimResponse)
def reap_expired_leases(db: Session = Depends(get_session)):
    """手动触发一次租约回收，便于演示和集成测试。"""
    tasks = task_repo.reclaim_expired_leases(db)
    return ReclaimResponse(reclaimed=len(tasks), task_ids=[task.id for task in tasks])
