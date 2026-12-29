"""本地开发用 PostgreSQL 进程。

用途：在没有 Docker 的机器上起一个真实 PostgreSQL 实例，用于验证
`SELECT ... FOR UPDATE SKIP LOCKED` 的并发领取行为。

前置条件（一次性）：
    uv venv --python 3.12 .venv-pg
    uv pip install --python .venv-pg/Scripts/python.exe pgserver

用法（保持该进程常驼）：
    .venv-pg\\Scripts\\python.exe scripts/dev_postgres.py

启动成功后会把连接串写入项目根的 `.pguri` 文件，其他进程读该文件即可：

    Get-Content .pguri

数据目录默认 `.pgdata`，端口由 pgserver 分配（写入 `.pgdata/port`）。
"""
import os
import pathlib
import sys
import time

import pgserver

PGDATA = pathlib.Path(os.getenv("FLUX_PGDATA", ".pgdata")).resolve()
URI_FILE = pathlib.Path(os.getenv("FLUX_PGURI_FILE", ".pguri")).resolve()


def main() -> None:
    server = pgserver.get_server(str(PGDATA), cleanup_mode=None)
    uri = server.get_uri()
    URI_FILE.write_text(uri, encoding="utf-8")
    print(f"FLUX_PGDATA={PGDATA}", flush=True)
    print(f"FLUX_DATABASE_URL={uri}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.cleanup()
        sys.exit(0)


if __name__ == "__main__":
    main()
