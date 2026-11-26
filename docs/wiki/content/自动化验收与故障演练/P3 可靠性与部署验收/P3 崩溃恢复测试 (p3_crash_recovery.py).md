# P3 崩溃恢复测试（p3_crash_recovery.py）

<cite>
**本文引用的文件**   
- [tools/p3_crash_recovery.py](../../../../tools/p3_crash_recovery.py)
- [server/backup.py](../../../../server/backup.py)
- [deploy/gh-edge.service](../../../../deploy/gh-edge.service)
- [server/app.py](../../../../server/app.py)
</cite>

## 目录

1. [文档定位与验收目标](#文档定位与验收目标)
2. [运行模式总览](#运行模式总览)
3. [脚本架构与控制流](#脚本架构与控制流)
4. [进程管理细节](#进程管理细节)
5. [关键检查函数](#关键检查函数)
6. [两种模式的执行流程](#两种模式的执行流程)
7. [断言与输出结构](#断言与输出结构)
8. [安全状态恢复](#安全状态恢复)
9. [与其他服务边界](#与其他服务边界)
10. [失败案例与诊断步骤](#失败案例与诊断步骤)
11. [性能与稳定性注意事项](#性能与稳定性注意事项)
12. [结论](#结论)

## 文档定位与验收目标

`p3_crash_recovery.py` 实现的是 **P3 A6 破坏性恢复演练**：主动终止边缘 agent 和 server，验证系统能否自动或受控地重启，并确认历史遥测连续性、设备安全态以及 MQTT 通信恢复。

它不是纯性能基准脚本。脚本的核心目标是回答以下工程问题：

| 类别 | 验收问题 |
| --- | --- |
| 模式选择 | 临时 managed 模式是否自动拉起 broker、edge、server；现场 managed 模式是否完全依赖 systemd/supervisor |
| 强制终止 | Windows 与 POSIX 上是否能可靠结束目标进程 |
| 进程存活判断 | PID 被回收后不会因旧句柄仍可打开而被误判为存活 |
| 健康回归 | `/api/health` 的数据库、MQTT 与健康标志恢复 |
| 历史连续 | crash-at 前后遥测时间戳连续，最大间隔不超过安全阈值 |
| 安全恢复 | `safe_mode` 出现后，配置的安全设备会进入关闭窗口 |
| 可观测性 | `crash-recovery.json` 中阶段、PID、日志路径、断言结果完整 |

脚本最终把全部断言收集到 `assertions` 列表，并把整体状态写为 PASS 或 FAIL。即使某个中间异常被捕获，也通过 `A6_setup_or_execution` 记录失败，而不会让错误“静默消失”。

**本节来源**
- [tools/p3_crash_recovery.py:1-25](../../../../tools/p3_crash_recovery.py#L1-L25)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

## 运行模式总览

脚本根据命令行参数自动区分两种运行模式：

| 模式 | 入口条件 | Broker | 配置文件 | 数据库 | 进程生命周期 |
| --- | --- | --- | --- | --- | --- |
| 临时 managed 模式 | 未传入 `--base --pid-server --pid-agent` | 自动启动 aedes | 自动生成 `edge.yaml`、`server.yaml` | 使用临时 SQLite 文件 | 脚本自己创建并销毁子进程 |
| 现场 managed 模式 | 同时传入 `--base --pid-server --pid-agent` | 要求端口可达 | 不重写服务配置 | 读取部署现有数据 | 脚本只负责强杀，不拉起新进程 |

参数约束包括：

- `--base` 必须是 `http://...` 或 `https://...` 的有效地址。
- `--broker-port` 必须在 1–65535 之间。
- `--pid-server` 和 `--pid-agent` 必须大于等于 0，且不能相等。
- `--restart-timeout` 必须大于 0。
- 若提供了任一现场模式参数，则必须三个同时提供。
- 默认输出报告到 `智能系统-演示/阶段包/证据-P3/crash-recovery.json`。

```mermaid
flowchart TD
    Start["解析参数"] --> CheckBase["是否存在 --base / --pid-server / --pid-agent"]
    CheckBase -->|全部存在| Onsite["进入现场 managed 模式"]
    CheckBase -->|都不存在| Managed["进入临时 managed 模式"]
    Managed --> PrepManaged["分配临时端口<br/>生成 edge.yaml / server.yaml<br/>创建临时 SQLite"]
    PrepManaged --> StartBroker["启动临时 aedes broker"]
    StartBroker --> StartServer["启动 uvicorn server"]
    StartServer --> StartAgent["启动 edge agent"]
    Onsite --> ValidatePids["校验服务地址、broker 端口、两个 PID"]
    ValidatePids --> KillBoth["强杀 server 与 agent"]
    StartAgent --> BothPaths["进入相同断言链路"]
    KillBoth --> WaitSupervisor["等待 supervisor 完成重启"]
    WaitSupervisor --> BothPaths
    BothPaths --> WriteReport["写入 crash-recovery.json"]
```

**图示来源**
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

**本节来源**
- [tools/p3_crash_recovery.py:338-400](../../../../tools/p3_crash_recovery.py#L338-L400)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

## 脚本架构与控制流

`p3_crash_recovery.py` 的结构可以划分为四层：

| 层次 | 职责 | 主要元素 |
| --- | --- | --- |
| 网络与工具层 | HTTP 请求、端口探测、时间戳解析、日志输出 | `http`、`wait_http`、`wait_port`、`parse_ts` |
| 进程层 | 强杀、存活判断、等待退出、日志尾读 | `hard_kill`、`pid_alive`、`wait_pid_gone`、`Runner.log_tails` |
| 模式编排层 | 初始化上下文、执行断言、汇总报告 | `main`、`assertion`、`write_report` |
| 临时环境层 | managed 模式下准备 broker、server、agent 和夹具 | `Runner`、`seed_history`、`get_history`、`continuity` |

核心控制流如下：

```mermaid
flowchart TD
    Entry["main()"] --> Parse["parse_args()"]
    Parse --> Mode{"managed 还是 onsite"}
    Mode -->|managed| InitTemp["Runner 准备配置与临时数据"]
    InitTemp --> Launch["启动 broker/server/agent"]
    Launch --> PreCrash["读取 overview、写入 before 历史、强制打开 pad/fert"]
    Mode -->|onsite| Validate["校验 base、broker 端口、PID"]
    Validate --> PreCrash
    PreCrash --> Kill["hard_kill(server), hard_kill(agent)"]
    Kill --> CrashCheck["wait_pid_gone"]
    CrashCheck --> Route{"managed 自启 or onsite supervisor 接管"}
    Route -->|managed| SelfRestart["重启 agent 与 server"]
    Route -->|onsite| SupervisorWait["等待系统服务恢复"]
    SelfRestart --> Recover["wait_recovered / health_ok"]
    SupervisorWait --> Recover
    Recover --> Assertions["历史连续性 + 安全态 + broker 可用性"]
    Assertions --> Report["写入 crash-recovery.json"]
```

**图示来源**
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

**本节来源**
- [tools/p3_crash_recovery.py:201-337](../../../../tools/p3_crash_recovery.py#L201-L337)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

## 进程管理细节

### 强制终止：`hard_kill`

`hard_kill(pid)` 的职责是进行不可忽略的强杀，以便模拟硬故障而非优雅关闭。

| 平台 | 行为 |
| --- | --- |
| Windows | 调用 `taskkill /F /T /PID pid`，同时杀死父进程及其子进程树。返回值非零时会抛出 `RuntimeError`。 |
| POSIX | 直接对 PID 发送 `SIGKILL`。 |

保护策略包括：

- PID ≤ 1 时拒绝操作。
- 阻止向当前进程自身发送 `SIGKILL`。
- Windows 上设置 15 秒超时，避免 `taskkill` 永久阻塞。

**本节来源**
- [tools/p3_crash_recovery.py:115-138](../../../../tools/p3_crash_recovery.py#L115-L138)

### 进程存活检测：`pid_alive`

Windows 上的进程存在判断是该脚本的关键健壮性点。仅调用 `OpenProcess` 不够，因为进程已退出但内核句柄尚未释放时，该调用仍可能成功。

因此 Windows 分支采用以下判断顺序：

```mermaid
flowchart TD
    Start(["pid_alive(pid)"]) --> CheckZero["pid > 0 ?"]
    CheckZero -->|否| False["返回 False"]
    CheckZero -->|是| IsWin{"Windows ?"}
    IsWin -->|否| Posix["POSIX: os.kill(pid, 0)"]
    Posix --> PAlive["存在或权限不足 → True"]
    PAlive --> End(["结束"])
    IsWin -->|是| OpenHandle["OpenProcess 查询进程"]
    OpenHandle --> HandleOK{"句柄有效？"}
    HandleOK -->|否| CheckErr["GetLastError == ERROR_ACCESS_DENIED ?"]
    CheckErr -->|是| PAlive
    CheckErr -->|否| ExitCodeCall["GetExitCodeProcess"]
    HandleOK -->|是| ExitCodeCall
    ExitCodeCall --> StillActive{"exit_code == STILL_ACTIVE(259) ?"}
    StillActive -->|是| Alive["进程被认为还在运行"]
    StillActive -->|否| Gone["进程已退出"]
    Alive --> End
    Gone --> End
```

**图示来源**
- [tools/p3_crash_recovery.py:140-181](../../../../tools/p3_crash_recovery.py#L140-L181)

POSIX 分支简化为：

- `os.kill(pid, 0)` 成功表示进程存在。
- `ProcessLookupError` 表示进程不存在。
- `PermissionError` 表示有权访问但不允许检测，视作进程仍在。
- 其他 `OSError` 视作不可用，保守判定为不存在。

**本节来源**
- [tools/p3_crash_recovery.py:140-181](../../../../tools/p3_crash_recovery.py#L140-L181)

### 等待退出：`wait_pid_gone`

`wait_pid_gone` 每 100 毫秒调用一次 `pid_alive`，直到指定超时结束。只要最后一次检测进程已不在，就认为清理成功。这个函数为 `A6_hard_kill` 提供依据。

**本节来源**
- [tools/p3_crash_recovery.py:183-187](../../../../tools/p3_crash_recovery.py#L183-L187)

## 关键检查函数

### 端口等待：`wait_port`

从连接建立开始轮询，每 100 毫秒尝试连接一次，默认最多等待 20 秒。用于检查 broker 是否已在监听 TCP 端口。

**本节来源**
- [tools/p3_crash_recovery.py:33-41](../../../../tools/p3_crash_recovery.py#L33-L41)

### HTTP 重试模型：`wait_http`

`wait_http(base, path, predicate, timeout=40, interval=0.25)` 是脚本中最核心的等待循环之一。其模型如下：

| 项目 | 行为 |
| --- | --- |
| 总超时 | `timeout`，默认 40 秒 |
| 重试间隔 | 0.25 秒 |
| 单次超时 | `http()` 内置 3 秒请求超时 |
| 异常处理 | 捕获所有异常，保存最近响应或错误信息 |
| 终止条件 | `predicate(last_value)` 返回真 |
| 失败语义 | 循环结束后抛出带 `path` 和 `last` 的 `RuntimeError` |

这使其成为“健康等待”“overview 等待”“设备安全等待”的共同基础。

```mermaid
flowchart TD
    Entry["wait_http(path, predicate)"] --> Loop{"未超过 timeout"}
    Loop --> TryHttp["调用 http(path, timeout=3)"]
    TryHttp --> TryOk{"predicate(last) 为真？"}
    TryOk -->|是| Return["返回 last"]
    TryOk -->|否| Sleep["sleep(interval)"]
    TryHttp -->|异常| SaveErr["记录最后错误信息"]
    SaveErr --> Sleep
    Sleep --> Loop
    Loop -->|超时| Raise["抛出 wait_http timeout"]
```

**图示来源**
- [tools/p3_crash_recovery.py:50-66](../../../../tools/p3_crash_recovery.py#L50-L66)

**本节来源**
- [tools/p3_crash_recovery.py:50-66](../../../../tools/p3_crash_recovery.py#L50-L66)

### 健康检查：`health_ok`

健康 API 必须满足以下条件：

- 返回值为字典。
- `ok` 为 `True`。
- `db` 为 `"ok"`。
- `mqtt` 为 `"up"`。

这意味着健康检查同时覆盖服务器进程、SQLite 数据库状态和 MQTT 代理连通性。

**本节来源**
- [tools/p3_crash_recovery.py:68-70](../../../../tools/p3_crash_recovery.py#L68-L70)

### 时间戳解析：`parse_ts`

`parse_ts` 需要兼容真实 IoT 时间戳中的多种形式：

- ISO 字符串。
- 以 `Z` 结尾的 UTC 时间。
- 含 `+offset` 的时间。
- 本地时区时间。

解析规则是：

1. 去除空值和两端空白。
2. 将末尾 `Z` 替换为 `+00:00`。
3. 使用 ISO 解析。
4. 若结果带时区，转换为本地时区后再去掉时区信息，变成“无时区的本地时间对象”。

该设计使跨时区历史比对不再依赖调用方的本地时区一致性。

**本节来源**
- [tools/p3_crash_recovery.py:72-85](../../../../tools/p3_crash_recovery.py#L72-L85)

## 两种模式的执行流程

### 临时 managed 模式流程

managed 模式由脚本全权负责临时环境：

1. 创建临时目录。
2. 分配互不相同的 broker 端口和 server 端口。
3. 构造 `edge.yaml`，指向本地 broker、临时 `edge_buffer.db`、临时 `rules.json`。
4. 构造 `server.yaml`，设置临时站点、预期设备和 auth tokens 为空字典。
5. 启动 node broker。
6. 启动 uvicorn server，传入 `P2_CONFIG`、`P2_DB_PATH`、`P2_RULES_PATH`。
7. 启动 edge agent，传入 `--config edge.yaml`。
8. 插入 240 秒分钟级历史数据，避免等待数分钟才产生历史点。
9. 强制打开 `pad` 和 `fert`，然后记录 crash-at 前的历史。
10. 强杀两者。
11. 手动先启 agent，再启 server，形成新的 PID。
12. 等待 recovered overview 中的 `envTs` 前进。

```mermaid
sequenceDiagram
    participant Script as "p3_crash_recovery"
    participant Runner as "Runner"
    participant Broker as "aedes broker"
    participant Server as "uvicorn server"
    participant Agent as "edge agent"
    
    Script->>Runner: 创建临时配置与数据库
    Runner->>Broker: 启动 broker
    Runner->>Server: 启动 server
    Runner->>Agent: 启动 agent
    Script->>Script: seed_history(插入历史)
    Script->>Server: 强制打开 pad/fert
    Script->>Server: 强杀 server
    Script->>Agent: 强杀 agent
    Script->>Agent: 重启 agent
    Script->>Server: 重启 server
    Server-->>Script: /api/health 恢复
    Script->>Script: 等待 envTs 变化
```

**图示来源**
- [tools/p3_crash_recovery.py:223-266](../../../../tools/p3_crash_recovery.py#L223-L266)
- [tools/p3_crash_recovery.py:420-470](../../../../tools/p3_crash_recovery.py#L420-L470)

**本节来源**
- [tools/p3_crash_recovery.py:223-337](../../../../tools/p3_crash_recovery.py#L223-L337)
- [tools/p3_crash_recovery.py:401-470](../../../../tools/p3_crash_recovery.py#L401-L470)

### 现场 managed 模式流程

现场模式假设生产环境中已由 systemd 管理服务，脚本不得伪造启动命令。

前置校验包含：

- `--base` 必须是合法 URL。
- broker 端口必须可连接。
- 两个 PID 必须存在或有权访问。
- 两个 PID 不得相同。

主流程：

1. 校验健康 API。
2. 强制打开 `pad`、`fert`。
3. 读取 crash-at 前 1 小时历史。
4. 强杀 server 与 agent。
5. 等待 systemd 或其他 supervisor 拉起服务。
6. 等待 `/api/health` 中 MQTT 恢复。
7. 等待 `/api/overview` 的 `envTs` 更新。

此模式下，`report["pids_after"]` 明确标记“由现场 supervisor 管理”，不包含虚假的新 PID。

**本节来源**
- [tools/p3_crash_recovery.py:401-494](../../../../tools/p3_crash_recovery.py#L401-L494)

## 断言与输出结构

脚本的断言统一通过内部辅助函数注册，每个断言都有：

| 字段 | 含义 |
| --- | --- |
| `code` | 断言代码，例如 `A6_precondition_devices_on`、`A6_history_continuity_le_120s` |
| `status` | `PASS` 或 `FAIL` |
| `detail` | 具体数值、窗口起止时间、历史点数、设备状态等 |
| `processes` | managed 模式下的新旧 PID |
| `history` | 历史连续性检查详情 |
| `devices_before` | crash 前设备状态 |
| `devices_after` | crash 后安全设备状态 |
| `kill` | 每次 `hard_kill` 的结果或失败原因 |

根结构包含：

- `schema`: 固定为 `p3-crash-recovery-v1`。
- `started_at`、`finished_at`：ISO 时间。
- `mode`：`managed` 或 `onsite`。
- `site`：站点 ID。
- `assertions`：所有阶段性断言。
- `notes`：说明脚本不负责生产服务管理。
- 各模式可选字段，如 `managed`、`history_seed`、`broker_port`、`base` 等。

JSON 输出使用原子写入方式：先写入 `.tmp`，`fsync`，再 `os.replace`，减少部分写入风险。

```mermaid
erDiagram
  CRASH_REPORT {
    string schema
    datetime started_at
    string mode
    string site
    object managed
    array assertions
    array notes
    object history
    object devices_before
    object devices_after
  }

  ASSERTION {
    string code
    string status
    object detail
  }

  CRASH_REPORT ||--o{ ASSERTION : contains
```

**图示来源**
- [tools/p3_crash_recovery.py:309-337](../../../../tools/p3_crash_recovery.py#L309-L337)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

**本节来源**
- [tools/p3_crash_recovery.py:309-337](../../../../tools/p3_crash_recovery.py#L309-L337)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

## 安全状态恢复

安全态恢复是本脚本最重要的业务断言之一。managed 模式中额外检查 `recovered.get("safeMode") is True`，并要求该值出现在受控重启窗口内。

配置层面相关项：

| 配置项 | 作用 |
| --- | --- |
| `agent.restart_safe_hold_s` | 控制安全重启保持时间，脚本中设为 15 秒 |
| `edge.restart_safe_devices` | 定义应进入安全关闭窗口的设备，脚本指定了 `pad`、`fert` |
| `edge.config.agent.publish_interval_s` | 缩短心跳周期，加快遥测恢复观测 |

脚本的安全检查流程：

1. 在 crash 前强制打开 `pad`、`fert`。
2. crash 并恢复。
3. 等待 overview 显示这些设备均处于关闭状态。
4. 分别记录 `A6_pad_off` 和 `A6_fert_off` 断言结果。

```mermaid
stateDiagram-v2
    [*] --> Normal
    Normal --> ForcedOn : "pad,fert 强制 on"
    ForcedOn --> Crash : "强杀 server/agent"
    Crash --> Restoring : "systemd 或 Runner 重启"
    Restoring --> SafeWindow : "safe_mode 生效"
    SafeWindow --> DevicesOff : "pad,fert 关闭"
    DevicesOff --> Complete
```

**图示来源**
- [tools/p3_crash_recovery.py:243-266](../../../../tools/p3_crash_recovery.py#L243-L266)
- [tools/p3_crash_recovery.py:338-337](../../../../tools/p3_crash_recovery.py#L338-L337)
- [tools/p3_crash_recovery.py:442-509](../../../../tools/p3_crash_recovery.py#L442-L509)

**本节来源**
- [tools/p3_crash_recovery.py:223-266](../../../../tools/p3_crash_recovery.py#L223-L266)
- [tools/p3_crash_recovery.py:442-509](../../../../tools/p3_crash_recovery.py#L442-L509)

## 与其他服务边界

### 与备份服务的边界

`p3_crash_recovery.py` 不直接调用备份模块，但二者共享相同的数据资产：SQLite 数据库、配置文件、遥测历史与安全边界。

| 项目 | p3_crash_recovery.py | backup.py |
| --- | --- | --- |
| 目的 | 验证崩溃后自动恢复和安全性 | 导出、校验、恢复归档 |
| 运行时影响 | 停止子进程、修改历史观察面 | 可在 server 停止时导入完整归档 |
| WAL/SHM 处理 | 通过正常 service 重启依赖 SQLite 原生机制 | 显式复制 `-wal`、`-shm` 文件并在失败回滚 |
| 数据校验 | 依赖 `/api/history` 与 `PRAGMA integrity_check` 间接体现 | 显式调用 `database_snapshot` 与完整性检查 |

备份脚本的 `restore` 会在替换数据库前先复制 WAL/SHM，并将损坏替换回放到工作目录中，便于审计。这与崩溃恢复中“历史必须保留”的目标一致：恢复脚本保证旧侧带文件不会被丢弃。

**本节来源**
- [server/backup.py:62-114](../../../../server/backup.py#L62-L114)
- [server/backup.py:158-207](../../../../server/backup.py#L158-L207)

### 与 systemd 部署约定的边界

`deploy/gh-edge.service` 定义了边缘 agent 的标准运行契约：

| 字段 | 约定 | 对崩溃恢复的影响 |
| --- | --- | --- |
| `Type=simple` | 主进程即 Python 进程 | 脚本通过 PID 直接监控 agent |
| `ExecStart=/opt/strawberry-greenhouse/venv/bin/python edge/agent.py --config edge/config.yaml` | 明确启动命令 | 脚本不在现场模式复用该命令 |
| `Restart=always` | 总是重启 | 脚本只需强杀，等待 systemd 恢复 |
| `RestartSec=3` | 延迟重启 | `wait_recovered` 超时需足够覆盖该延迟 |
| `KillMode=control-group` | 控制组停止 | 配合 `TimeoutStopSec=20` 避免僵尸进程 |
| `StandardOutput=journal` | 日志进入 journald | 脚本本身输出到 `*.log`，与系统日志分离 |

因此，“现场 managed 模式”的正确语义是：**脚本触发故障，service manager 承担 Restart。**

```mermaid
flowchart LR
    Test["p3_crash_recovery.py"] --> Kill["hard_kill agent/server"]
    Kill --> Systemd["systemd gh-edge.service"]
    Systemd --> Watch["StartLimitIntervalSec / StartLimitBurst"]
    Watch --> Delay["RestartSec=3"]
    Delay --> Run["python edge/agent.py"]
    Run --> Health["/api/health mqtt=up"]
    Health --> Assert["p3 脚本继续断言"]
```

**图示来源**
- [deploy/gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)

**本节来源**
- [deploy/gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)

## 失败案例与诊断步骤

### PID 无效或服务提前回收

**现象：**
- `wait_pid_gone` 很快返回。
- `A6_hard_kill` 通过，但后续健康检查超时。
- 现场模式下直接进入 `wait_recovered`。

**诊断建议：**

1. 检查 `report.kill.server` 与 `report.kill.agent`，确认是否为 `FAILED: ...`。
2. 在 Windows 上检查任务管理器是否仍有残留子进程。
3. 确认 PID 在强杀后确实退出，而不是被系统回收后被其它进程占用。
4. 如果是 systemd 场景，检查 `systemctl status gh-edge` 是否仍在多次重启中。
5. 延长 `--restart-timeout`，确认并非 systemd 重启节奏较慢。

### SQLite WAL 损坏

**现象：**
- `/api/health` 中 `db` 不为 `ok`。
- 或者 backup restore 无法写入/打开数据库。
- 崩溃后历史查询返回不完整或异常。

**诊断建议：**

1. 对现场数据库执行 `PRAGMA integrity_check`。
2. 检查 `-wal`、`-shm` 是否与主数据库匹配。
3. 停止服务后执行 backup.py 的 validate 或 restore 流程。
4. 如果 WAL 损坏，应从最近一次有效归档恢复数据库。
5. 在 managed 模式下，确认使用的是临时数据库；现场模式确认未误改 `P2_DB_PATH`。

**本节来源**
- [server/backup.py:62-73](../../../../server/backup.py#L62-L73)
- [server/backup.py:158-207](../../../../server/backup.py#L158-L207)

### agent 启动即退出

**现象：**
- managed 模式 `start_agent` 立即抛出 `RuntimeError`。
- 日志中能看到 agent 退出码。
- `runner.procs["agent"].poll()` 非 None。

**诊断建议：**

1. 查看临时目录下的 `agent.log`。
2. 检查生成的 `edge.yaml` 中 broker、`edge_buffer.db`、rules 路径是否可用。
3. 确认 `tools/dev_broker.mjs` 对应的 Node 环境可用。
4. 检查 `edge/agent.py` 所在 Python 环境与依赖。
5. 如果 agent 启动后快速退出，可能是规则加载失败或 broker 不可连。

**本节来源**
- [tools/p3_crash_recovery.py:243-250](../../../../tools/p3_crash_recovery.py#L243-L250)

### 健康 API 不恢复

**现象：**
- `wait_http("/api/health", ...)` 超时。
- `health_ok` 返回失败。

**诊断建议：**

1. 检查 `db` 是否为 `ok`。
2. 检查 `mqtt` 是否为 `up`。
3. 检查 broker 端口是否正在监听。
4. managed 模式检查 uvicorn 是否重新绑定端口。
5. 现场模式确认 `ADMIN_TOKEN` 未被意外启用造成鉴权失败。

**本节来源**
- [tools/p3_crash_recovery.py:68-70](../../../../tools/p3_crash_recovery.py#L68-L70)
- [server/app.py:171-221](../../../../server/app.py#L171-L221)

### 历史不连续

**现象：**
- `A6_history_continuity_le_120s` 失败。
- `max_gap_s` 大于 120 秒。
- old history not kept。

**诊断建议：**

1. 查看断言 detail 中的 `before_points`、`relevant_after_points`、`new_after_points`。
2. 检查 crash-at 前后 broker 和 agent 的连接恢复情况。
3. 检查 SQLite 是否丢失或重写到不同路径。
4. 检查 agent 上报间隔是否过长。
5. 如果是跨时区环境，确认客户端和服务端对时间解析一致。

**本节来源**
- [tools/p3_crash_recovery.py:268-308](../../../../tools/p3_crash_recovery.py#L268-L308)

## 性能与稳定性注意事项

### 超时模型

| 场景 | 默认超时 | 风险 |
| --- | --- | --- |
| 端口等待 | 20 秒 | Broker 启动慢时会误报 |
| HTTP 通用等待 | 40 秒 | 服务恢复慢时会进入下一个断言失败 |
| 健康恢复等待 | 40 秒 | system supervisor restart 慢时需要调高 `--restart-timeout` |
| 安全设备关闭等待 | 25 秒 | 规则链过慢可能导致 false alarm |
| 进程退出等待 | 12–15 秒 | `taskkill` 或进程树较大时需关注 OS 调度 |
| 子进程终止兜底 | 8+5 秒 | 非干净退出场景下仍可能占端口或句柄 |

### CPU 与 I/O 特征

- 健康检查使用 0.25 秒间隔轮询，CPU 占用很低。
- history 接口每次拉取 1 小时、步长 1 分钟的点，属于轻量回归测试负载。
- managed 模式的 `seed_history` 一次性插入 241 条记录，可显著缩短等待历史数据的演练时长。
- 临时模式使用 `tempfile.TemporaryDirectory`，应在成功或失败后清理；finally 块负责报告写入，但临时目录清理逻辑位于 runner 和 temporary 变量管理范围内。

### 并发与资源边界

- managed 模式禁止继承管理员令牌、访客令牌或 MQTT 环境变量，避免污染宿主部署。
- server 通过环境变量注入 `P2_CONFIG`、`P2_DB_PATH`、`P2_RULES_PATH`，确保不修改宿主配置。
- broker 使用 127.0.0.1 随机端口，避免端口冲突。

**本节来源**
- [tools/p3_crash_recovery.py:33-85](../../../../tools/p3_crash_recovery.py#L33-L85)
- [tools/p3_crash_recovery.py:223-337](../../../../tools/p3_crash_recovery.py#L223-L337)
- [tools/p3_crash_recovery.py:401-581](../../../../tools/p3_crash_recovery.py#L401-L581)

## 结论

`p3_crash_recovery.py` 实现了 P3 可靠性验收中最具破坏性的路径之一：不是简单测量指标，而是真正制造中断并验证系统与数据的自愈能力。

脚本的两个模式有清晰分工：

- **临时 managed 模式**适合开发和回归环境，自动搭建 broker、server、agent 和 SQLite，快速复现崩溃恢复。
- **现场 managed 模式**适合生产或预生产环境，脚本只负责施加故障和断言，把进程管理交给 systemd 或其他 supervisor。

核心断言覆盖了脚本应承诺的全部事项：

1. 目标进程被强制终止。
2. MQTT 服务恢复到 `up` 状态。
3. 历史数据在 crash-at 前后连续，最大间隔不大于 120 秒。
4. 安全设备在安全恢复窗口后进入关闭状态。
5. broker 端口和网络健康状态稳定。
6. `crash-recovery.json` 能够回溯阶段、日志位置、PID、时序和每个断言的细粒度结果。

验收时应将其视为 **破坏性恢复演练**，优先关注断言是否通过、WAL 是否完好、supervisor 是否正确接管，而不只是测量吞吐量或延时。若脚本频繁失败，应按“PID 检测 → 进程存活 → broker 状态 → 健康 API → 历史连续性 → 安全态”的顺序逐步排查。