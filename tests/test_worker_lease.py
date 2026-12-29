from datetime import timedelta

from app.common.timeutil import utc_now
from app.models.task import TaskExecution


def create_task(c, key: str, job_type: str = "echo", payload: dict | None = None, max_retries: int = 1):
    return c.post(
        "/api/v1/tasks",
        json={
            "job_type": job_type,
            "payload": payload or {"message": "hello"},
            "idempotency_key": key,
            "max_retries": max_retries,
        },
    )


def expire_lease(client, task_id: str) -> None:
    """把某个任务的租约改成已过期，模拟 Worker 崩溃后没有上报结果。"""
    session = client.app.state.session_factory()
    try:
        task = session.get(TaskExecution, task_id)
        task.leased_until = utc_now() - timedelta(seconds=5)
        session.commit()
    finally:
        session.close()


def test_heartbeat_registers_and_marks_alive(client):
    response = client.post(
        "/api/v1/workers/heartbeat",
        json={"worker_id": "worker-hb", "status": "ACTIVE"},
    )
    assert response.status_code == 200
    assert response.json()["worker_id"] == "worker-hb"
    assert response.json()["alive"] is True

    listing = client.get("/api/v1/workers")
    assert listing.status_code == 200
    workers = {w["worker_id"]: w for w in listing.json()}
    assert workers["worker-hb"]["alive"] is True


def test_worker_becomes_offline_when_heartbeat_stale(client):
    client.post("/api/v1/workers/heartbeat", json={"worker_id": "worker-stale"})

    # alive_seconds=0 时，任何已有心跳都算过期
    listing = client.get("/api/v1/workers", params={"alive_seconds": 0})
    workers = {w["worker_id"]: w for w in listing.json()}
    assert workers["worker-stale"]["alive"] is False


def test_expired_lease_is_reclaimed_to_retrying(client):
    created = create_task(client, "lease-1", max_retries=1)
    task_id = created.json()["id"]

    claim = client.post("/api/v1/workers/claim", json={"worker_id": "worker-crash"})
    assert claim.status_code == 200
    assert claim.json()["status"] == "RUNNING"

    expire_lease(client, task_id)

    reap = client.post("/api/v1/admin/reap")
    assert reap.status_code == 200
    assert reap.json() == {"reclaimed": 1, "task_ids": [task_id]}

    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["status"] == "RETRYING"
    assert detail["retry_count"] == 1
    assert detail["worker_id"] is None
    assert "lease expired" in detail["last_error"]


def test_expired_lease_goes_dead_letter_when_retries_used_up(client):
    created = create_task(client, "lease-2", max_retries=0)
    task_id = created.json()["id"]

    client.post("/api/v1/workers/claim", json={"worker_id": "worker-crash"})
    expire_lease(client, task_id)

    client.post("/api/v1/admin/reap")

    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["status"] == "DEAD_LETTER"
    assert detail["retry_count"] == 0
    assert "lease expired" in detail["last_error"]


def test_reclaimed_task_can_be_claimed_by_another_worker(client):
    created = create_task(client, "lease-3", max_retries=1)
    task_id = created.json()["id"]

    client.post("/api/v1/workers/claim", json={"worker_id": "worker-crash"})
    expire_lease(client, task_id)
    client.post("/api/v1/admin/reap")

    reclaim = client.post("/api/v1/workers/claim", json={"worker_id": "worker-healthy"})
    assert reclaim.status_code == 200
    assert reclaim.json()["id"] == task_id
    assert reclaim.json()["worker_id"] == "worker-healthy"

    complete = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-healthy", "result": {"echo": "hello"}},
    )
    assert complete.status_code == 200
    assert complete.json()["status"] == "SUCCESS"
