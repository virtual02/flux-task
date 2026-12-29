"""并发领取的正确性证明：同一条任务不能被两个 Worker 同时拿走。

为什么用多进程而不是多线程：CPython 的 GIL 切换间隔（默认 5ms）远大于一次
本地 SQL 往返，线程版跑不出真正的并发，旧实现（先查后改）也能"碰巧通过"。
真实部署里 Worker 本来就是独立进程，所以这里用进程池。

区分力已由 `scripts/verify_claim_race.py` 验证：用旧实现重跑同样的并发压力，
两个数据库上每轮都出现数十次重复分配；换成当前实现后为 0。
"""
from concurrent.futures import ProcessPoolExecutor

from sqlalchemy import select

from app.db import build_engine, make_session_factory
from app.models.task import TaskExecution
from app.repository.task_repo import claim_task

TOTAL_TASKS = 200
WORKERS = 6


def _claim_all(worker_id: str, database_url: str) -> list[str]:
    """子进程入口：独立 engine，一直领取到队列为空。"""
    engine = build_engine(database_url)
    session_factory = make_session_factory(engine)
    claimed: list[str] = []
    try:
        while True:
            db = session_factory()
            try:
                task = claim_task(db, worker_id, lease_seconds=30)
                if task is None:
                    break
                claimed.append(task.id)
            finally:
                db.close()
    finally:
        engine.dispose()
    return claimed


def seed_tasks(session_factory, count: int) -> list[str]:
    db = session_factory()
    try:
        tasks = [
            TaskExecution(job_type="echo", payload={"i": i}, idempotency_key=f"concurrent-{i}")
            for i in range(count)
        ]
        db.add_all(tasks)
        db.commit()
        return [task.id for task in tasks]
    finally:
        db.close()


def test_concurrent_claim_never_double_assigns(client, db_dialect):
    engine = client.app.state.engine
    session_factory = client.app.state.session_factory
    task_ids = seed_tasks(session_factory, TOTAL_TASKS)
    database_url = engine.url.render_as_string(hide_password=False)

    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        chunks = list(
            pool.map(
                _claim_all,
                [f"worker-{i}" for i in range(WORKERS)],
                [database_url] * WORKERS,
            )
        )

    claimed = [task_id for chunk in chunks for task_id in chunk]

    # 不变量 1：没有一条任务被两个 Worker 领走
    assert len(claimed) == len(set(claimed)), (
        f"{db_dialect} 出现重复领取: {len(claimed)} 次领取只对应 {len(set(claimed))} 条任务"
    )
    # 不变量 2：所有任务都被领走，没有漏
    assert set(claimed) == set(task_ids)

    # 不变量 3：数据库里每条任务都是 RUNNING，且各自挂着一个 worker_id
    db = session_factory()
    try:
        rows = db.execute(
            select(TaskExecution.status, TaskExecution.worker_id).distinct()
        ).all()
        assert {status for status, _ in rows} == {"RUNNING"}
        assert all(worker_id is not None for _, worker_id in rows)
        assert db.execute(select(TaskExecution)).scalars().all().__len__() == TOTAL_TASKS
    finally:
        db.close()


def test_claim_returns_none_when_queue_is_empty(client):
    session_factory = client.app.state.session_factory
    db = session_factory()
    try:
        assert claim_task(db, "worker-idle", lease_seconds=30) is None
    finally:
        db.close()
