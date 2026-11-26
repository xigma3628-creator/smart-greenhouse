# P3 长稳采样器 (p3_soak.py)

<cite>
**本文引用的文件**   
- [p3_soak.py](../../../../tools/p3_soak.py)
- [video_runtime.py](../../../../tools/video_runtime.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖分析](#依赖分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录](#附录)

## 简介
`p3_soak.py` 是 **P3 可靠性与部署阶段** 的“真实等待式”压力/长稳采样脚本。它的验收优先级远高于性能基准：它不会通过线程池或高并发调用 API，而是按 `--duration-hours` 真实等待、按 `--sample-seconds` 间隔轮询 HTTP 并维护 WebSocket 连接，同时采集本机内存和可选的服务器进程 RSS。

关键验收原则：
- **不伪造零值**：当 RSS、内存统计、HTTP 返回类型异常或告警轮询失败时，输出 `null`，而不是写死 `0`。
- **标准库优先**：HTTP、WebSocket 降级实现、JSON 落盘都只使用 Python 标准库；仅当已安装 `websockets` 时才尝试其同步客户端，未安装时退回脚本内置 RFC 6455 最小客户端。
- **本地限制明确**：只有本机且能识别 `server.app:app` uvicorn 进程时，才上报 `server_rss_mb`；远程服务或直接跳过进程发现时返回 `None`。

默认行为等价于“每 60 秒采样一次，真实运行 24 小时”，但可通过参数完全调整。默认输出到 `阶段包/证据-P3/soak-时间戳.json`，并生成同名 `.jsonl`。

**节来源**
- [p3_soak.py:1-20](../../../../tools/p3_soak.py#L1-L20)

## 项目结构
在仓库中，该脚本位于演示项目下工具的测试验证目录：

```mermaid
graph TB
    Demo["智能系统-演示"] --> Tools["tools/"]
    Tools --> Soak["tools/p3_soak.py"]
    Tools --> VideoRuntime["tools/video_runtime.py"]
    Demo --> Evidence["阶段包/证据-P3/"]
    Evidence --> SoakJson["soak-*.json"]
    Evidence --> SoakJsonl["soak-*.jsonl"]
    Evidence --> OtherLogs["pre-final-soak-24h.out / server.out 等"]
```

**图表来源**
- [p3_soak.py:23-27](../../../../tools/p3_soak.py#L23-L27)

脚本本身是一个单模块工具：没有独立的 package 入口，主要通过命令行参数组织启动流程，核心状态由 `Soak` 实例管理。

**节来源**
- [p3_soak.py:565-616](../../../../tools/p3_soak.py#L565-L616)
- [p3_soak.py:618-635](../../../../tools/p3_soak.py#L618-L635)

## 核心组件

### Soak 主对象
负责生命周期、指标维护、JSON/JSONL 落盘、中断处理与最终报告：

| 字段 | 含义 | 健壮性约定 |
|---|---|---|
| `ts` | 样本 UTC 时间 | `isoformat` 秒级精度 |
| `elapsed_s` | 真实启动后的经过时间 | 基于 `time.monotonic()` |
| `ws_disconnects` | 已建立连接后非计划关闭次数 | 不包括初始化失败 |
| `ws_connection_failures` | WebSocket 连接失败次数 | 握手或首次读取失败也会计数 |
| `ws_connections` | 累计连接数 | 含成功连接 + 后续重连 |
| `unhandled_alarms` | 未处理告警数量 | 轮询失败时为 `null` |
| `server_rss_mb` | 服务器进程 RSS（MB） | 远程服务或无法测量时为 `null` |
| `memory_total_mb / used_mb / available_mb / percent` | 本机内存 | 平台不可读时字段为 `null` |
| `overview_ok / alarms_ok` | HTTP 轮询结果 | 解析失败则记录错误但不让整次采样崩溃 |
| `env_ts / mqtt` | 从 `/api/overview` 透传的环境键 | 可能不存在，不影响采样 |
| `http_errors / last_http_error` | 最近一次 HTTP 错误信息 | 保留诊断字符串 |

**节来源**
- [p3_soak.py:257-344](../../../../tools/p3_soak.py#L257-L344)
- [p3_soak.py:470-564](../../../../tools/p3_soak.py#L470-L564)

### 参数解析器
支持以下关键参数：

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---:|---|
| `--base` | 字符串 | `http://127.0.0.1:8080` | 服务端基础 URL；WS 自动映射到同 host 的 `/ws` |
| `--duration-hours` | 浮点数 | `24.0` | 真实运行时长，单位小时 |
| `--sample-seconds` | 浮点数 | `60.0` | 采样间隔秒数 |
| `--output` | 路径 | `阶段包/证据-P3/soak-时间戳.json` | JSON 报告；自动生成同名 `.jsonl` |
| `--token` | 字符串 | `ADMIN_TOKEN` 或 `GUEST_TOKEN` | 用于 HTTP `Authorization: Bearer` 与 WS 握手 |
| `--server-pid` | 整数 | `0` | 指定 PID 跳过进程匹配；负数会被拒绝 |
| `--http-timeout` | 浮点数 | `5.0` | `/api/overview`、`/api/alarms` 单次超时 |

校验规则：
- `--duration-hours`、`--sample-seconds`、`--http-timeout` 必须为正有限数。
- `--server-pid` 必须大于等于 0。
- `--base` 不是有效 `http(s)` URL 时抛出参数错误。

**节来源**
- [p3_soak.py:565-616](../../../../tools/p3_soak.py#L565-L616)

## 架构总览

```mermaid
sequenceDiagram
    participant User as "用户"
    participant Soak as "Soak 主循环"
    participant Http as "HTTP 标准库"
    participant Jsonl as ".jsonl 落盘"
    participant Json as ".json 报告"
    participant WsClient as "WS 客户端"
    participant ServerApi as "server.app:app"

    User->>Soak: 运行脚本
    Soak->>WsClient: 发起 WS 连接
    Note over WsClient,ServerApi: websockets.sync.client.connect<br/>或 RawWebSocket 最小实现
    loop 真实等待
        Soak->>Http: GET /api/overview
        Http-->>Soak: overview 或错误
        Soak->>Http: GET /api/alarms?limit=500
        Http-->>Soak: 告警列表或错误
        Soak->>Soak: 采样本机内存与可选 RSS
        Soak->>Jsonl: 追加一行 JSONL
        Soak->>Json: 原子更新 .json
        Soak->>User: 打印 sample elapsed ws_disconnects unhandled rss_mb
    end
```

**图表来源**
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)
- [p3_soak.py:257-344](../../../../tools/p3_soak.py#L257-L344)

## 详细组件分析

### HTTP 轮询与指标积累

`poll_http` 每次采样至少做两个请求：
1. `/api/overview`：获取环境摘要、MQTT 状态、`envTs` 等。
2. `/api/alarms?limit=500`：获取最近 500 条告警，供未处理告警统计。

关键设计：
- `overview_ok` 和 `alarms_ok` 分别表示两个端点是否成功返回合法数据结构。
- 异常不会打断整个样本，而是累加 `http_errors` 并保存 `last_http_error`。
- `unhandled_alarms` 在告警轮询失败时为 `null`；否则根据保守规则判断。

```mermaid
flowchart TD
    Start(["开始一次 HTTP 轮询"]) --> Overview["GET /api/overview"]
    Overview --> OverviewOk{"返回值是字典？"}
    OverviewOk -->|是| Alarms["GET /api/alarms?limit=500"]
    OverviewOk -->|否| IncHttpErr["http_errors += 1<br/>保存 last_http_error"]
    IncHttpErr --> Alarms
    Alarms --> AlarmsOk{"返回值是列表？"}
    AlarmsOk -->|是| CheckUnhandled["过滤未处理告警"]
    AlarmsOk -->|否| IncHttpErr2["http_errors += 1<br/>保存 last_http_error"]
    CheckUnhandled --> Return["返回 overview_ok, alarms_ok"]
    IncHttpErr2 --> Return
```

**图表来源**
- [p3_soak.py:304-344](../../../../tools/p3_soak.py#L304-L344)

#### 未处理告警判断
逻辑如下：
1. 如果存在明确的终态字段，如 `resolved=True`、`acked=True`、`handled=True`，则认为已处理。
2. 如果 `active=False`，认为不再活跃，不计入未处理。
3. 如果 `status` 为 `resolved/closed/acked/cleared` 等常见终态，忽略。
4. 其余情况下，若级别为 `err/warn/error/warning`，保守计入“未处理”。

此设计确保：**API 中没有这些显式字段时，不会把未知告警当成“已成功处理”**。

**节来源**
- [p3_soak.py:346-360](../../../../tools/p3_soak.py#L346-L360)
- [p3_soak.py:486-505](../../../../tools/p3_soak.py#L486-L505)

### WebSocket 客户端选择与重连策略

脚本对 WebSocket 客户端采用两层策略：

```mermaid
flowchart TD
    Enter(["WS 客户端创建"]) --> PackageCheck{"已安装<br/>websockets.sync.client.connect？"}
    PackageCheck -->|是| PackageWs["package_connect()<br/>websockets 同步客户端"]
    PackageCheck -->|否| RawWs["RawWebSocket<br/>标准库 RFC 6455 最小实现"]
    PackageWs --> Connected{"连接成功？"}
    RawWs --> Connected
    Connected -->|是| Run["轮询 recv(timeout=1.0)"]
    Connected -->|否| FailCount["ws_connection_failures += 1"]
    FailCount --> Backoff["指数退避，最大 30 秒"]
    Run --> CloseOrExit{"stop 事件设置？"}
    CloseOrExit -->|否| ParseMessage["尝试解析 JSON"]
    ParseMessage --> UpdateStats["ws_messages / ws_last_message / ws_last_type"]
    UpdateStats --> Run
    CloseOrExit -->|是| Done(["退出"])
```

**图表来源**
- [p3_soak.py:230-255](../../../../tools/p3_soak.py#L230-L255)
- [p3_soak.py:362-400](../../../../tools/p3_soak.py#L362-L400)
- [p3_soak.py:201-255](../../../../tools/p3_soak.py#L201-L255)

重要区别：
- `ws_connection_failures` 记录连接阶段失败。
- `ws_disconnects` 只在连接成功建立后，非 `stop` 触发地断开时增加。
- 回退策略默认初始间隔 `1.0` 秒，失败后最多倍增到 `30.0` 秒。

#### Websockets 同步客户端
当 `websockets.sync.client.connect` 可用时：
- 设置 `open_timeout=10`、`close_timeout=2`、`ping_interval=20`、`max_size=4MB`。
- 尝试 `additional_headers`，如果旧版不支持再改用 `extra_headers`。
- 复用同一 socket 实例，周期性心跳和 ping/pong 由第三方库负责。

**节来源**
- [p3_soak.py:230-255](../../../../tools/p3_soak.py#L230-L255)

#### RawWebSocket 标准库最小实现
当未安装 `websockets` 时，脚本提供 RFC 6455 的最小实现：
- 握手：构造 `Upgrade`、`Connection`、`Sec-WebSocket-Key`、`Sec-WebSocket-Version: 13`。
- Accept 校验：用 SHA-1 计算 `key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"`。
- 掩码与解掩：发送帧始终使用随机 4 字节 mask；接收时检查 `masked` 位并异或 payload。
- 分片：支持 `text/binary`、`continuation`，丢弃 ping/pong 帧但回复 pong。
- 关闭：收到 close frame 抛错；主动发送关闭帧并关闭底层 socket。
- 安全边界：单帧最大 4MB；握手响应头限制 64KB。

```mermaid
classDiagram
    class RawWebSocket {
        +sock
        +buffer
        +fragments
        +fragment_opcode
        +__init__(url, token)
        +recv(timeout) string_or_none
        +close() void
        -_recv_exact(size) bytes
        -_send_frame(opcode, payload) void
    }
```

**图表来源**
- [p3_soak.py:201-255](../../../../tools/p3_soak.py#L201-L255)

**注意**：由于代码截断，完整的 `_send_frame`、`Close Frame` opcode 处理及 EOF 分支在后续行；但其验收语义已在文档中说明：这是为无第三方库环境准备的最低可行实现，而非生产级完整框架。

### 本机 RSS 采集与进程发现

`servers_rss`（定义名包含拼写变体，实际函数名为 `server_rss`）只测量本地进程，并遵循三条规则：

1. **远程服务直接返回 `null`**：如果 `--base` 的 hostname 不是 `127.0.0.1`、`localhost` 或 `::1`，立即返回 `None`，避免误报其他机器上的 RSS。
2. **psutil 缺失返回 `null`**：`ImportError` 不会阻止采样，只是把 `server_rss_mb` 标记为未知。
3. **进程匹配需同时满足两个条件**：
   - 命令行包含 `server.app:app`。
   - 端口与 `--base` 端口一致；缺省时默认为 `8080`。

支持的 PID 模式：

| 模式 | 行为 |
|---|---|
| 未指定 `--server-pid` 且无可继承 PID | 扫描所有 psutil 进程，匹配 `server.app:app` 且端口一致 |
| 传入 `known_pids` | 汇总多个进程的 RSS；用于上一次成功匹配后缓存 PID，减少重复扫描 |
| 指定 `--server-pid` | 直接使用给定 PID，即使 cmdline 不完全匹配 |
| 找不到进程或权限不足 | 返回 `None`，同时保留诊断说明 |

```mermaid
flowchart TD
    Entry(["RSS 采集"]) --> IsLocal{"hostname 是本机？"}
    IsLocal -->|否| NullRemote["返回 None；远程服务"]
    IsLocal -->|是| LoadPsutil["import psutil"]
    LoadPsutil --> MissingPsutil{"导入失败？"}
    MissingPsutil -->|是| NullPsutil["返回 None；提示安装 psutil"]
    MissingPsutil -->|否| FindPid{"有 --server-pid？"}
    FindPid -->|是| DirectPid["读取指定 PID 的 rss"]
    FindPid -->|否| HasKnown{"已有 known_pids？"}
    HasKnown -->|是| SumPids["sum(p.rss) / N 个 PID"]
    HasKnown -->|否| ScanAll["psutil.process_iter(cmdline)"]
    ScanAll --> MatchCmd{"含 server.app:app？"}
    MatchCmd -->|否| NextProcess["跳过该进程"]
    MatchCmd -->|是| PortMatch{"端口与 base 一致？"}
    PortMatch -->|是| AddMatch["加入匹配列表"]
    PortMatch -->|否| NextProcess
    NextProcess --> ScanAll
    AddMatch --> SumMatches["汇总匹配进程 rss"]
    SumMatches --> ReturnRss["返回 RSS MB、说明、PID 列表"]
```

**图表来源**
- [p3_soak.py:80-150](../../../../tools/p3_soak.py#L80-L150)

**节来源**
- [p3_soak.py:80-150](../../../../tools/p3_soak.py#L80-L150)

### 本机内存采集

`local_memory` 按平台采集系统级内存信息：

| 平台 | 数据源 | 返回 |
|---|---|---|
| Windows | `ctypes.windll.kernel32.GlobalMemoryStatusEx` | total、used、available、percent、source |
| Linux | `/proc/meminfo` | total、used、available、percent、source |

Linux 回退：
- 首选 `MemAvailable`。
- 若无，则用 `MemFree + Buffers + Cached` 估计可用内存。
- 缺少 `MemTotal` 时直接返回 `None`。
- IO/Value/迭代异常全部转成 `None`，不会把错误数字写成 `0`。

Windows：
- 如果 `GlobalMemoryStatusEx` 失败，返回全空，并保留失败的 source 描述。

**节来源**
- [p3_soak.py:31-77](../../../../tools/p3_soak.py#L31-L77)

### 多格式落盘与 UTF-8 回退

脚本至少产生两种文件：

| 文件 | 用途 | 写入策略 |
|---|---|---|
| `soak-xxx.json` | 最终可提交的 JSON 报告 | 写入 `.tmp` 后原子 `os.replace` |
| `soak-xxx.jsonl` | 每个采样追加一行 JSON | 追加、flush、fsync，保证部分崩溃也不丢失前序行 |
| 控制台输出 | 运维快速观察 | `sample=序号 elapsed 秒 ws_disconnects 未处理告警 rss_mb` |

UTF-8 设计：
- 日志编码统一使用 `utf-8`，允许 `ensure_ascii=False`。
- WS 文本解码使用 `replace`，遇到无效 UTF-8 也尽量保留内容。
- JSON 输出使用 `allow_nan=False`；若后端返回非 JSON 或 NaN，应谨慎排查上层服务。
- `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` 失败时静默降级，使脚本能在更老或受限环境中启动。

原子更新 `.json`：
- 先写入同名 `.tmp`。
- `json.dump` 后 flush/fsync。
- 再用 `os.replace` 覆盖目标路径，降低并发观察者读到一半 JSON 的概率。

**节来源**
- [p3_soak.py:1-20](../../../../tools/p3_soak.py#L1-L20)
- [p3_soak.py:512-530](../../../../tools/p3_soak.py#L512-L530)
- [p3_soak.py:532-564](../../../../tools/p3_soak.py#L532-L564)

### 典型命令与字段含义

建议从当前仓库根目录运行；脚本内部通过 `ROOT = Path(__file__).resolve().parents[1]` 定位演示项目目录，因此默认输出路径依赖该相对关系。

**常用命令**

| 场景 | 命令 |
|---|---|
| 默认 24 小时采样，访问本地 8080 | `python tools/p3_soak.py` |
| 指定服务地址与认证令牌 | `python tools/p3_soak.py --base http://10.0.1.5:8080 --token ADMIN_TOKEN` |
| 真实跑 6 小时，每 2 分钟一次 | `python tools/p3_soak.py --duration-hours 6 --sample-seconds 120 --output 阶段性证据/p3-long.json` |
| 远程服务但禁用 RSS（默认行为） | `python tools/p3_soak.py --base http://remote-server:8080` |
| 强制使用某个 uvicorn PID 测 RSS | `python tools/p3_soak.py --base http://127.0.0.1:8080 --server-pid 12345` |

**字段含义速查**

| 字段 | 含义 | 常见 null 原因 |
|---|---|---|
| `memory_percent` | 本机内存使用率百分比 | Windows GlobalMemoryStatusEx 失败、/proc/meminfo 不可读 |
| `server_rss_mb` | 服务端 uvicorn 进程 RSS（MB） | 远程服务、psutil 缺失、无匹配进程、权限不足 |
| `ws_connected` | 当前未定义；连接状态体现在计数器中 | 使用 `ws_connections`/`ws_connection_failures`/`ws_disconnects` 组合判断 |
| `historical_gaps` | 当前版本未命名为此字段；对应概念用 `sample_seconds`、`elapsed_s`、曲线字段表达 | 采样是“真实等待”而不是批量补发 |
| `unhandled_alarms` | 最近未处理告警数量 | HTTP 轮询失败时为 `null` |

注意：示例说明中提到的 `ws_connected` 和 `historical_gaps` 并非本脚本最终固定字段名。实际诊断应关注：
- `ws_connections`、`ws_connection_failures`、`ws_disconnects`：连接健康度。
- `ws_messages`、`ws_last_message`、`ws_last_error`、`ws_last_type`：消息流与健康心跳。
- `curve` 字段中的 `first`/`last` 与 `avg`，表达历史趋势。

**节来源**
- [p3_soak.py:257-344](../../../../tools/p3_soak.py#L257-L344)
- [p3_soak.py:470-564](../../../../tools/p3_soak.py#L470-L564)
- [p3_soak.py:565-616](../../../../tools/p3_soak.py#L565-L616)

### 成功与崩溃输出样例

**正常完成 24 小时采样**
- 控制台会持续输出类似行：`sample=... elapsed=... ws_disconnects=0 unhandled=... rss_mb=...`
- `.json` 状态变为 `completed`。
- `.jsonl` 约包含 `24*60 ≈ 1440` 行。
- `curves` 中应有非空数值范围，`memory_total_mb`/`memory_used_mb`/`memory_percent`/`server_rss_mb_curve`。

**崩溃或中途中断**
- 被 Ctrl+C 或 SIGTERM 停止时，`.json` 状态为 `interrupted`。
- `interrupted` 字段记录是否被信号中断。
- `finished_at` 仍存在，但未必达到 `requested_duration_hours`。
- `.jsonl` 仍保持到最后一次成功 fsync 的位置，适合继续回放前一段数据。

**仅 WS 不稳定时的诊断**
- 查看 `ws_connection_failures` 与 `ws_disconnects`。
- 查看 `ws_last_error` 中的异常类名与消息。
- 如果是 `websockets` 缺失导致的 `RawWebSocket` 路径，重点检查 WS 服务握手响应是否符合 RFC 6455。

**节来源**
- [p3_soak.py:470-564](../../../../tools/p3_soak.py#L470-L564)
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)

### 与 video_runtime.py 的关系

`video_runtime.py` 是 MediaMTX 视频通道的启动/停止/状态工具，而 `p3_soak.py` 是对整个服务的验收采集器。二者通常在不同层配合：

```mermaid
graph LR
    P3Soak["p3_soak.py<br/>HTTP + WS + 内存 + RSS 长稳采样"] --> ServiceLayer["server.app:app<br/>业务服务"]
    VideoRuntime["video_runtime.py<br/>MediaMTX 生命周期控制"] --> MediaLayer["mediamtx<br/>WebRTC/HLS/WS 媒体通道"]
    ServiceLayer --> MediaLayer
    P3Soak --> ServiceLayer
```

关键点：
- `p3_soak.py` 通过 `/api/overview` 和 `/api/alarms` 评估应用层。
- `video_runtime.py` 通过子进程、PID 文件和端口探测管理 MediaMTX。
- 若视频通道导致内存泄漏，`p3_soak.py` 应反映在服务侧 RSS、`memory_used_mb` 或 `memory_percent` 的单调上升上。

**节来源**
- [video_runtime.py:1-190](../../../../tools/video_runtime.py#L1-L190)

### 内存泄漏排查建议

结合本脚本与项目实践，推荐步骤：

1. **确认 RSS 数据来源**  
   检查 `.json` 中的 `server_rss_source` 与 `memory_source`，确认是本地 psutil 还是系统接口。

2. **区分“本机泄漏”还是“远程观测不到 RSS”**  
   若服务不在本机，`server_rss_mb` 必为 `null`，不能据此断定内存稳定。

3. **观察曲线而非单点**  
   看 `memory_used_mb_curve` 和 `server_rss_mb_curve` 的 `first`/`last`/`avg` 与 `count`；稳定服务不应出现线性增长。

4. **关联告警与时间序列**  
   检查 `unhandled_alarm_list` 是否与内存突变时间点吻合，尤其是 `err`/`warn` 类异常。

5. **区分进程合并行为**  
   如果启动多个 uvicorn worker，脚本会汇总匹配进程 RSS；泄漏可能表现为聚合 RSS 增长，而非单进程静态值。

6. **与视频通道联动**  
   使用 `video_runtime.py status/start/stop` 打开或关闭 MediaMTX，观察 p3_soak 的 RSS/内存变化，确认泄漏是否在视频接入路径。

7. **避免被零值欺骗**  
   看到 `server_rss_mb=null` 或 `memory_percent=null`，应视为“本次未测量”，不要画一条零线。

**节来源**
- [p3_soak.py:80-150](../../../../tools/p3_soak.py#L80-L150)
- [p3_soak.py:470-530](../../../../tools/p3_soak.py#L470-L530)
- [video_runtime.py:1-190](../../../../tools/video_runtime.py#L1-L190)

## 依赖分析

```mermaid
graph TB
    stdlib["Python 标准库<br/>argparse / urllib / json / select / ssl / struct / signal / time"] --> Soak
    Psutil["psutil（可选）"] --> Rss["server_rss()"]
    Websockets["websockets（可选）"] --> PackageWs["package_ws_connect()"]
    Soak --> Http["HTTP 轮询"]
    Soak --> Ws["WebSocket 客户端"]
    Soak --> Fileio[".json/.jsonl 落盘"]
    Rss --> System["psutil / 操作系统进程 API"]
    Ws --> NetSocket["socket / ssl / select"]
```

- **必需依赖**：无第三方包时仍可运行。
- **可选能力增强**：
  - 安装 `websockets`：启用 `websockets.sync.client.connect`，具备官方同步客户端的行为与更多健壮性。
  - 安装 `psutil`：启用本地 uvicorn 进程 RSS 采集。
- **无外部数据库**：所有状态仅保存在 `.json` 和 `.jsonl` 中。
- **幂等风险**：多次运行会追加 `.jsonl`，但 `.json` 会被新进程覆盖，除非文件名不同。建议在自动化中使用唯一 output 名称。

**图表来源**
- [p3_soak.py:1-20](../../../../tools/p3_soak.py#L1-L20)
- [p3_soak.py:80-150](../../../../tools/p3_soak.py#L80-L150)
- [p3_soak.py:230-255](../../../../tools/p3_soak.py#L230-L255)

**节来源**
- [p3_soak.py:1-20](../../../../tools/p3_soak.py#L1-L20)
- [p3_soak.py:230-255](../../../../tools/p3_soak.py#L230-L255)
- [p3_soak.py:565-616](../../../../tools/p3_soak.py#L565-L616)

## 性能考量

`p3_soak.py` 不是压力生成器，也不是低开销基准探针：

- **主要成本**：定时阻塞等待、两次 HTTP 调用、可选 psutil 扫描、逐秒追加 JSONL 并 fsync。
- **并发**：只有一个工作线程专门处理 WS；主循环串行采样。
- **吞吐**：不适合模拟高 QPS，适合代表“长期运行时的资源占用”。
- **磁盘写入**：每次采样都写入 JSONL 并 fsync；有利于可靠性，但对极低延迟采样间隔有代价。
- **进程发现**：psutil 全量遍历发生在无缓存 PID 的场景；一旦匹配成功会缓存 `rss_pids`，减少后续扫描。

建议：
- 长时间压测时保留默认 `--sample-seconds=60`。
- 如需短时间调试验证逻辑，可降低为 `--duration-hours 0.5 --sample-seconds 10`，但不要把它当作性能基准。
- 若担心 I/O 抖动，可将高频任务外置监控工具，脚本只保留 JSONL 证据。

**节来源**
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)
- [p3_soak.py:470-505](../../../../tools/p3_soak.py#L470-L505)

## 故障排查指南

### 症状：`server_rss_mb` 始终为 `null`

可能原因：
- 服务部署在远程主机；脚本只对本机 pid 生效。
- 未安装 `psutil`。
- 无法以足够权限读取进程 cmdline。
- 进程命令行不含 `server.app:app`，或端口不一致。

排查步骤：
1. 查看 `.json` 中 `server_rss_source`。
2. 在本机用 Task Manager、`tasklist` 或 `ps` 确认 `server.app:app` 所在端口。
3. 指定 `--server-pid` 绕过进程发现。
4. 本地部署或使用 `http://127.0.0.1:8080` 以便启用本地 RSS。

**节来源**
- [p3_soak.py:80-150](../../../../tools/p3_soak.py#L80-L150)

### 症状：`memory_percent` 或本机内存字段为 `null`

可能原因：
- Windows 上 `GlobalMemoryStatusEx` 返回失败。
- Linux 上 `/proc/meminfo` 权限不可读。
- 系统内核字段变化导致解析失败。

处理原则：脚本会把此类情况记录为未知值，而不是把系统读不到写成 `0`。

**节来源**
- [p3_soak.py:31-77](../../../../tools/p3_soak.py#L31-L77)

### 症状：WebSocket 频繁断线或报错

优先区分两类指标：
- `ws_connection_failures > 0`：连接阶段失败，可能是 TLS、域名、路径、认证头或服务端未升级。
- `ws_disconnects > 0`：已经成功连接，后续异常断开。

若使用的是 `RawWebSocket`：
- 检查 WS URL scheme（`ws://` 或 `wss://`）。
- 检查服务端是否返回 `101 Switching Protocols`。
- 检查是否要求特殊协议扩展（本实现仅做通用握手与帧处理）。
- 如果第三方库 `websockets` 可用，优先安装并重新运行，比较差异。

**节来源**
- [p3_soak.py:201-255](../../../../tools/p3_soak.py#L201-L255)
- [p3_soak.py:362-400](../../../../tools/p3_soak.py#L362-L400)

### 症状：JSON 或 JSONL 乱码

- 确认终端输出使用 UTF-8 环境；脚本已尝试 `reconfigure("utf-8", errors="replace")`。
- `.jsonl` 内文本使用 ensure_ascii 非 ASCII 输出；若需要纯 ASCII，可在导出阶段转换。
- WS 文本解码使用 `replace`，非法字节转为替换符而不抛出。

**节来源**
- [p3_soak.py:14-20](../../../../tools/p3_soak.py#L14-L20)
- [p3_soak.py:241-255](../../../../tools/p3_soak.py#L241-L255)
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)

### 症状：采样未按预期频率发生

脚本说明：
- 使用 `next_sample = started_mono + index * sample_seconds`。
- 如果下一次采样时间早于当前时间减去一个采样间隔，说明系统休眠或单次采样严重延迟。
- 此时不会“补发积压样本”，而是把 `next_sample` 设为“当前时间 + 一个采样间隔”。

这解释了为什么 `historical_gaps` 不是简单数组：设计目标是保持“真实等待时序”，不是重建缺失窗口。

**节来源**
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)

## 结论
`p3_soak.py` 的核心价值不在于高吞吐，而在于：
- 用真实等待证明系统在较长时间内不崩溃。
- 暴露 WebSocket 断连、HTTP 错误、内存增长和进程 RSS 异常。
- 对未知能力显式输出 `null`，不制造虚假稳定假象。
- 在缺少 `websockets` 和 `psutil` 时仍能降级运行。

对于验收场景，建议将 JSON 报告与 `.jsonl` 作为证据归档，并结合 `video_runtime.py` 的视频链路状态共同判断内存泄漏或回归问题。

## 附录

### 参考流程图：单次采样主路径

```mermaid
flowchart TD
    A(["进入 sample(index)"]) --> B["计算 elapsed_s"]
    B --> C["poll_http()"]
    C --> D["local_memory()"]
    D --> E["server_rss(base, server_pid, rss_pids)"]
    E --> F["组装 row"]
    F --> G["写入 .jsonl"]
    G --> H["save() 原子更新 .json"]
    H --> I["打印进度到 stdout"]
```

**图表来源**
- [p3_soak.py:512-564](../../../../tools/p3_soak.py#L512-L564)