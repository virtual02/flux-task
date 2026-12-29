from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FLUX_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./flux-task.db"
    default_max_retries: int = 1
    # 任务租约时长：Worker 领取后必须在此时长内上报结果
    claim_lease_seconds: int = 30
    # Worker 没任务时的轮询间隔
    worker_poll_seconds: float = 2.0
    # Worker 连续执行任务之间的间隔，避免空转占满 CPU
    worker_task_gap_seconds: float = 0.1
    # 心跳超过该秒数未更新，视为 Worker 离线
    worker_alive_seconds: int = 60
