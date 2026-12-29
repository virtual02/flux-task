from datetime import datetime, timezone


def utc_now() -> datetime:
    """统一使用带 UTC 时区的时间，避免本地时区参与比较。"""
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite 读出的时间可能不带时区，这里统一补成 UTC。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
