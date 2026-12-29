# FluxTask 设计文档

## 1. 项目定位

FluxTask 是轻量级分布式任务调度与执行平台，用于学习后端任务调度、Worker 租约、失败重试、死信队列和状态一致性。

当前版本包含三个可运行的进程（API 服务、Worker、租约回收器），支持 SQLite 与 PostgreSQL，
任务可以被并发领取、执行、上报，崩溃后租约过期能被自动回收。后续再接入 Redis、RabbitMQ
和容器化部署。

## 2. 目标与非目标

### 目标

- 支持任务提交、查询和状态跟踪；
- 支持 Worker 领取任务并获得执行租约；
- 多 Worker 并发领取同一条任务时不会重复分配；
- Worker 崩溃后过期租约能被自动回收并重新派发；
- 支持成功、失败、重试、死信状态流转；
- 使用幂等键避免同一业务动作重复创建任务；
- 保留任务 payload、执行结果、错误信息和重试次数；
- 通过自动化测试覆盖核心状态路径，并在两种数据库方言上验证。

### 非目标

- 不做前端管理界面；
- 不做任意 Shell 命令执行；
- 不做复杂 DAG 拖拽编排；
- 不做 Kubernetes 调度；
- 不承诺 exactly-once；
- 一期不做多租户和权限体系。

## 3. 总体架构

```text
客户端 / 测试
    │ HTTP
    ▼
FastAPI 路由层（tasks / workers）
    │
    ▼
任务仓库层 task_repo
    │
    ├── SQLAlchemy 模型 TaskExecution / WorkerHeartbeat
    │
    └── SQLite 或 PostgreSQL 持久化

Worker 进程 ──心跳、领取、执行、上报──┐
Reaper 进程 ──扫描过期租约并回收─────┤
                                    ▼
                              同一个数据库
```

三个进程共享同一个数据库，没有引入消息中间件：任务就是数据库里的一行，领取靠一条原子
语句完成，并发正确性以数据库为唯一仲裁者。代价是数据库成为热点，好处是在接入
Redis / RabbitMQ 之前状态依然一致，出问题只看一个地方。

## 4. 数据模型

### 4.1 task_executions

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | UUID 主键 |
| `job_type` | string | 任务类型：`echo` / `add_numbers` |
| `payload` | JSON | 任务输入参数 |
| `status` | string | 任务状态 |
| `idempotency_key` | string | 幂等键，唯一约束 |
| `max_retries` | int | 最大重试次数 |
| `retry_count` | int | 已重试次数 |
| `worker_id` | string | 当前执行 Worker |
| `result` | JSON | 执行结果 |
| `last_error` | string | 最近一次错误 |
| `leased_until` | datetime | 租约到期时间 |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间 |

## 5. 任务状态机

```text
PENDING   待执行
RUNNING   执行中
SUCCESS   成功结束
RETRYING  等待下一次重试
DEAD_LETTER 超过重试次数，进入死信
```

### 状态流转

```text
PENDING → RUNNING → SUCCESS
                  ↘ RUNNING → RETRYING → RUNNING
                                        ↘ DEAD_LETTER
```

### 状态规则

1. 只有 `PENDING` 和 `RETRYING` 的任务可以被领取；
2. 领取后任务变为 `RUNNING`，记录 `worker_id` 和 `leased_until`；
3. 成功后任务变为 `SUCCESS`，清空 Worker 与租约；
4. 失败时若 `retry_count < max_retries`，重试次数加一，状态变为 `RETRYING`；
5. 失败时若已达到最大重试次数，状态变为 `DEAD_LETTER`；
6. 非 `RUNNING` 状态的任务不能直接完成或失败。

## 6. 接口设计

### 6.1 创建任务

`POST /api/v1/tasks`

请求：

```json
{
  "job_type": "echo",
  "payload": {"message": "hello"},
  "idempotency_key": "demo-001",
  "max_retries": 1
}
```

语义：

- 相同幂等键再次提交时，返回已有任务，不创建第二条记录；
- 未知任务类型返回 400；
- 任务创建后默认为 `PENDING`。

### 6.2 查询任务

- `GET /api/v1/tasks`：按创建时间返回任务列表；
- `GET /api/v1/tasks/{task_id}`：查询单个任务详情；
- 不存在的任务返回 404。

### 6.3 Worker 领取任务

`POST /api/v1/workers/claim`

请求：

```json
{
  "worker_id": "worker-a",
  "lease_seconds": 30
}
```

语义：

- 选择最早创建的可执行任务；
- 任务必须处于 `PENDING` 或 `RETRYING`；
- 租约为空或已过期时才可领取；
- 没有可领取任务时返回 204；
- 多个 Worker 并发领取时不会拿到同一条任务（实现见第 10 节）。

### 6.4 完成任务

`POST /api/v1/executions/{task_id}/complete`

请求：

```json
{
  "worker_id": "worker-a",
  "result": {"echo": "hello"}
}
```

仅 `RUNNING` 任务可以标记为成功，且 `worker_id` 必须等于当前持有租约的 Worker：

- 缺少 `worker_id` → 422；
- 任务已被回收并转交给别的 Worker → 409；
- 任务状态不是 `RUNNING` → 400。

### 6.5 失败任务

`POST /api/v1/executions/{task_id}/fail`

请求：

```json
{
  "worker_id": "worker-a",
  "error": "failure reason"
}
```

校验规则与完成接口一致。仅 `RUNNING` 任务可以标记失败；系统按最大重试次数决定进入 `RETRYING` 还是 `DEAD_LETTER`。

## 7. 内置任务处理器

一期只实现无外部副作用的任务，避免早期依赖外部服务：

| 任务类型 | 输入 | 输出 |
| --- | --- | --- |
| `echo` | `payload.message` | `{"echo": message}` |
| `add_numbers` | `payload.a`, `payload.b` | `{"sum": a + b}` |

## 8. 当前测试覆盖

阶段一（5 个）：

- 健康检查；
- 创建任务与幂等键重复提交；
- 领取任务并完成成功任务；
- 加法任务结果记录；
- 首次失败进入重试、再次失败进入死信队列。

阶段二（5 个）：

- Worker 心跳注册并标记存活；
- 心跳超时后标记为离线；
- 租约过期任务退回 `RETRYING` 并占用一次重试额度；
- 重试额度已用尽时租约过期直接进入 `DEAD_LETTER`；
- 被回收的任务可以被另一个 Worker 重新领取并执行成功。

阶段三（7 个）：

- 多进程并发领取 200 条任务，无重复分配、无遗漏；
- 队列为空时领取返回 None；
- 任务被回收转交后，旧 Worker 上报成功被拒（409）且结果不写入；
- 旧 Worker 上报失败同样被拒（409），且不消耗新租约的重试额度；
- 当前租约持有者可以正常完成；
- 上报缺少 `worker_id` 时返回 422；
- 执行超时但还没被回收时，原 Worker 仍可正常上报成功。

`tests/test_concurrent_claim.py` 用多进程而不是多线程：CPython 的 GIL 切换间隔
（默认 5ms）大于一次本地 SQL 往返，线程版跑不出真并发，旧实现也能碰巧通过。
区分力由 `scripts/verify_claim_race.py` 证明：用旧实现跑同样压力，SQLite 与
PostgreSQL 上每轮都出现 25–62 次重复分配，换成当前实现后为 0。

## 9. Worker 心跳与租约回收

### 9.1 为什么要租约

Worker 领取任务后可能崩溃、被 kill 或网络中断。如果只把状态改成 `RUNNING`，任务会永久卡住，没有任何进程再处理它。因此领取任务时必须同时写入 `leased_until`，表示"在这段时间内只有我能上报结果"。

### 9.2 心跳表 worker_heartbeats

| 字段 | 说明 |
| --- | --- |
| `worker_id` | 主键，Worker 标识 |
| `status` | 当前状态（`ACTIVE` 等） |
| `last_heartbeat_at` | 最近一次心跳时间 |
| `started_at` | 首次注册时间 |

Worker 每次领取任务前都会上报一次心跳；`GET /api/v1/workers?alive_seconds=60` 用「当前时间 − 最近心跳」判断是否离线。心跳只用于观测和排查，不参与任务状态判定。

### 9.3 回收规则

`reclaim_expired_leases` 挑选 `status=RUNNING` 且 `leased_until < now` 的任务：

1. 清空 `worker_id` 与 `leased_until`；
2. 写入 `last_error = "lease expired: ..."`；
3. 若 `retry_count < max_retries`：`retry_count += 1`，状态改为 `RETRYING`；
4. 否则：状态改为 `DEAD_LETTER`。

超时被当成一次失败并占用一次重试额度，这是刻意的取舍：避免"任务一直失败、Worker 一直崩溃"时被无限重派。代价是一次崩溃会消耗一次重试机会，因此 `max_retries` 至少给 1。

### 9.4 三个进程的分工

| 进程 | 入口 | 职责 |
| --- | --- | --- |
| API 服务 | `app.main:app` | 接收任务、查询状态、暴露领取与回收接口 |
| Worker | `python -m app.worker.main` | 心跳、领取、执行、上报结果 |
| Reaper | `python -m app.worker.reaper` | 周期扫描过期租约并回收 |

Reaper 独立进程而不是塞进 API 服务，是为了避免多副本部署时每个 API 实例都做重复扫描，也方便单独控制扫描频率。

## 10. 并发领取与租约所有权

### 10.1 为什么"先查后改"一定是错的

最初的领取实现是"先 SELECT 一行，再 UPDATE 这一行"。两个 Worker 并发时会发生：

```
T1: SELECT → 拿到任务 A
T2: SELECT → 也拿到任务 A      ← 两条 SELECT 都不加锁，互不阻塞
T1: UPDATE A, commit
T2: UPDATE A, commit           ← T2 覆盖 T1，同一任务被领了两次
```

这个窗口不是理论问题。用多进程跑 40 条任务、8 个领取者，旧实现在 SQLite 上每轮
重复 14–25 次，在 PostgreSQL 上每轮重复 25–62 次（`scripts/verify_claim_race.py`）。

### 10.2 两条方言的正确实现

| 方言 | 语句 | 为什么正确 |
| --- | --- | --- |
| PostgreSQL | `SELECT ... ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED` | 被锁定行对其他事务不可见，后到者自动拿下一行 |
| SQLite | 单条 `UPDATE ... WHERE id = (<SELECT ... LIMIT 1>) RETURNING id` | 无 `FOR UPDATE`，但整条语句在写锁内求值，不存在中间空档 |

SQLite 用 WAL + `busy_timeout=5000` 兜住并发写的短暂锁竞争。维度上它保证的是
"单机多进程不重复"，跨机部署必须换 PostgreSQL。

`scripts/show_claim_sql.py` 可以打印两种方言实际生成的 SQL，用于确认 `FOR UPDATE
SKIP LOCKED` 没有被静默丢掉。

### 10.3 租约所有权校验

并发领取解决"同时领"，所有权校验解决"领完之后又回来"。场景：

```
worker-A 领走任务（lease 30s），执行卡住
30s 后 Reaper 回收 → RETRYING
worker-B 领走，开始执行
worker-A 终于跑完，调 complete 上报成功   ← 如果没有校验就会覆盖 B 的结果
```

因此 `complete` / `fail` 的请求体必须带 `worker_id`，`require_lease_owner` 校验
三件事：任务存在、状态是 `RUNNING`、`task.worker_id` 等于上报方。最后一条不满足时
抛 `LeaseConflictError`，接口返回 409，结果直接丢弃。

只校验持有者、不校验 `leased_until` 是否过期，是有意的：任务可能确实执行完了但耗时
超过租约、而 Reaper 还没扫到，此时让它上报成功是对的。一旦被回收转交，`worker_id`
就变了，校验自然会拦住。

Worker 侧（`app/worker/runner.py`）捕获 `LeaseConflictError` 后回滚并继续领下一单，
不会因为一次"上报被拒"就让整个进程退出。

## 11. 风险与待验证

1. 只保证"同一条任务不被同时领走"，不保证 exactly-once：Worker 执行完但上报失败或超时，任务会被重跑，业务侧仍需幂等键兜底；
2. 租约固定、不支持执行中续约：单个任务执行时间必须小于 `FLUX_CLAIM_LEASE_SECONDS`，否则会被回收重派；
3. 任务执行日志尚未持久化，只输出到进程标准输出；
4. 任务结果和错误信息没有审计历史，只保留最近一次；
5. 心跳只用于观测，还没有接入"只把任务派给存活 Worker"的调度策略；
6. SQLite 只验证了单机多进程，跨机部署必须用 PostgreSQL（已支持）；
7. 生产数据库连接池、索引、迁移和备份策略待后续设计。

## 12. 后续里程碑

| 阶段 | 内容 | 验收标准 |
| --- | --- | --- |
| 1 | 任务提交、领取、完成、失败重试 | 5 个测试通过 |
| 2 | Worker 独立进程、心跳、租约过期重认领 | 可模拟 Worker 崩溃后任务重新领取（已完成，10 个测试） |
| 3 | PostgreSQL 支持、并发原子领取、租约所有权校验 | 多进程并发领取无重复；旧 Worker 上报被拒（已完成，17 个测试双库通过） |
| 4 | RabbitMQ 派发、死信队列、定时任务 | 任务流转可观测、可回放 |
| 5 | Docker Compose 部署与压测 | 本地一键启动，保留真实压测记录 |
