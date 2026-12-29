"""租约所有权证明：任务被回收并转交给新 Worker 后，旧 Worker 的结果必须被拒绝。"""
from datetime import timedelta

from app.common.timeutil import utc_now
from app.models.task import TaskExecution


def create_task(c, key: str, max_retries: int = 1):
    response = c.post(
        "/api/v1/tasks",
        json={
            "job_type": "echo",
            "payload": {"message": "hello"},
            "idempotency_key": key,
            "max_retries": max_retries,
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def expire_lease(client, task_id: str) -> None:
    session = client.app.state.session_factory()
    try:
        task = session.get(TaskExecution, task_id)
        task.leased_until = utc_now() - timedelta(seconds=5)
        session.commit()
    finally:
        session.close()


def reassign(client, key: str) -> str:
    """造出「旧 Worker 的租约被回收，任务转交给新 Worker」的局面。"""
    task_id = create_task(client, key)
    first = client.post("/api/v1/workers/claim", json={"worker_id": "worker-old"})
    assert first.json()["worker_id"] == "worker-old"

    expire_lease(client, task_id)
    assert client.post("/api/v1/admin/reap").json()["reclaimed"] == 1

    second = client.post("/api/v1/workers/claim", json={"worker_id": "worker-new"})
    assert second.json()["id"] == task_id
    assert second.json()["worker_id"] == "worker-new"
    return task_id


def test_stale_worker_complete_is_rejected(client):
    task_id = reassign(client, "owner-complete")

    stale = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-old", "result": {"echo": "stale"}},
    )
    assert stale.status_code == 409

    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["status"] == "RUNNING"
    assert detail["worker_id"] == "worker-new"
    assert detail["result"] is None, "旧 Worker 的结果不能写入"


def test_stale_worker_fail_is_rejected(client):
    task_id = reassign(client, "owner-fail")

    stale = client.post(
        f"/api/v1/executions/{task_id}/fail",
        json={"worker_id": "worker-old", "error": "stale failure"},
    )
    assert stale.status_code == 409

    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["status"] == "RUNNING"
    assert detail["worker_id"] == "worker-new"
    assert detail["retry_count"] == 1, "旧 Worker 不能让新租约白白消耗重试额度"
    assert detail["last_error"] is None


def test_current_lease_owner_can_complete(client):
    task_id = reassign(client, "owner-ok")

    ok = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-new", "result": {"echo": "fresh"}},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "SUCCESS"
    assert ok.json()["result"] == {"echo": "fresh"}


def test_complete_without_worker_id_is_rejected(client):
    task_id = create_task(client, "owner-missing")
    client.post("/api/v1/workers/claim", json={"worker_id": "worker-a"})

    missing = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"result": {"echo": "x"}},
    )
    assert missing.status_code == 422, "上报方身份是必填项"


def test_expired_lease_owner_can_still_report(client):
    """任务确实执行完但耗时超过租约、回收者还没扫到时，原 Worker 仍可上报。"""
    task_id = create_task(client, "owner-slow")
    client.post("/api/v1/workers/claim", json={"worker_id": "worker-slow"})
    expire_lease(client, task_id)

    ok = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-slow", "result": {"echo": "slow-but-done"}},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "SUCCESS"
