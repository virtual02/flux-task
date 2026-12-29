from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.common.timeutil import utc_now
from app.models.task import (
    CLAIMABLE_STATUSES,
    STATUS_DEAD_LETTER,
    STATUS_RETRYING,
    STATUS_RUNNING,
    STATUS_SUCCESS,
    TaskExecution,
)
from app.schemas.task import CreateTaskRequest

SUPPORTED_JOB_TYPES = {"echo", "add_numbers"}
LEASE_EXPIRED_ERROR = "lease expired: worker did not report result in time"


class LeaseConflictError(RuntimeError):
    """任务不再由当前 Worker 持有，无权上报结果。

    典型场景：Worker 执行超时、任务被租约回收后交给了另一个 Worker，
    原 Worker 又慢半拍回来上报。此时必须拒绝，否则会覆盖新 Worker 的结果。
    """


def create_task(db: Session, request: CreateTaskRequest) -> tuple[TaskExecution, bool]:
    existing = db.execute(
        select(TaskExecution).where(TaskExecution.idempotency_key == request.idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, True

    if request.job_type not in SUPPORTED_JOB_TYPES:
        raise ValueError(f"unsupported job type: {request.job_type}")

    task = TaskExecution(
        job_type=request.job_type,
        payload=request.payload,
        idempotency_key=request.idempotency_key,
        max_retries=request.max_retries,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task, False


def list_tasks(db: Session) -> list[TaskExecution]:
    return list(db.execute(select(TaskExecution).order_by(TaskExecution.created_at)).scalars().all())


def get_task(db: Session, task_id: str) -> Optional[TaskExecution]:
    return db.get(TaskExecution, task_id)


def claim_task(db: Session, worker_id: str, lease_seconds: int) -> Optional[TaskExecution]:
    """原子地领取一个可执行任务并占用租约。

    多 Worker 并发领取时必须保证"一条任务只被一个人拿走"，因此不能写成
    "先 SELECT 再 UPDATE"。这里按方言分两条路：

    - PostgreSQL：`SELECT ... FOR UPDATE SKIP LOCKED`，被别的事务锁住的行
      直接跳过，各 Worker 拿到不同的行；
    - SQLite：没有 FOR UPDATE，改用单条 `UPDATE ... WHERE id = (<子查询>)`
      加 `RETURNING`，整条语句在写锁内求值，不会出现中间空档。
    """
    now = utc_now()
    deadline = now + timedelta(seconds=lease_seconds)
    if db.get_bind().dialect.name == "postgresql":
        return _claim_postgres(db, worker_id, now, deadline)
    return _claim_single_statement(db, worker_id, now, deadline)


def _claim_conditions(now: datetime) -> tuple:
    return (
        TaskExecution.status.in_(CLAIMABLE_STATUSES),
        or_(TaskExecution.leased_until.is_(None), TaskExecution.leased_until < now),
    )


def _claim_postgres(db: Session, worker_id: str, now: datetime, deadline: datetime):
    task = db.execute(
        select(TaskExecution)
        .where(*_claim_conditions(now))
        .order_by(TaskExecution.created_at, TaskExecution.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if task is None:
        db.rollback()
        return None

    task.status = STATUS_RUNNING
    task.worker_id = worker_id
    task.leased_until = deadline
    task.last_error = None
    db.commit()
    db.refresh(task)
    return task


def _claim_single_statement(db: Session, worker_id: str, now: datetime, deadline: datetime):
    table = TaskExecution.__table__
    next_id = (
        select(table.c.id)
        .where(table.c.status.in_(CLAIMABLE_STATUSES))
        .where(or_(table.c.leased_until.is_(None), table.c.leased_until < now))
        .order_by(table.c.created_at, table.c.id)
        .limit(1)
        .scalar_subquery()
    )
    statement = (
        update(table)
        .where(table.c.id == next_id)
        .values(
            status=STATUS_RUNNING,
            worker_id=worker_id,
            leased_until=deadline,
            last_error=None,
        )
        .returning(table.c.id)
        .execution_options(synchronize_session=False)
    )
    claimed_id = db.execute(statement).scalar_one_or_none()
    db.commit()
    if claimed_id is None:
        return None
    return db.get(TaskExecution, claimed_id)


def complete_task(db: Session, task_id: str, result: dict, worker_id: str) -> TaskExecution:
    task = require_lease_owner(db, task_id, worker_id)
    task.status = STATUS_SUCCESS
    task.result = result
    task.worker_id = None
    task.leased_until = None
    task.last_error = None
    db.commit()
    db.refresh(task)
    return task


def fail_task(db: Session, task_id: str, error: str, worker_id: str) -> TaskExecution:
    task = require_lease_owner(db, task_id, worker_id)
    task.last_error = error

    if task.retry_count < task.max_retries:
        task.retry_count += 1
        task.status = STATUS_RETRYING
        task.worker_id = None
        task.leased_until = None
    else:
        task.status = STATUS_DEAD_LETTER
        task.worker_id = None
        task.leased_until = None

    db.commit()
    db.refresh(task)
    return task


def reclaim_expired_leases(db: Session, limit: int = 100) -> list[TaskExecution]:
    """回收租约已过期但没上报结果的任务。

    典型场景：Worker 领取任务后崩溃、被杀死或网络中断。
    回收策略把超时视为一次失败，占用一次重试额度；
    重试额度用尽时进入死信队列，避免任务被无限重派。
    """
    now = utc_now()
    statement = (
        select(TaskExecution)
        .where(
            TaskExecution.status == STATUS_RUNNING,
            TaskExecution.leased_until.is_not(None),
            TaskExecution.leased_until < now,
        )
        .order_by(TaskExecution.created_at)
        .limit(limit)
    )
    tasks = list(db.execute(statement).scalars().all())
    if not tasks:
        return []

    for task in tasks:
        task.worker_id = None
        task.leased_until = None
        task.last_error = LEASE_EXPIRED_ERROR
        if task.retry_count < task.max_retries:
            task.retry_count += 1
            task.status = STATUS_RETRYING
        else:
            task.status = STATUS_DEAD_LETTER

    db.commit()
    for task in tasks:
        db.refresh(task)
    return tasks


def require_lease_owner(db: Session, task_id: str, worker_id: str) -> TaskExecution:
    """校验上报方的租约所有权。

    只校验状态与持有者，不校验 `leased_until` 是否已经过期：任务可能确实
    执行完了但耗时超过租约，此时回收者还没扫到，让它上报成功是合理的。
    一旦任务被回收并转交给别的 Worker，`worker_id` 就会变，这里会拦下来。
    """
    task = get_task(db, task_id)
    if task is None:
        raise ValueError("task not found")
    if task.status != STATUS_RUNNING:
        raise ValueError(f"task status is {task.status}, expected RUNNING")
    if task.worker_id != worker_id:
        raise LeaseConflictError(
            f"task lease is held by {task.worker_id!r}, not {worker_id!r}"
        )
    return task
