"""打印领取任务时生成的真实 SQL，用于确认锁语义落到了哪个方言上。

用法：
    uv run python scripts/show_claim_sql.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from sqlalchemy import select, update  # noqa: E402
from sqlalchemy.dialects import postgresql, sqlite  # noqa: E402

from app.models.task import TaskExecution  # noqa: E402


def main() -> None:
    locked = (
        select(TaskExecution)
        .order_by(TaskExecution.created_at, TaskExecution.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    print("=== PostgreSQL 领取语句 ===")
    print(locked.compile(dialect=postgresql.dialect()))

    table = TaskExecution.__table__
    next_id = (
        select(table.c.id)
        .order_by(table.c.created_at, table.c.id)
        .limit(1)
        .scalar_subquery()
    )
    statement = (
        update(table)
        .where(table.c.id == next_id)
        .values(status="RUNNING", worker_id="w", leased_until="now()")
        .returning(table.c.id)
    )
    print("\n=== SQLite 领取语句 ===")
    print(statement.compile(dialect=sqlite.dialect()))


if __name__ == "__main__":
    main()
