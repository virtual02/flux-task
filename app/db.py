from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

# SQLite 写锁等待时间（秒）。多进程并发领取时靠它兜住短暂锁竞争。
SQLITE_BUSY_TIMEOUT_MS = 5000


class Base(DeclarativeBase):
    pass


def normalize_database_url(database_url: str) -> str:
    """把常见的 Postgres 连接串改写成 SQLAlchemy 认识的驱动形式。

    支持 `postgresql://`、`postgres://` 与已带驱动名的写法；
    `postgresql://` 会补成 `postgresql+psycopg://`，避免 SQLAlchemy 去加载
    未安装的 psycopg2。
    """
    if database_url.startswith("postgresql+") or not database_url.startswith("postgres"):
        return database_url
    for prefix in ("postgresql://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql+psycopg://" + database_url[len(prefix):]
    return database_url


def build_engine(database_url: str):
    url = normalize_database_url(database_url)

    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_MS / 1000},
        )

        @event.listens_for(engine, "connect")
        def _apply_sqlite_pragmas(dbapi_connection, _connection_record):  # noqa: ARG001
            cursor = dbapi_connection.cursor()
            # WAL 允许读写并发，busy_timeout 让并发写等待而不是立刻报 locked。
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        return engine

    return create_engine(url, pool_pre_ping=True)


def make_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine) -> None:
    # 延迟导入模型，避免循环依赖，同时确保所有表都注册到 metadata。
    from app.models import task, worker  # noqa: F401

    Base.metadata.create_all(engine)
