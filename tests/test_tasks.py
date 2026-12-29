def create_task(c, key: str, job_type: str, payload: dict, max_retries: int = 1):
    return c.post(
        "/api/v1/tasks",
        json={
            "job_type": job_type,
            "payload": payload,
            "idempotency_key": key,
            "max_retries": max_retries,
        },
    )


def test_create_task_duplicate_key_returns_same_task(client):
    first = create_task(client, "echo-1", "echo", {"message": "hello"})
    assert first.status_code == 201
    second = create_task(client, "echo-1", "echo", {"message": "hello"})
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]


def test_claim_and_complete_echo_task(client):
    created = create_task(client, "echo-2", "echo", {"message": "world"})
    task_id = created.json()["id"]

    claim = client.post("/api/v1/workers/claim", json={"worker_id": "worker-a"})
    assert claim.status_code == 200
    assert claim.json()["status"] == "RUNNING"
    assert claim.json()["id"] == task_id

    complete = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-a", "result": {"echo": "world"}},
    )
    assert complete.status_code == 200
    assert complete.json()["status"] == "SUCCESS"
    assert complete.json()["result"] == {"echo": "world"}


def test_add_numbers_job_result(client):
    created = create_task(client, "add-1", "add_numbers", {"a": 3, "b": 5})
    task_id = created.json()["id"]

    client.post("/api/v1/workers/claim", json={"worker_id": "worker-b"})
    complete = client.post(
        f"/api/v1/executions/{task_id}/complete",
        json={"worker_id": "worker-b", "result": {"sum": 8}},
    )
    assert complete.status_code == 200
    assert complete.json()["result"] == {"sum": 8}


def test_fail_retries_then_dead_letter(client):
    created = create_task(client, "fail-1", "echo", {"message": "retry"}, max_retries=1)
    task_id = created.json()["id"]

    client.post("/api/v1/workers/claim", json={"worker_id": "worker-c"})
    first_fail = client.post(
        f"/api/v1/executions/{task_id}/fail",
        json={"worker_id": "worker-c", "error": "first failure"},
    )
    assert first_fail.status_code == 200
    assert first_fail.json()["status"] == "RETRYING"
    assert first_fail.json()["retry_count"] == 1

    client.post("/api/v1/workers/claim", json={"worker_id": "worker-c"})
    second_fail = client.post(
        f"/api/v1/executions/{task_id}/fail",
        json={"worker_id": "worker-c", "error": "second failure"},
    )
    assert second_fail.status_code == 200
    assert second_fail.json()["status"] == "DEAD_LETTER"
    assert second_fail.json()["last_error"] == "second failure"
