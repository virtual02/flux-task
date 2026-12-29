import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models.task import TaskExecution
from app.repository.task_repo import (
    LeaseConflictError,
    claim_task,
    complete_task,
    fail_task,
)
from app.repository.worker_repo import heartbeat
from app.service.job_service import execute_job

logger = logging.getLogger(__name__)


class Worker:
    """单个 Worker 的执行单元：领任务 → 执行 → 上报结果。

    每次领取任务前会先上报一次心跳，让服务端能判断 Worker 是否还活着。
    """

    def __init__(self, db: Session, worker_id: str, lease_seconds: int = 30):
        self.db = db
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds

    def run_once(self) -> Optional[TaskExecution]:
        heartbeat(self.db, self.worker_id, status="ACTIVE")

        task = claim_task(self.db, self.worker_id, self.lease_seconds)
        if task is None:
            return None

        logger.info("worker=%s claimed task=%s type=%s", self.worker_id, task.id, task.job_type)

        try:
            result = execute_job(task.job_type, task.payload)
        except Exception as exc:  # 任务执行异常按失败上报，不让 Worker 进程退出
            logger.warning("worker=%s task=%s failed: %s", self.worker_id, task.id, exc)
            return self._report(fail_task, task.id, str(exc))

        logger.info("worker=%s task=%s success", self.worker_id, task.id)
        return self._report(complete_task, task.id, result)

    def _report(self, report, task_id: str, value) -> Optional[TaskExecution]:
        """上报结果。租约已被回收转交时丢弃本次结果，不影响进程继续干下一单。"""
        try:
            return report(self.db, task_id, value, self.worker_id)
        except LeaseConflictError as exc:
            logger.warning(
                "worker=%s task=%s 上报被拒（租约已转交）: %s", self.worker_id, task_id, exc
            )
            self.db.rollback()
            return None
