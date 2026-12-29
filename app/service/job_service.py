def execute_job(job_type: str, payload: dict) -> dict:
    if job_type == "echo":
        message = str(payload.get("message", ""))
        return {"echo": message}

    if job_type == "add_numbers":
        a = int(payload["a"])
        b = int(payload["b"])
        return {"sum": a + b}

    raise ValueError(f"unsupported job type: {job_type}")
