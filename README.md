# FluxTask 分布式任务调度与执行平台

FluxTask 是一个面向 Python 后端求职作品集的轻量级任务调度项目。当前版本已跑通「任务提交 → Worker 领取并占用租约 → 执行 → 结果上报 → 失败重试 → 死信」的完整闭环，并实现了 Worker 心跳与过期租约回收，用来处理 Worker 崩溃后任务卡死的问题。

## 当前已实现

- 任务创建、列表查询、详情查询；
- 幂等键防重复提交；
- Worker 领取任务并占用执行租约；
- 并发领取原子化（PostgreSQL 行锁 / SQLite 单语句）；
- Worker 心跳上报与存活状态查询；
- 租约过期自动回收（退回重试或进入死信）；
- 租约所有权校验，过期 Worker 的结果会被拒绝；
- 任务完成、失败、重试；
- 超过重试次数进入死信队列；
- 独立 Worker 进程与独立回收进程；
- SQLite 与 PostgreSQL 双库支持；
- FastAPI 接口与 17 个 pytest 测试（两个方言均通过）。

## 技术栈

- Python 3.13
- FastAPI
- SQLAlchemy 2.x
- PostgreSQL 16 / SQLite（本地开发与生产化两条路）
- psycopg 3
- pytest + httpx TestClient，多进程并发测试
- uv 依赖管理

## 三个进程角色

| 角色 | 启动方式 | 职责 |
| --- | --- | --- |
| API 服务 | `uv run uvicorn app.main:app` | 接收任务、查询状态、提供领取接口 |
| Worker | `uv run python -m app.worker.main` | 上报心跳、领取任务、执行并上报结果 |
| Reaper | `uv run python -m app.worker.reaper` | 扫描过期租约，把卡住的任务退回重试或死信 |

三个进程共用同一个数据库文件（默认 `./flux-task.db`），本地演示开三个终端分别启动即可。

## 快速启动

终端 1：启动 API 服务

```powershell
cd D:\20836\Documents\flux-task
uv run uvicorn app.main:app --reload
```

终端 2：启动 Worker

```powershell
cd D:\20836\Documents\flux-task
$env:FLUX_WORKER_ID = "worker-local-1"
uv run python -m app.worker.main
```

终端 3（可选）：启动租约回收进程

```powershell
cd D:\20836\Documents\flux-task
uv run python -m app.worker.reaper
```

健康检查与接口文档：

```text
http://127.0.0.1:8000/health
http://127.0.0.1:8000/docs
```

## 提交任务的两种方式

方式一：接口文档页面直接调用 `POST /api/v1/tasks`。

方式二：命令行提交：

```powershell
$body = @{
  job_type = "echo"
  payload = @{ message = "hello" }
  idempotency_key = "demo-001"
  max_retries = 1
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/tasks" `
  -ContentType "application/json" -Body $body
```

提交后 Worker 会自动领取并执行，查询结果：

```powershell
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tasks"
```

## 运行测试

```powershell
uv run pytest
```

## 接口概览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/tasks` | 创建任务 |
| GET | `/api/v1/tasks` | 查询任务列表 |
| GET | `/api/v1/tasks/{task_id}` | 查询任务详情 |
| POST | `/api/v1/workers/heartbeat` | Worker 上报心跳 |
| GET | `/api/v1/workers` | 查询 Worker 列表与存活状态 |
| POST | `/api/v1/workers/claim` | Worker 领取任务（204 表示暂无任务） |
| POST | `/api/v1/executions/{task_id}/complete` | 标记任务成功（请求体必须带 `worker_id`） |
| POST | `/api/v1/executions/{task_id}/fail` | 标记任务失败（请求体必须带 `worker_id`） |
| POST | `/api/v1/admin/reap` | 手动触发一次租约回收 |

上报结果时必须声明自己是当前租约持有者，否则返回 `409 Conflict`：

```json
{"worker_id": "worker-local-1", "result": {"echo": "hello"}}
```

`409` 的含义是"这条任务已经不属于你了"：Worker 执行超时、任务被回收后转交给了别的
Worker，此时旧 Worker 的结果必须丢弃，否则会覆盖新 Worker 的执行结果。

### 当前内置任务类型

- `echo`：返回输入的 `message`；
- `add_numbers`：对 `a`、`b` 求和。

## 数据库：SQLite 与 PostgreSQL

默认用 SQLite 跑，零配置。同时支持 PostgreSQL，`FLUX_DATABASE_URL` 直接写
`postgresql://user:pass@host:port/db` 即可（会自动换用 `psycopg` 驱动）。

两个方言下"领取任务"的实现不同：

| 方言 | 领取语句 | 锁语义 |
| --- | --- | --- |
| PostgreSQL | `SELECT ... LIMIT 1 FOR UPDATE SKIP LOCKED` | 被别的事务锁住的行直接跳过 |
| SQLite | 单条 `UPDATE ... WHERE id = (<子查询>) RETURNING id` | 整条语句在写锁内求值，没有中间空档 |

两者都保证同一条任务不会被两个 Worker 同时领走。

### 本地起一个 PostgreSQL（没有 Docker 也能跑）

`scripts/dev_postgres.py` 用 pgserver 在用户目录下解压一份 PostgreSQL 并启动，
不装系统服务、不占用 5432 端口。首次准备：

```powershell
uv venv --python 3.12 .venv-pg
uv pip install --python .venv-pg/Scripts/python.exe pgserver
```

启动（要让它常驻，另开一个终端）：

```powershell
.venv-pg\Scripts\python.exe scripts\dev_postgres.py
```

它会把连接串写进 `.pguri`，然后直接用：

```powershell
$env:FLUX_DATABASE_URL = (Get-Content .pguri -Raw).Trim()
uv run uvicorn app.main:app --reload
```

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FLUX_DATABASE_URL` | `sqlite:///./flux-task.db` | 数据库连接串，支持 `postgresql://` |
| `FLUX_CLAIM_LEASE_SECONDS` | `30` | 任务租约时长（秒） |
| `FLUX_WORKER_ID` | 自动生成 | Worker 进程标识 |
| `FLUX_WORKER_POLL_SECONDS` | `2` | 无任务时的轮询间隔 |
| `FLUX_REAPER_INTERVAL_SECONDS` | `5` | 回收进程扫描间隔 |
| `FLUX_WORKER_ALIVE_SECONDS` | `60` | 心跳超过该时长视为离线 |

测试也支持切换数据库，同一套用例跑两个方言：

```powershell
uv run pytest                                                  # SQLite
$env:FLUX_TEST_DATABASE_URL = (Get-Content .pguri -Raw).Trim()
uv run pytest                                                  # PostgreSQL
```

## 脚本

| 脚本 | 用途 |
| --- | --- |
| `scripts/dev_postgres.py` | 启动本地 PostgreSQL，连接串写进 `.pguri` |
| `scripts/verify_claim_race.py` | 反证脚本：用旧实现重跑并发领取，证明测试能抓出重复分配 |
| `scripts/show_claim_sql.py` | 打印两种方言下真实生成的领取 SQL |

## 目录结构

```text
app/
├── api/          # HTTP 路由（tasks.py 任务 / workers.py Worker）
├── common/       # 时间工具
├── config.py     # 配置
├── db.py         # 数据库连接、方言归一化、SQLite pragma
├── models/       # SQLAlchemy 模型
├── repository/   # 数据访问
├── schemas/      # 请求响应模型
├── service/      # 任务执行逻辑
└── worker/       # Worker 与 Reaper 进程
scripts/          # 本地 PG、反证、SQL 打印
tests/            # 17 个用例，SQLite 与 PostgreSQL 双库通过
```

## 后续路线

1. Redis 缓存与分布式锁，减少数据库热点；
2. RabbitMQ 派发任务与死信队列；
3. 定时任务与简单 DAG 依赖；
4. 执行日志持久化、指标监控与 Docker Compose 部署。

## 当前限制

- 只保证"同一条任务不被同时领走"，不保证 exactly-once：Worker 执行完成但上报失败
  时任务会被重跑，业务侧仍需幂等键兜底；
- 租约是固定的 30 秒，不支持执行中续约，长任务需要把 `FLUX_CLAIM_LEASE_SECONDS` 调大；
- 租约回收把超时当作一次失败，会占用重试额度；
- 心跳只用于观测，不参与"把任务派给谁"的决策；
- 没有权限体系、管理界面和任务执行日志检索。
