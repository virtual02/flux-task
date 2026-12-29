"""反证脚本：证明并发领取测试有区分力。

用「先 SELECT 再 UPDATE」的旧实现替换掉原子实现，在同样的并发压力下跑，
观察是否出现同一条任务被两个 Worker 领走。如果旧实现出现重复、新实现不出
现，说明 `tests/test_concurrent_claim.py` 确实能抓住这个竞态。

注意用多进程而不是多线程：CPython 的 GIL 切换间隔（默认 5ms）远大于一次
本地 SQL 往返，线程版跑不出真正的并发；真实部署里 Worker 也是独立进程。

用法：
    uv run python scripts/verify_claim_race.py
    $env:FLUX_TARGET_URL = (Get-Content .pguri); uv run python scripts/verify_claim_race.py
"""
import os
import pathlib
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

os.environ.setdefault(
    "FLUX_DATABASE_URL",
    os.environ.get(
        "FLUX_TARGET_URL",
        f"sqlite:///{pathlib.Path(tempfile.mkdtemp(prefix='flux-race-')) / 'race.db'}",
    ),
)

from sqlalchemy import or_, select  # noqa: E402

from app.common.timeutil import utc_now  # noqa: E402
from app.db import Base, build_engine, init_db, make_session_factory  # noqa: E402
from app.models.task import (  # noqa: E402
    CLAIMABLE_STATUSES,
    STATUS_RUNNING,
    TaskExecution,
)
from app.repository.task_repo import claim_task  # noqa: E402

TOTAL_TASKS = 40
WORKERS = 8
ROUNDS = int(os.getenv("RACE_ROUNDS", "5"))


def naive_claim(db, worker_id: str, lease_seconds: int):
    """改造前的实现：先在事务里查一行，再改这一行。"""
    now = utc_now()
    task = db.execute(
        select(TaskExecution)
        .where(
            TaskExecution.status.in_(CLAIMABLE_STATUSES),
            or_(TaskExecution.leased_until.is_(None), TaskExecution.leased_until < now),
        )
        .order_by(TaskExecution.created_at)
        .limit(1)
    ).scalar_one_or_none()
    if task is None:
        return None

    task.status = STATUS_RUNNING
    task.worker_id = worker_id
    task.leased_until = now + timedelta(seconds=lease_seconds)
    db.commit()
    db.refresh(task)
    return task


def _drain(worker_id: str, mode: str, start_at: float) -> list[str]:
    """子进程：独立 engine，等到统一时刻再开抢，一直领取到队列为空。"""
    sys.path.insert(0, ROOT)
    from app.config import Settings

    engine = build_engine(Settings().database_url)
    session_factory = make_session_factory(engine)
    claim = naive_claim if mode == "naive" else claim_task
    claimed = []
    # Windows 上 8 个进程启动有几秒先后差，不对齐的话第一个进程会把队列抢空
    while time.time() < start_at:
        time.sleep(0.005)
    try:
        while True:
            db = session_factory()
            try:
                task = claim(db, worker_id, 30)
                if task is None:
                    break
                claimed.append(task.id)
            finally:
                db.close()
    finally:
        engine.dispose()
    return claimed


def seed(engine, session_factory) -> None:
    Base.metadata.drop_all(engine)
    init_db(engine)
    db = session_factory()
    try:
        for i in range(TOTAL_TASKS):
            db.add(TaskExecution(job_type="echo", payload={"i": i}, idempotency_key=f"k-{i}"))
        db.commit()
    finally:
        db.close()


def run_round(engine, session_factory, mode: str) -> tuple[int, int]:
    seed(engine, session_factory)
    start_at = time.time() + 6
    ids = [f"w-{i}" for i in range(WORKERS)]
    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        chunks = list(pool.map(_drain, ids, [mode] * WORKERS, [start_at] * WORKERS))
    claimed = [task_id for chunk in chunks for task_id in chunk]
    return len(claimed), len(set(claimed))


def main() -> None:
    from app.config import Settings

    engine = build_engine(Settings().database_url)
    session_factory = make_session_factory(engine)
    print(
        f"dialect={engine.dialect.name} tasks={TOTAL_TASKS} "
        f"processes={WORKERS} rounds={ROUNDS}"
    )

    for mode, label in (("atomic", "新实现(原子领取)"), ("naive", "旧实现(先查后改)")):
        broken = 0
        for index in range(ROUNDS):
            total, unique = run_round(engine, session_factory, mode)
            duplicated = total - unique
            print(f"  {label} 第 {index + 1} 轮：领走 {total} 次，覆盖 {unique} 条，重复 {duplicated} 次")
            if duplicated > 0 or unique != TOTAL_TASKS:
                broken += 1
        print(f"{label}: {ROUNDS} 轮中 {broken} 轮出现重复分配")


if __name__ == "__main__":
    main()
