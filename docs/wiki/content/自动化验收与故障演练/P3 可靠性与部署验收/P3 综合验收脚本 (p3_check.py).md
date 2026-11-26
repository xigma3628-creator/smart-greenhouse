# P3 综合验收脚本 (p3_check.py)

<cite>
**本文引用的文件 **
- [tools/p3_check.py](../../../../tools/p3_check.py)
- [tools/p2_check.py](../../../../tools/p2_check.py)
- [tools/p3_browser_check.cjs](../../../../tools/p3_browser_check.cjs)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与超时特性](#性能与超时特性)
8. [命令与输出产物](#命令与输出产物)
9. [断言、证据格式与非零返回约定](#断言证据格式与非零返回约定)
10. [与其他阶段脚本的衔接](#与其他阶段脚本的衔接)
11. [排障指南](#排障指南)
12. [结论](#结论)

## 引言

`p3_check.py` 是草莓大棚智能系统的 P3 本地验收入口。它在临时目录中启动 broker、Agent、Server，自动注入 admin 与 guest 角色 Token，配置边缘心跳超时阈值，并通过 WebSocket 验证 EdgeWatcher 在线→离线→在线周期；同时校验审计日志、报警记录、权限控制、配置导出/导入、备份恢复、规则热加载、崩溃恢复与浏览器侧令牌认证。

它不是孤立脚本：其 `P3Runner` 继承自 P2 的 `Runner`，并复用 `WebhookSink`、端口工具及通用 HTTP 方法，从而保证 P2 到 P3 的基础服务生命周期完全一致。

## 项目结构定位

```mermaid
graph TB
    p3["tools/p3_check.py<br/>P3 验收主流程"] --> runner["p3_check.P3Runner<br/>继承 Runner"]
    runner --> base_runner["tools/p2_check.Runner"]
    runner --> sink["p3_check.WebhookSink<br/>复用 p2_check.WebhookSink"]
    p3 --> watcher["p3_check.EdgeWatcher<br/>WS 订阅器"]
    p3 --> browser["tools/p3_browser_check.cjs<br/>Electron 页面验证"]
    p3 --> recovery["tools/p3_crash_recovery.py<br/>崩溃恢复子测试"]
```

**图示来源**
- [tools/p3_check.py:1-120](../../../../tools/p3_check.py#L1-L120)
- [tools/p2_check.py:150-240](../../../../tools/p2_check.py#L150-L240)
- [tools/p3_browser_check.cjs:1-70](../../../../tools/p3_browser_check.cjs#L1-L70)

## 核心组件

| 组件 | 职责 | 关键行为 |
|---|---|---|
| `P3Runner.prepare_configs` | 注入认证与心跳参数 | 打开 server config YAML，启用 auth 并写入 admin/guest token；将 edge_timeout_s 设为 30；把默认 rules.json 拷贝到临时目录作为 Agent rules 路径 |
| `P3Runner.start_server` | 启动 Server 服务 | 设置 `P2_CONFIG`、`WECOM_WEBHOOK`，调用 uvicorn 绑定 127.0.0.1 和随机端口 |
| `wait_http_auth` | 带认证的 health 就绪探测 | 使用 admin Token 反复调用 `/api/health`，直到健康检查返回 db=ok |
| `wait_api` | 条件轮询 API | 用 admin Token 循环读取指定路径，直到谓词为真或超时 |
| `EdgeWatcher` | 独立线程订阅 WS | 连接到 `/ws?token=admin`，收集 type=edge 事件，支持关闭线程 |
| `cli_backup` | 调用 server/backup.py | 以 UTF-8 标准输出运行备份工具，解析最后一行 JSON |
| `run_auth_browser` | 启动 Electron 验证 | 调用 `p3_browser_check.cjs`，写入 `browser-auth.log`，提取 `P3_BROWSER_RESULT` |
| `main()` | 编排完整验收 | 启动基础设施、执行 A1/A1b/A5/A2/A2b/A4/A4b/A3/A6/A9 |

**章节来源**
- [tools/p3_check.py:24-88](../../../../tools/p3_check.py#L24-L88)
- [tools/p3_check.py:121-199](../../../../tools/p3_check.py#L121-L199)

## 架构总览

```mermaid
sequenceDiagram
    participant Test as "p3_check.main()"
    participant Temp as "临时目录"
    participant Broker as "broker/dev_broker.mjs"
    participant Agent as "edge/agent.py"
    participant Server as "server.app(Uvicorn)"
    participant WS as "WebSocket /ws?token=admin"
    participant Backup as "server/backup.py"
    participant Browser as "p3_browser_check.cjs"

    Test->>Temp: 创建 temp, evidence, WebhookSink
    Test->>Broker: start_broker()
    Test->>Agent: start_agent()
    Test->>Server: start_server()
    Test->>Server: wait_http_auth(/api/health, admin)
    Test->>Server: wait_api(/api/overview, edge.online=true)
    Test->>WS: EdgeWatcher 连接
    Test->>Agent: stop(agent)
    Test->>Server: wait_api(/api/overview, edge.online=false)
    alt 告警≤35秒且WS离线标记出现
        Test->>Agent: start_agent()
        Test->>Server: wait_api(/api/overview, edge.online=true)
        Test->>WS: 恢复 event online=true
    else
        Test->>Test: A1 FAIL
    end
    Test->>Browser: run_auth_browser(base, evidence)
    Test->>Backup: export/import/restore
    Test->>Test: 汇总 results → p3-results.json
```

**图示来源**
- [tools/p3_check.py:136-371](../../../../tools/p3_check.py#L136-L371)
- [tools/p2_check.py:235-285](../../../../tools/p2_check.py#L235-L285)

## 详细组件分析

### `P3Runner`：P2 Runner 的扩展点

`P3Runner` 不重写 `__init__`、`start_broker`、`stop` 等基类方法，而是通过扩展 `prepare_configs` 和 `start_server` 完成：

1. 调父类 `prepare_configs`，获得基础 broker/port/db/rules 配置。
2. 向 server YAML 注入 `auth.enabled` 与 `tokens`。
3. 强制设置 `thresholds.edge_timeout_s = 30`。
4. 复制工程根目录下 `edge/rules/default_rules.json` 到临时目录。
5. 更新 edge YAML，让 `rules` 指向临时配置文件。
6. 启动 Server 时额外注入 `WECOM_WEBHOOK`，并把 health 检查替换为带 admin Token 的等待函数。

这保证了 P3 在 P2 的基础上多了一个“认证 + 心跳阈值 + 隔离规则”维度，但进程模型、端口分配策略、日志落盘位置保持一致。

```mermaid
classDiagram
    class Runner {
        +temp : Path
        +evidence : Path
        +broker_port : int
        +server_port : int
        +webhook_url : str
        +procs : dict
        +logs : dict
        +edge_config : Path
        +server_config : Path
        +db_path : Path
        +base : str
        +prepare_configs()
        +start_broker()
        +start_agent()
        +start_server()
        +stop(name)
        +close()
    }

    class P3Runner {
        +ADMIN : str
        +GUEST : str
        +prepare_configs()
        +start_server()
    }

    class WebhookSink {
        +events : list
        +url : str
        +wait(timeout)
        +close()
    }

    Runner <|-- P3Runner
    P3Runner --> WebhookSink : "在 main 中使用实例 URL"
```

**图示来源**
- [tools/p2_check.py:215-285](../../../../tools/p2_check.py#L215-L285)
- [tools/p3_check.py:48-88](../../../../tools/p3_check.py#L48-L88)

**章节来源**
- [tools/p3_check.py:48-88](../../../../tools/p3_check.py#L48-L88)
- [tools/p2_check.py:215-310](../../../../tools/p2_check.py#L215-L310)

### `EdgeWatcher`：WebSocket 边缘状态观测器

`EdgeWatcher` 在构造时即启动一个 daemon 线程，目标方法 `run(url)`：

- 使用 `websockets.sync.client.connect` 以 `open_timeout=10` 连接 WS。
- 每次调用 `socket.recv(timeout=0.5)`，发生超时则继续等待。
- 当报文 `type` 为 `edge` 时，追加 `(monotonic_time, data)` 到事件列表。
- 所有异常保存为 `self.error`，不直接向上抛出。
- `close()` 触发停止标志，最多等待线程 3 秒退出。

该设计允许主测试线程在 Agent 停止/重启期间同步判断 WS 事件，而不需要复杂回调锁。

```mermaid
flowchart TD
    Start["创建 EdgeWatcher(url)"] --> ThreadStart["后台线程启动 run(url)"]
    ThreadStart --> Connect["websockets.sync.client.connect(open_timeout=10)"]
    Connect --> Loop{"stopped ?"}
    Loop -->|否| Recv["recv(timeout=0.5)"]
    Recv --> Timeout{"TimeoutError ?"}
    Timeout -->|是| Loop
    Timeout -->|否| Parse["JSON.loads(packet)"]
    Parse --> TypeCheck{"data.type == 'edge' ?"}
    TypeCheck -->|是| Append["events.append(时间, data)"]
    Append --> Loop
    TypeCheck -->|否| Loop
    Loop -->|是| ThreadEnd["线程结束"]
    Close["close() stopped=True; join(3s)"] --> ThreadEnd
```

**图示来源**
- [tools/p3_check.py:90-119](../../../../tools/p3_check.py#L90-L119)

**章节来源**
- [tools/p3_check.py:90-119](../../../../tools/p3_check.py#L90-L119)

### 在线→离线→在线主流程

```mermaid
flowchart TD
    Entry["main() 已就绪"] --> Observe["建立 EdgeWatcher 连接 /ws?token=admin"]
    Observe --> Snapshot{"至少收到一条快照?"}
    Snapshot -->|否| WatcherFail["抛出运行时错误"]
    Snapshot -->|是| StopAgent["runner.stop('agent')"]
    StopAgent --> OfflineWait["wait_api(/api/overview, edge.online=false)"]
    OfflineWait --> OfflineElapsed["offline_elapsed = 停止时刻 - 下线检测时刻"]
    OfflineElapsed --> FetchAlarms["GET /api/alarms?limit=500"]
    FetchAlarms --> WaitHeartbeatAlarm["轮询是否有 '边缘心跳离线' 消息"]
    WaitHeartbeatAlarm --> AlarmOK{"alarm_elapsed ≤ 35s 且 WS 有 offline ?"}
    AlarmOK -->|是| RecordA1["record(A1 PASS)"]
    AlarmOK -->|否| RecordA1Fail["record(A1 FAIL)"]
    RecordA1 --> RestartAgent["runner.start_agent()"]
    RecordA1Fail --> RestartAgent
    RestartAgent --> RecoveryWait["wait_api(/api/overview, edge.online=true)"]
    RecoveryWait --> WSCheck["WS 是否出现 online=true 事件"]
    WSCheck --> AlarmRecovery["是否在 8s 内出现 '边缘心跳已恢复' ?"]
    AlarmRecovery --> RecordA1b["record(A1b PASS/FAIL)"]
```

**图示来源**
- [tools/p3_check.py:136-235](../../../../tools/p3_check.py#L136-L235)

**章节来源**
- [tools/p3_check.py:136-235](../../../../tools/p3_check.py#L136-L235)

### 权限与登录断：A5

A5 不是单一 HTTP 请求，而是一组约束：

| 步骤 | 调用 | 预期状态 | 含义 |
|---|---|---:|---|
| 1 | GET `/api/overview`，带 guest Token | 200 | guest 可读 |
| 2 | POST `/api/cmd`，带 guest Token | 403 | guest 不可写控制指令 |
| 3 | GET `/api/overview`，无 Token | 401 | 匿名访问被拒绝 |
| 4 | POST `/api/auth/login`，body `{token: ADMIN}` | 200 且 role=“admin” | 登录成功 |
| 5 | POST `/api/cmd`，带 admin Token，翻转 fans | 200 且 ack.ok=true 且 on=期望值 | admin 可写 |
| 6 | GET `/api/overview`，确认设备状态已变化 | 成功且状态匹配 | 后端控制闭环 |
| 7 | 观察 `/api/overview.safeMode` | false | 安全模式恢复 |

只有上述全部成立时 A5 才 PASS。

```mermaid
flowchart TD
    GuestGet["GET /api/overview + guest"] --> GOK{"200 ?"}
    GuestPost["POST /api/cmd + guest"] --> GWrite{"403 ?"}
    Missing["GET /api/overview 无 token"] --> AuthNeeded{"401 ?"}
    Login["POST /api/auth/login + admin token"] --> LoginOK{"role=='admin' ?"}
    AdminCmd["POST /api/cmd + admin"] --> CmdOK{"ack.ok && on==预期 ?"}
    Confirm["GET /api/overview 确认 on 反转"] --> Confirmed{"匹配 ?"}
    Safe["GET /api/overview.safeMode"] --> SafeMode{"false ?"}
    GOK --> Result["A5 结果合并"]
    GWrite --> Result
    AuthNeeded --> Result
    LoginOK --> Result
    CmdOK --> Result
    Confirmed --> Result
    SafeMode --> Result
```

**图示来源**
- [tools/p3_check.py:235-270](../../../../tools/p3_check.py#L235-L270)

**章节来源**
- [tools/p3_check.py:235-270](../../../../tools/p3_check.py#L235-L270)

### 配置与规则处理

#### A2：非法配置拒绝且文件不变

A2 校验三次行为：

1. GET `/api/config/export` 取得原始配置副本。
2. POST `/api/config/import` 传入原始 JSON 文本 `'{'`，应返回 4xx 无效 JSON。
3. 修改 schema（如把数值改为字符串）后再次 import，也应返回 4xx。
4. 比较当前 server YAML 文件的 SHA-256 与准备阶段的哈希，应保持相等。

#### A2b：合法配置落地并 reload

A2b 在 A2 基础上进一步验证：

- 把 `thresholds.temp_high` 改为有效新值 35.5。
- 调用 `/api/config/import` 提交新配置。
- 再次调用 `/api/config/export`，确认服务端响应中的 `thresholds.temp_high` 已是 35.5。
- 最后恢复为原始配置，确保后续断言不受影响。

#### A4/A4b：规则导入导出与审计、热加载

A4 侧重审计可追踪性：

- 获取 `/api/rules`，修改第一条规则的 label。
- PUT `/api/rules` 推送规则。
- 回放原始规则，要求至少触发两次“规则已热加载”。
- 查询 `/api/audit?limit=100`，检查 action 集合包含 `cmd`、`rules.update`、`config.export`、`config.import`、`auth.login`。
- 这些关键操作的 who 字段必须都是 admin。

A4b 单独关注“规则热加载是否到达 edge”，依据是 Agent log 中“规则已热加载”的出现次数是否增加。

```mermaid
flowchart TD
    Export["/api/config/export"] --> ImportBad["/api/config/import '{'"]
    ImportBad --> SchemaBad["/api/config/import 数值改字符串"]
    SchemaBad --> HashCheck["比较 server YAML 哈希"]
    Export --> Change["temp_high=35.5"]
    Change --> ImportGood["/api/config/import 合法配置"]
    ImportGood --> ReExport["/api/config/export"]
    ReExport --> Restore["/api/config/import 原配置"]
    RulesGet["/api/rules"] --> RulesPut["PUT /api/rules 修改规则"]
    RulesPut --> ReloadCheck["规则热加载≥2次"]
    ReloadCheck --> Audit["/api/audit?limit=100"]
    Audit --> Required["action 包含 cmd/rules.update/config.export/config.import/auth.login"]
    Required --> WhoCheck["who 全为 admin"]
```

**图示来源**
- [tools/p3_check.py:270-350](../../../../tools/p3_check.py#L270-L350)

**章节来源**
- [tools/p3_check.py:270-350](../../../../tools/p3_check.py#L270-L350)

### 备份→清空→恢复：A3

A3 模拟典型数据灾难场景：

1. 停止 agent，等待 overview 中 edge.online=false。
2. 调用 `cli_backup(["export", ...])` 生成 `p3-backup.zip`。
3. 在覆盖之前，先对 summary 做关键字段剔除（删除 alarms、edge），得到标准化 overview。
4. 停止 server。
5. 把 db、wal、shm、rules.json 移出真实目录到一个 removed 子目录。
6. 调用 `cli_backup(["import", ...])` 从 zip 恢复。
7. 重启 server。
8. 重新取 normalized_overview，对比前后是否相等。
9. 恢复耗时必须 ≤ 600 秒。

备份入口通过 `subprocess.run` 调用 `server/backup.py`，并将标准输出按 UTF-8 解码后取最后一行 JSON。

```mermaid
stateDiagram-v2
    [*] --> Running
    Running --> StoppingAgent : "停止 Agent"
    StoppingAgent --> OnlineFalse : "wait_api(edge.online=false)"
    OnlineFalse --> Exporting : "backup export"
    Exporting --> StoppingServer : "停止 Server"
    StoppingServer --> RemovingData : "移动 db/rule 文件"
    RemovingData --> Restoring : "backup import"
    Restoring --> RestartServer : "重启 Server"
    RestartServer --> Comparing : "比较标准化 overview"
    Comparing --> Passing : "相等且≤600s"
    RestartServer --> Failing : "不等或超时"
    Passing --> [*]
    Failing --> [*]
```

**图示来源**
- [tools/p3_check.py:310-345](../../../../tools/p3_check.py#L310-L345)

**章节来源**
- [tools/p3_check.py:310-345](../../../../tools/p3_check.py#L310-L345)

### 崩溃恢复：A6

A6 不直接在主脚本中模拟 kill，而是调用外部验收辅助脚本：

```bash
python tools/p3_crash_recovery.py --output 证据/crash-recovery.json
```

主脚本会：

- 捕获标准输出写入 `crash-recovery.log`。
- 如果 `crash-recovery.json` 存在，解析其 status/history.passed。
- 仅当外部脚本返回值 0、status="PASS"、history.passed 为真时，A6 才 PASS。

注意：这里引用的是外部脚本文件，但本文件只负责调用和判读结果。

**章节来源**
- [tools/p3_check.py:345-355](../../../../tools/p3_check.py#L345-L355)

### 浏览器侧 Token 认证：A9

`run_auth_browser` 通过环境变量 `ELECTRON_DISABLE_SECURITY_WARNINGS=true` 启动 Electron，并传入：

| 顺序参数 | 值 | 用途 |
|---|---|---|
| `--` 之后第一个 | server base URL | 浏览器页面地址 |
| 第二个 | 证据目录路径 | 截图、日志写出 |
| 第三个 | admin Token | live 页令牌 |
| 第四个 | guest Token | 权限越权测试 |

`p3_browser_check.cjs` 在浏览器中：

1. 加载 `/?source=live`。
2. 等待 token 面板可见。
3. 填写 admin token 并提交。
4. 等待 `window.__live.connected` 且存在 `envTs`。
5. 检查 admin 的连接态、edgeOnline、面板隐藏、localStorage 存储。
6. 用 guest token GET `/api/overview`，预期 200；POST `/api/cmd`，预期 403。
7. 截图保存 `live-token-admin.png`。
8. 切换 guest token 后再次连接。
9. 尝试 `window.__live.toggle('fans')`，预期 rejected。
10. 清除 localStorage 中的 gh_live_token，移除窗口 token。
11. 重新加载主页，验证演示模式状态。

最终提取首行 `P3_BROWSER_RESULT <json>`，解析为字典。如果 electron 子进程返回码非零或未找到该结果，则抛错。

```mermaid
sequenceDiagram
    participant P3 as "p3_check.run_auth_browser"
    participant Electron as "electron.exe"
    participant CJS as "p3_browser_check.cjs"
    participant Page as "浏览器页面"
    participant Server as "server.app"

    P3->>Electron: subprocess(electron, cjs, base, evidence, ADMIN, GUEST)
    Electron->>CJS: 启动 Node 入口
    CJS->>Page: loadURL(base + '/?source=live')
    Page->>CJS: token 面板 visible
    CJS->>Page: 输入 admin token 并 submit
    Page->>Server: fetch('/api/...') with admin token
    CJS->>Page: 检查 __live.connected, envTs
    CJS->>Page: guest GET /api/overview → 200
    CJS->>Page: guest POST /api/cmd → 403
    CJS->>Page: capturePage() → live-token-admin.png
    CJS->>Page: setToken(guest)
    CJS->>Page: toggle('fans') → rejected
    CJS->>Page: clear localStorage, load /
    CJS-->>P3: stdout 打印 P3_BROWSER_RESULT json
    P3-->>P3: 解析 JSON 并评估 A9
```

**图示来源**
- [tools/p3_check.py:120-135](../../../../tools/p3_check.py#L120-L135)
- [tools/p3_browser_check.cjs:1-70](../../../../tools/p3_browser_check.cjs#L1-L70)

**章节来源**
- [tools/p3_check.py:120-135](../../../../tools/p3_check.py#L120-L135)
- [tools/p3_browser_check.cjs:1-70](../../../../tools/p3_browser_check.cjs#L1-L70)

### 主流程异常处理与收尾

`main()` 使用三层 `try/except/finally` 管理资源：

- `try` 中创建临时目录、sink、端口、Runner、Watcher，依次执行各阶段。
- `except Exception` 会统一记录为一条 FAIL 条目，并把异常文本写入 `exception.txt`。
- `finally` 中依次关闭 watcher、runner、sink、临时目录。
- 完成后把 `RESULTS` 汇总成 JSON，写入 `p3-results.json`。
- 统计 PASS 与 FAIL 数量，有任一 FAIL 则返回 1，否则返回 0。

```mermaid
flowchart TD
    TryStart["try 块开始"] --> Prepare["准备临时目录、证据、端口、Runner"]
    Prepare --> RunTests["运行 A1..A9"]
    RunTests --> Success{"全部断言 PASS ?"}
    Success -->|是| WriteSuccess["写入 p3-results.json"]
    Success -->|否| HandleException["except: exception.txt + FAIL"]
    WriteSuccess --> Finally["finally: 清理 watcher/runner/sink/temp"]
    HandleException --> Finally
    Finally --> ExitCode{"存在 FAIL ?"}
    ExitCode -->|是| Return1["return 1"]
    ExitCode -->|否| Return0["return 0"]
```

**图示来源**
- [tools/p3_check.py:136-199](../../../../tools/p3_check.py#L136-L199)
- [tools/p3_check.py:356-371](../../../../tools/p3_check.py#L356-L371)

**章节来源**
- [tools/p3_check.py:136-199](../../../../tools/p3_check.py#L136-L199)
- [tools/p3_check.py:356-371](../../../../tools/p3_check.py#L356-L371)

## 依赖关系分析

`p3_check.py` 的直接 Python 依赖包括：

- 标准库：argparse、hashlib、json、os、shutil、sqlite3、subprocess、sys、tempfile、threading、time、urllib.error、urllib.request、pathlib。
- 第三方：yaml。
- websockets 同步客户端：`websockets.sync.client.connect`。
- 继承模块：`p2_check.Runner`、`p2_check.WebhookSink`、`p2_check.free_port`、`p2_check.http`、`p2_check.record`、`p2_check.RESULTS`、`p2_check.wait_http`。
- 外部程序：node `tools/dev_broker.mjs`、Python `edge/agent.py`、`uvicorn server.app:app`、`server.backup.py`、Electron `p3_browser_check.cjs`、Python `tools/p3_crash_recovery.py`。

```mermaid
graph LR
    p3["p3_check.py"] --> py_stdlib["Python 标准库 + yaml + websockets"]
    p3 --> p2["p2_check.py<br/>Runner/WebhookSink/...]
    p3 --> node["dev_broker.mjs"]
    p3 --> python_services["agent.py / server.app / backup.py"]
    p3 --> electron["p3_browser_check.cjs"]
    p3 --> recovery["p3_crash_recovery.py"]
```

**图示来源**
- [tools/p3_check.py:1-23](../../../../tools/p3_check.py#L1-L23)
- [tools/p2_check.py:1-50](../../../../tools/p2_check.py#L1-L50)

**章节来源**
- [tools/p3_check.py:1-23](../../../../tools/p3_check.py#L1-L23)

## 性能与超时特性

| 行为 | 超时/时长 | 说明 |
|---|---:|---|
| WS 连接打开超时 | 10s | EdgeWatcher 的 ws_connect open_timeout |
| 单次 WS 接收 | 0.5s | recv(timeout=0.5)，超时继续循环 |
| HTTP 请求默认超时 | 8s | request/http 内部 urlopen timeout |
| 认证健康检查就绪 | 30s | wait_http_auth base+timeout |
| 整体 auth health 轮询失败前 | 30s | 实际外层调用为 35s |
| API 谓词轮询 | 30s | wait_api 默认值 |
| 首次 edge.online=true 等待 | 15s | initial overview 就绪 |
| edge 离线检测 | 40s | 停 agent 后的 overview 等待 |
| 心跳离线告警判定区间 | 36s | stopped_at + 36 |
| 心跳离线告警阈 | ≤35s | A1 判定 |
| 恢复告警发现窗口 | 8s | “边缘心跳已恢复”等待 |
| Electron 子进程 | 120s | run_auth_browser subprocess 超时 |
| 备份调用 | 120s | cli_backup subprocess 超时 |
| 崩溃恢复脚本 | 180s | crash-recovery 子进程 |
| A3 恢复总耗时 | ≤600s | 备份→清空→恢复超过 10 分钟即 FAIL |

这些超时分布在三类操作中：

1. 网络：HTTP、WS、Electron 子进程。
2. 业务轮询：overview、alarms、audit、rules reload。
3. 子系统生命：Agent 离线检测、Server 启动就绪。

**章节来源**
- [tools/p3_check.py:70-135](../../../../tools/p3_check.py#L70-L135)
- [tools/p3_check.py:136-235](../../../../tools/p3_check.py#L136-L235)
- [tools/p3_check.py:310-371](../../../../tools/p3_check.py#L310-L371)

## 命令与输出产物

### 命令行参数

| 参数 | 默认值 | 作用 |
|---|---|---|
| `--evidence` | `智能系统-演示/阶段包/证据-P3` | 证据目录，若不存在会自动创建 |

没有其他必需参数，也不提供 `--base`、`--host`、`--port`、`--site` 等 P2 常用入口，因为 P3 默认自行管理 broker/agent/server。

**章节来源**
- [tools/p3_check.py:156-162](../../../../tools/p3_check.py#L156-L162)

### 输出产物

| 产物 | 路径相对证据目录 | 内容 |
|---|---|---|
| `p3-results.json` | `<证据>/p3-results.json` | 所有断言 `results` 列表及 `metrics`，如 A1_offline_s、A3_restore_s |
| `alarms-offline.json` | `<证据>/alarms-offline.json` | A1 判断前拉取的 `/api/alarms?limit=500`，indent=2 |
| `exception.txt` | `<证据>/exception.txt` | 主 try 块中抛出的异常文本 |
| `browser-auth.log` | `<证据>/browser-auth.log` | Electron+p3_browser_check.cjs 的标准输出 |
| `live-token-admin.png` | `<证据>/live-token-admin.png` | 仅由浏览器脚本写入 |
| `backup-overview-before.json` | `<证据>/backup-overview-before.json` | A3 备份前的标准化 overview |
| `backup-overview-after.json` | `<证据>/backup-overview-after.json` | A3 恢复后的标准化 overview |
| `crash-recovery.log` | `<证据>/crash-recovery.log` | p3_crash_recovery.py 标准输出 |
| `crash-recovery.json` | `<证据>/crash-recovery.json` | 崩溃恢复子测试的结果 JSON |
| `wecom-webhook.jsonl` | `<证据>/wecom-webhook.jsonl` | 继承自 WebhookSink，用于 Webhook 事件日志 |

`p3-results.json` 的结构包含：

```json
{
  "results": [
    {
      "code": "断言编号",
      "status": "PASS 或 FAIL",
      "detail": "人类可读信息或 JSON 详情"
    }
  ],
  "metrics": {
    "A1_offline_s": 可选数值,
    "A3_restore_s": 可选数值
  }
}
```

断言 `detail` 可能包含具体测量值，例如离线耗时、恢复耗时、WS 标记状态、浏览器结果 JSON 等。

**章节来源**
- [tools/p3_check.py:178-186](../../../../tools/p3_check.py#L178-L186)
- [tools/p3_check.py:356-371](../../../../tools/p3_check.py#L356-L371)
- [tools/p3_browser_check.cjs:35-70](../../../../tools/p3_browser_check.cjs#L35-L70)

## 断言、证据格式与非零返回约定

### 断言清单

| 断言编号 | 名称 | 核心断言 |
|---|---|---|
| A1 | 边缘心跳丢失告警 ≤35s | 停止 agent 后，“边缘心跳离线”告警出现于 ≤35 秒，且 EdgeWatcher 收到 online=false |
| A1b | 心跳恢复自动清除离线标记 | agent 恢复后 edge.online=true，WS 收到 online=true，且出现“边缘心跳已恢复” |
| A5 | 简版权限与登录 | guest 可读、guest 写 403、匿名 401、admin 登录 role=“admin”、admin 控制成功 |
| A2 | 非法配置拒绝且文件哈希不变 | `'{'` 报 4xx；schema 错误报 4xx；server YAML 哈希不变 |
| A2b | 合法配置落盘并 reload | 新阈值生效、reloaded=true；再导入原始配置仍成功 |
| A4 | 控制/规则/配置/登录审计可查 | audit actions 包含 cmd、rules.update、config.export、config.import、auth.login，且 who=“admin” |
| A4b | 规则热加载到达边缘 | Agent 日志中“规则已热加载”至少出现两次新增 |
| A3 | 备份→清空→恢复 ≤10 分钟 | overview 标准化后前后一致，恢复耗时 ≤600 秒 |
| A6 | kill -9 崩溃恢复 | 外部子进程返回 0，结果 status="PASS" 且 history.passed |
| A9 | live 令牌/guest/演示页浏览器回归 | admin 可连、guest 读 OK/写 403、guest 控制 rejected、演示页无 token 面板、无报错 |

### 断言状态与记录格式

每个断言使用 `record(code, status, detail)` 加入全局 `RESULTS`：

- code：断言编号 + 人类可读标题。
- status：必须是 "PASS" 或 "FAIL"。
- detail：字符串；浏览器、异常堆栈等较长内容也会作为字符串放入。

最终汇总：

```json
{
  "results": [
    {"code": "A1 ...", "status": "PASS", "detail": "..."},
    {"code": "A1b ...", "status": "FAIL", "detail": "..."}
  ],
  "metrics": {...}
}
```

### 失败示例

可能的 FAIL 描述包括：

| 情形 | 常见 detail 片段 |
|---|---|
| WS 初始快照缺失 | `"edge watcher failed to receive snapshot: events=0 error=..."` |
| 心跳离线告警超 35 秒或未出现 | `"alarm_s=None marker_s=3.12s ws_offline=False alarm=False"` |
| 恢复后没有“边缘心跳已恢复” | `"%.2fs recovery_alarm=False alarm_s=None ws_recovered=False"` |
| guest 写未被拒绝 | `"guest_read=True guest_write=False missing=True login=True admin=True"` |
| 配置导入未 reject | `"bad_json=False bad_schema=False hash_unchanged=True"` |
| 规则热加载未达到 edge | `"reloads=0"` |
| 备份恢复前后不一致 | `"%.2fs overview_equal=False backup_bytes=..."` |
| Electron 子进程无结果 | `"browser auth check failed; see browser-auth.log"` |

### 退出码约定

| 条件 | Python 返回值 | 说明 |
|---|---:|---|
| RESULTS 中存在任意 "FAIL" | 1 | 验收不完整或失败 |
| 无 "FAIL" | 0 | 全部 PASS |
| 主 try 抛出异常 | 1 | except 分支写入 exception.txt，仍走 finally 与返回逻辑 |
| 某个 subprocess returncode ≠ 0 | 相应断言 FAIL | 例如 Electron、backup、crash-recovery；脚本本身不一定立即抛出，但 A6/browser/A3 等会把失败转成 FAIL |

**章节来源**
- [tools/p3_check.py:200-371](../../../../tools/p3_check.py#L200-L371)

## 与其他阶段脚本的衔接

### 与 P2 的继承关系

`p3_check.py` 直接继承 `p2_check.Runner`，复用：

- `Runner.__init__` 的临时目录管理、log 写文件句柄。
- `Runner.start_broker`：node `tools/dev_broker.mjs`，配合环境变量 `MQTT_PORT`。
- `Runner.start_agent`：`edge/agent.py --config edge.yaml`。
- `Runner.stop/close`：terminate/kill 子进程并关闭日志句柄。
- `WebhookSink`：本地 ThreadingHTTPServer 接收 webhook，持久化 `wecom-webhook.jsonl`。
- `free_port`、`http`、`wait_http`、`record`、`RESULTS`：端口分配、HTTP、轮询、测试结果收集。

差异在于：

- P3 的 `P3Runner.prepare_configs` 额外注入认证 token、edge timeout 和隔离 rules.json。
- P3 的 `wait_http_auth` 使用 admin token 请求 `/api/health`，而非 P2 的匿名用户健康检查。
- P3 增加了 EdgeWatcher、权限、配置、备份恢复、浏览器、崩溃恢复等验收点。

### 与 P4/P5 的交接点

虽然 `p3_check.py` 中没有直接导入 P4、P5 脚本，但其断言和目标形成阶段性交接：

| 阶段 | 交接内容 |
|---|---|
| P2 | 已通过 P3 验证 broker/agent/server 基本链路、MQTT、webhook、基础控制，P4 可假定基础后端已运行 |
| P3 | 已验证认证、权限、心跳丢失、离线标记恢复、配置变更、规则热加载、备份恢复，P4/P5 可基于此进行视频、移动端、推送等扩展功能验收 |
| P4 | 主要关注视频接入、WHEP、HLS 等，通常复用已经过 P3 检验的 `/api/cmd`、`/api/overview`、`/api/audit` 能力 |
| P5 | 主要关注 PWA、移动端与推送；A9 已验证 live 令牌与 guest 权限，P5 可在相同认证机制下增加 manifest/sw/通知等验证 |

因此，可以把 P3 理解为：**P2 的可靠性与部署增强层**，同时为 P4/P5 的领域扩展提供经过鉴权和配置一致性检验的后端环境。

**章节来源**
- [tools/p3_check.py:13-23](../../../../tools/p3_check.py#L13-L23)
- [tools/p2_check.py:1-50](../../../../tools/p2_check.py#L1-L50)

## 排障指南

### websockets.connect 连接或收包异常

现象：

- `edge watcher failed to receive snapshot`
- EdgeWatcher.error 不为空
- WS `/ws?token=admin` 无法稳定收到 edge 事件

排查步骤：

1. 确认 Server 已成功启动并通过 `wait_http_auth`，即 admin Token 能拿到 `/api/health` db=ok。
2. 检查 WS 地址是否为 `http` 转为 `ws` 且路径为 `/ws?token=admin`。
3. 确认 Server 启用了 auth，且 admin/guest token 确实写入 server YAML。
4. 查看证据目录中的 server.log，确认 Uvicorn 无绑定端口失败、DB 初始化失败。
5. 如果 WS 连接上但无 edge 事件，说明上游 agent 可能未上线；A1 后续仍会因为 `ws_offline=False` 而 FAIL。

关键代码位置：

- WS 构造：`EdgeWatcher` 与 `main()` 中 `base.replace("http:", "ws:")`。
- 初次快照断言：`if not watcher.events or watcher.error`。
- WS 离线/恢复事件收集：`watcher.events`。

**章节来源**
- [tools/p3_check.py:90-119](../../../../tools/p3_check.py#L90-L119)
- [tools/p3_check.py:168-186](../../../../tools/p3_check.py#L168-L186)

### WS 认证 401

P3 使用的是 Bearer token，不是用户名密码登录页。`/ws?token=admin` 中的 token 值来自脚本常量 `ADMIN = "p3-admin-test-token"`。常见原因：

- Server 启动配置的 `auth.tokens` 未包含 admin/guest。
- `P3Runner.prepare_configs` 被自定义 runner 覆盖。
- 使用了非临时 Server 或手动配置了其他认证方式。

排查建议：

- 打印或检查临时 server YAML 中 `auth.enabled` 与 `auth.tokens`。
- 直接 curl 测试 `/api/auth/login`，body 为 `{token: p3-admin-test-token}`。
- 检查 server.log 中认证模块日志。

**章节来源**
- [tools/p3_check.py:11-13](../../../../tools/p3_check.py#L11-L13)
- [tools/p3_check.py:52-66](../../../../tools/p3_check.py#L52-L66)
- [tools/p3_check.py:235-260](../../../../tools/p3_check.py#L235-L260)

### 浏览器 Electron 进程无输出或无结果

现象：

- `browser-auth.log` 为空或不包含 `P3_BROWSER_RESULT`。
- 断言报告 `browser auth check failed; see browser-auth.log`。
- 或 Electron 窗口闪现后立即退出。

排查步骤：

1. 检查证据目录中的 `browser-auth.log`，确认是否有普通输出、错误输出或被重定向到标准输出的错误栈。
2. 确认路径 `智能系统-演示/node_modules/electron/dist/electron.exe` 是否存在。
3. 确认 `智能系统-演示/tools/p3_browser_check.cjs` 存在。
4. 确认浏览器页面能够访问 server 地址。
5. 检查页面控制台错误：`pageerror` 会被记录在 `errors` 中，并最终影响 A9。
6. 如果页面始终无法显示 token 面板，检查前端路由是否加载正确，特别是 `/?source=live` 与 `live-token-panel`。

关键逻辑：

- `run_auth_browser` 写入完整标准输出到 `browser-auth.log`。
- 只扫描第一行 `P3_BROWSER_RESULT`。
- `proc.returncode` 或 result 缺失都会抛错。
- p3_browser_check.cjs 在异常时打印 stack 并以 exit code 1 退出。

**章节来源**
- [tools/p3_check.py:120-135](../../../../tools/p3_check.py#L120-L135)
- [tools/p3_browser_check.cjs:1-70](../../../../tools/p3_browser_check.cjs#L1-L70)

### broker/server 端口冲突

现象：

- `broker 未启动`
- `wait_port` 一直等到超时。
- Uvicorn 报端口占用。

脚本自身做法：

- 使用 `free_port()` 分配 broker_port。
- 分配 server_port，并避免等于 broker_port。
- broker 启动后等待端口可用。
- server 绑定 127.0.0.1 和随机端口，不会固定为本机某个常见端口。

排查建议：

1. 不要手动设置冲突端口。
2. 如果是重复运行多个 p3_check 实例，建议使用不同证据目录，以减少旧进程残留风险。
3. 如果 broker 没有以子进程方式启动，而是外部 Broker，请改用 P2 的 `--base` 模式检查已有服务，不要让 P3 同时起新 broker。
4. Windows 下可使用进程列表确认 node、Python、uvicorn 是否残留。

**章节来源**
- [tools/p2_check.py:50-85](../../../../tools/p2_check.py#L50-L85)
- [tools/p2_check.py:250-285](../../../../tools/p2_check.py#L250-L285)
- [tools/p3_check.py:162-186](../../../../tools/p3_check.py#L162-L186)

### A1 心跳离线告警超过 35 秒

可能原因：

- edge_timeout_s 未被设置为 30。
- Server 尚未读到新的 thresholds。
- Agent 心跳间隔过长。
- 数据库写入滞后。
- broker/MQTT 队列积压导致 overview 延迟。

修复建议：

- 检查 `P3Runner.prepare_configs` 是否正常运行。
- 查看 `alarms-offline.json` 中离线告警时间与 Agent 停止时间的差距。
- 检查 WS 是否真的收到 offline 事件。
- 如果 edge_timeout_s 被其他地方覆盖，需回退到 P3Runner 默认行为。

**章节来源**
- [tools/p3_check.py:52-66](../../../../tools/p3_check.py#L52-L66)
- [tools/p3_check.py:200-235](../../../../tools/p3_check.py#L200-L235)

### A3 备份恢复失败

可能原因：

- `server/backup.py` 输出不符合预期，不是以纯 JSON 结尾的行。
- db-wal/shm 文件权限或路径不在 expected 列表。
- restore 后 Server 尚未重新加载数据。
- 标准化对比中发现额外字段，如 alarms、edge。
- 恢复耗时超过 600 秒。

修复建议：

- 查看证据目录 `backup-overview-before.json` 与 `backup-overview-after.json` 的差异。
- 直接运行 `python server/backup.py` 验证 export/import 行为。
- 确认 `cli_backup` 能正确解析最后一条 JSON 行。
- 若数据很大，600 秒上限可能被磁盘 IO 打满，优先检查 SSD 和备份文件大小。

**章节来源**
- [tools/p3_check.py:121-135](../../../../tools/p3_check.py#L121-L135)
- [tools/p3_check.py:310-345](../../../../tools/p3_check.py#L310-L345)

## 结论

`p3_check.py` 是一个面向可靠性、权限、配置一致性和部署鲁棒性的端到端验收脚本。它以 P2 的 Runner/WebhookSink 为基础，增加认证 Token 注入、edge_timeout_s、EdgeWatcher、配置导入导出、备份恢复、审计检查、崩溃恢复与 Electron 浏览器回归，覆盖了从后端服务到前端界面的完整闭环。

对于使用者而言，最重要的理解点是：

1. 它默认自建临时环境，适合自动化回归。
2. 所有断言状态都汇总到 `p3-results.json`，可通过解析 `status` 与 `metrics` 做集成验收。
3. 任何网络、Auth、Electron、Port 或服务进程问题都会表现为断言 FAIL，而不是静默跳过。
4. 它与 P2 共享基础服务模型，并为 P4/P5 的视频与移动端功能提供经过鉴权与配置验证的平台基础。