"""租约回收进程入口。

用法：
    uv run python -m app.worker.reaper

作用：定期扫描租约过期但状态仍是 RUNNING 的任务，
把这些任务退回 RETRYING（占用一次重试额度）或 DEAD_LETTER。
这样 Worker 崩溃、被 kill 或网络中断时，任务不会永久卡住。
"""
import logging
import os
import signal
import threading

from app.config import Settings
from app.db import build_engine, init_db, make_session_factory
from app.repository.task_repo import reclaim_expired_leases

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s %(message)s",
)

logger = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    engine = build_engine(settings.database_url)
    init_db(engine)
    session_factory = make_session_factory(engine)

    interval = float(os.getenv("FLUX_REAPER_INTERVAL_SECONDS", "5"))
    stop = threading.Event()

    def handle_signal(signum, frame):  # noqa: ARG001
        logger.info("收到信号 %s，准备退出", signum)
        stop.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    logger.info("reaper 启动 interval=%ss db=%s", interval, settings.database_url)

    try:
        while not stop.is_set():
            with session_factory() as db:
                tasks = reclaim_expired_leases(db)
            if tasks:
                logger.warning(
                    "回收 %s 个过期租约任务: %s",
                    len(tasks),
                    ", ".join(f"{t.id}({t.status})" for t in tasks),
                )
            stop.wait(interval)
    finally:
        engine.dispose()
        logger.info("reaper 退出")


if __name__ == "__main__":
    main()
