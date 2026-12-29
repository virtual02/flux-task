"""Worker 进程入口。

用法：
    uv run python -m app.worker.main
    FLUX_WORKER_ID=worker-1 uv run python -m app.worker.main

循环逻辑：
    1. 上报心跳；
    2. 领取任务并执行；
    3. 没有任务时按 poll 间隔休眠；
    4. 收到 Ctrl+C / SIGTERM 后退出。
"""
import logging
import os
import signal
import socket
import threading

from app.config import Settings
from app.db import build_engine, init_db, make_session_factory
from app.worker.runner import Worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s %(message)s",
)

logger = logging.getLogger(__name__)


def default_worker_id() -> str:
    return f"worker-{socket.gethostname()}-{os.getpid()}"


def main() -> None:
    settings = Settings()
    engine = build_engine(settings.database_url)
    init_db(engine)
    session_factory = make_session_factory(engine)

    worker_id = os.getenv("FLUX_WORKER_ID") or default_worker_id()
    stop = threading.Event()

    def handle_signal(signum, frame):  # noqa: ARG001
        logger.info("收到信号 %s，准备退出", signum)
        stop.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    logger.info(
        "worker 启动 id=%s lease=%ss poll=%ss db=%s",
        worker_id,
        settings.claim_lease_seconds,
        settings.worker_poll_seconds,
        settings.database_url,
    )

    try:
        while not stop.is_set():
            with session_factory() as db:
                worker = Worker(db, worker_id, settings.claim_lease_seconds)
                task = worker.run_once()

            if stop.is_set():
                break
            gap = settings.worker_task_gap_seconds if task is not None else settings.worker_poll_seconds
            stop.wait(gap)
    finally:
        engine.dispose()
        logger.info("worker 退出 id=%s", worker_id)


if __name__ == "__main__":
    main()
