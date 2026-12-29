import os
import pathlib
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmp = pathlib.Path(tempfile.mkdtemp(prefix="flux-task-"))
# 默认跑 SQLite；设置 FLUX_TEST_DATABASE_URL 即可把同一套测试跑在真实 Postgres 上：
#   $env:FLUX_TEST_DATABASE_URL = (Get-Content .pguri)
os.environ["FLUX_DATABASE_URL"] = os.environ.get(
    "FLUX_TEST_DATABASE_URL", f"sqlite:///{_tmp / 'test.db'}"
)

from app.db import Base, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def client():
    with TestClient(app) as c:
        Base.metadata.drop_all(app.state.engine)
        init_db(app.state.engine)
        yield c


@pytest.fixture
def db_dialect(client) -> str:
    return client.app.state.engine.dialect.name
