# MQTT 接入与 WS 广播桥接

<cite>
**本文引用的文件 **
- [ingest.py](../../../../server/ingest.py)
- [app.py](../../../../server/app.py)
- [mqtt_link.py](../../../../edge/mqtt_link.py)
- [live.js](../../../../src/live.js)
- [README.md](../../../../README.md)
- [mosquitto.conf](../../../../deploy/mosquitto/mosquitto.conf)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [关键路径详细分析](#关键路径详细分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与容量特征](#性能与容量特征)
8. [排错指南](#排错指南)
9. [结论](#结论)

## 引言
本仓库的 `ingest.py` 是后端服务中负责对接 paho-mqtt 的核心模块。它承担以下职责：

- 作为边缘 Agent 上报的 MQTT 主题数据的唯一入站点。
- 维护每个 WebSocket 客户端的独立事件队列。
- 将环境遥测、设备状态、告警和边缘心跳，以类型化消息广播给所有前端页面。
- 封装对上游 Broker 的连接、重连和命令确认语义，使上层 FastAPI 接口不必直接感知网络细节。

该实现同时把后端实时能力暴露给浏览器端 `LiveEngine`，后者通过 `/ws` WebSocket 连接订阅广播。

## 项目结构
从本次目标出发，相关代码分布在服务端、边缘端与前端三个位置：

```mermaid
graph TB
    edge_agent["边缘 Agent<br/>edge/mqtt_link.py"] --> broker["MQTT Broker<br/>127.0.0.1:1883"]
    broker --> ingest["MQTT 接入服务<br/>server/ingest.py"]
    ingest --> hub["Hub 广播中心<br/>server/ingest.py"]
    hub --> ws_endpoint["FastAPI WebSocket<br/>server/app.py"]
    ws_endpoint --> live_engine["前端 LiveEngine<br/>src/live.js"]
```

**图表来源 **
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)
- [ingest.py:201-491](../../../../server/ingest.py#L201-L491)
- [app.py:200-567](../../../../server/app.py#L200-L567)
- [live.js:200-330](../../../../src/live.js#L200-L330)

本节不分析具体实现，只说明整体角色。

**Section sources**
- [ingest.py:1-491](../../../../server/ingest.py#L1-L491)
- [app.py:200-567](../../../../server/app.py#L200-L567)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [live.js:1-330](../../../../src/live.js#L1-L330)

## 核心组件
`ingest.py` 定义三类主要对象：

| 组件 | 职责 | 并发特性 | 重要字段 |
|---|---|---|---|
| `ClientQueue` | 每连接一个有界队列，区分遥测和事件的最大长度及去重策略 | 由多线程调用 `put`，异步线程调用 `get` | `event_capacity`、`telemetry_count`、`event_count` |
| `Hub` | 维护已注册 `ClientQueue` 表，并安全地向每个客户端线程投递消息 | 使用 `threading.Lock` 保护集合访问；用 `loop.call_soon_threadsafe` 跨线程投递 | `_clients`、`maxsize` |
| `IngestService` | 管理 paho-mqtt 客户端、订阅主题、解析消息、写库、广播、延迟估算、命令下发 | 内部包含多个锁，分别保护连接状态、内存快照和待确认请求 | `site`、`host`、`port`、`_connected`、`_latest_env`、`_pending` |

```mermaid
classDiagram
    class ClientQueue {
        +int event_capacity
        -deque items
        +int telemetry_count
        +int event_count
        +ready : Event
        +put(message) void
        +get() message
    }

    class Hub {
        +int maxsize
        -dict _clients
        -Lock _lock
        +register() ClientQueue
        +unregister(queue) void
        +broadcast(message) void
        +client_count int
    }

    class IngestService {
        +string site
        +string host
        +int port
        +bool connected
        +env_age_s() number
        +start() void
        +stop() void
        +send_command(device, action, who) Future
        +publish_rules_reload() bool
    }

    Hub --> ClientQueue : "拥有"
    IngestService --> Hub : "广播到"
```

**图表来源 **
- [ingest.py:24-100](../../../../server/ingest.py#L24-L100)
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)

**Section sources**
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)

## 架构总览
整个实时数据链路是一个“生产者→Broker→后端→WebSocket 扇出”的单向管道：

1. 边缘 Agent 通过 `MqttLink` 连接 Broker，发布设备状态、环境数据和告警。
2. `IngestService` 启动后连接 Broker，订阅 `gh/+/#`，并按 `site` 前缀过滤。
3. 解析后的消息写入数据库，再根据类型触发告警、记录延迟或直接广播。
4. 广播消息经 `Hub.broadcast` 交给每个连接的 WebSocket 客户端。
5. 前端 `LiveEngine` 通过 `/ws` 连接，按 `type` 路由为 `telemetry`、`state`、`alarm`、`edge`。

```mermaid
sequenceDiagram
    participant Edge as "边缘 Agent"
    participant Broker as "MQTT Broker"
    participant Ingest as "IngestService"
    participant Hub as "Hub"
    participant WS as "FastAPI /ws"
    participant FE as "前端 LiveEngine"

    Edge->>Broker: 发布 gh/{site}/dev/*/state
    Broker->>Ingest: on_message
    Ingest->>Ingest: 解析 topic 和 payload
    Ingest->>Ingest: 更新最新快照
    Ingest->>Hub: broadcast("state", ...)
    Hub->>WS: loop.call_soon_threadsafe(queue.put)
    WS->>FE: WebSocket JSON {"type":"state"}
```

**图表来源 **
- [mqtt_link.py:14-69](../../../../edge/mqtt_link.py#L14-L69)
- [ingest.py:300-491](../../../../server/ingest.py#L300-L491)
- [app.py:200-567](../../../../server/app.py#L200-L567)
- [live.js:200-330](../../../../src/live.js#L200-L330)

## 关键路径详细分析

### Hub.register/unregister 与线程安全的 ClientQueue 列表

`Hub.register()` 会创建一个 `ClientQueue`，并使用 `asyncio.get_running_loop()` 记住创建它的异步事件循环。随后在 `threading.Lock` 保护下，把该队列映射到其所属 `loop`。

`Hub.unregister()` 同样受锁保护，从映射表中删除队列。通常由 WebSocket 断开处理流程在 `finally` 分支中调用。

`Hub.broadcast()` 先复制当前客户端表，再遍历每个 `(queue, loop)`：

- 通过 `loop.call_soon_threadsafe(client_queue.put, message)` 把消息提交到对应客户端的 asyncio 事件循环。
- 若目标 loop 已结束或已失效，可能抛出 `RuntimeError`，此时 Hub 会自动取消该注册，防止泄漏。
- 由于 `list(self._clients.items())` 发生在锁内，而后续广播循环和 `unregister` 不在同一把锁下，广播过程仍可能出现竞态。不过代码对常见失败路径做了兜底处理。

```mermaid
flowchart TD
    Start["Hub.broadcast 入口"] --> CopyClients["获取客户端快照"]
    CopyClients --> ForEach["遍历 (queue, loop)"]
    ForEach --> CallTS{"call_soon_threadsafe 成功?"}
    CallTS -->|是| NextClient["下一个客户端"]
    CallTS -->|否| Unregister["Hub.unregister(queue)"]
    Unregister --> NextClient
    NextClient --> Done{"还有客户端?"}
    Done -->|是| ForEach
    Done -->|否| Exit["返回"]
```

**图表来源 **
- [ingest.py:60-100](../../../../server/ingest.py#L60-L100)

**Section sources**
- [ingest.py:60-100](../../../../server/ingest.py#L60-L100)

### ClientQueue 最大长度与满队列丢弃策略

`ClientQueue` 并不是一个简单的无界阻塞队列，它按消息类型做不同处理：

| 情况 | 行为 |
|---|---|
| `message.type == "telemetry"` | 如果队列中已有遥测项，会先删除最早的一条遥测；然后把新遥测追加到末尾，增加 `telemetry_count`。这实现了“每个客户端最多保留一条最新遥测”。 |
| `message.type != "telemetry"` | 先检查非遥测事件数是否已达到 `event_capacity`；如果已满，则尝试删除一条最旧的普通事件；如果删完后仍然无法插入，则直接丢弃该消息。 |
| 成功加入时 | 设置 `ready` 事件，唤醒正在等待的消费者。 |
| 消费者取出消息时 | 减少相应计数，并在队列为空时清空 `ready`。 |

这里需要注意一个重要边界：

- `event_capacity` 默认来自 `Hub(maxsize=8)`，因此普通事件的容量为 `8`。
- 因为遥测会在 `put` 时移除旧遥测，所以理论上 `telemetry_count` 不会持续增长；但非遥测事件只有在队列已满且找到可删除项时才增长计数。
- 该实现存在两个值得注意的细节：
  1. 如果某个事件进入后，没有匹配到需要删除的事件条目（例如事件已被其他线程消费），它会再次执行删除逻辑，但最终因计数未增长或已达上限被丢弃。
  2. `event_capacity` 不是总消息容量，而是普通事件缓存上限；遥测不受该上限直接限制。

```mermaid
flowchart TD
    Put["ClientQueue.put(message)"] --> IsTelemetry{"是否为遥测?"}
    IsTelemetry -->|是| FindOldTel["查找并删除旧遥测"]
    FindOldTel --> IncTel["telemetry_count += 1"]
    IsTelemetry -->|否| CheckEventLimit["event_count 是否已满?"]
    CheckEventLimit -->|是| DropNonTelemetry["丢弃消息并返回"]
    CheckEventLimit -->|否| TryDeleteOldEvent["尝试删除最旧普通事件"]
    TryDeleteOldEvent --> StillFull{"仍无法容纳?"}
    StillFull -->|是| DropMessage["丢弃消息"]
    StillFull -->|否| IncEvent["event_count += 1"]
    IncTel --> Append["追加到 deque"]
    IncEvent --> Append
    Append --> SetReady["ready.set()"]
```

**图表来源 **
- [ingest.py:24-60](../../../../server/ingest.py#L24-L60)

**Section sources**
- [ingest.py:24-60](../../../../server/ingest.py#L24-L60)

### IngestService.connect() 的订阅机制与 site 前缀过滤

`IngestService` 初始化时会读取以下配置：

| 配置项 | 默认值 | 用途 |
|---|---:|---|
| `site` | `gh01` | 用于筛选 Broker 上的站点前缀 |
| `broker.host` | `127.0.0.1` | MQTT Broker 地址 |
| `broker.port` | `1883` | MQTT Broker 端口 |
| `expected_devices` | vents、fans、pad、shade、lights、fert | 预期设备名集合，用于健康检查等语义 |
| `command_timeout_s` | 5 | 命令确认超时时间 |

连接建立成功后，`_on_connect` 只调用一次订阅：

```
gh/+/#
```

这是一个通配模式，表示接受所有以 `gh/` 开头的主题。真正的过滤不是由 Broker 完成，而是在 `IngestService._on_message` 中按三层规则进行：

1. 主题至少分三段；
2. 第一段必须等于 `gh`；
3. 第二段必须等于实例的 `site`。

之后按第三段之后的内容分发：

| Topic 后缀 | 处理方式 |
|---|---|
| `env` | 环境遥测 → 写库、求差、告警评估、广播 `telemetry` |
| `alarm` | 边缘告警 → 写库、广播 `alarm`、通知 AlarmService |
| `edge/heartbeat` | 边缘心跳 → 刷新在线状态和心跳时间 |
| `dev/{device}/state` | 设备运行状态 → 写库、广播 `state` |
| `dev/{device}/ack` | 命令确认 → 唤醒 `send_command` 中的 Future |

其他主题包括通用命令主题 `gh/{site}/dev/{device}/cmd` 和本地诊断主题，都会被忽略，避免误消费。

```mermaid
flowchart TD
    Receive["收到 MQTT 消息"] --> Decode["解码为字典"]
    Decode --> Split["拆分主题为 parts"]
    Split --> Prefix{"prefix = gh/{site} ?"}
    Prefix -->|否| Ignore["忽略该消息"]
    Prefix -->|是| Match{"suffix 匹配哪条?"}
    Match --> Env["env → _handle_env"]
    Match --> Alarm["alarm → _handle_alarm"]
    Match --> Heartbeat["edge/heartbeat → _handle_heartbeat"]
    Match --> State["dev/*/state → _handle_state"]
    Match --> Ack["dev/*/ack → _handle_ack"]
    Match --> Other["其它 → 忽略"]
```

**图表来源 **
- [ingest.py:274-375](../../../../server/ingest.py#L274-L375)

**Section sources**
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)
- [ingest.py:274-375](../../../../server/ingest.py#L274-L375)

### on_message 异常处理与 paho-mqtt 事件包装

`IngestService._on_message` 被 paho-mqtt 底层网络线程回调。为了防止单个畸形消息影响整个 MQT T 事件循环，它采用两层容错：

1. 外层捕获 Unicode 解码错误和 JSON 解析错误，记录警告并丢弃无效消息。
2. 内层业务逻辑再用包裹式 `try...except Exception` 捕获全部异常，并用 `log.exception` 输出完整堆栈。
3. 关键设计目标是：**任何单个消息都不能终止 paho 的网络事件线程**。

这意味着即使数据库写失败、AlarmService 抛异常、或者广播过程中发生意外，也只会记录错误，不会停止 Broker 订阅和后续消息。

paho-mqtt 版本兼容性也在 `_create_client` 中体现：

- 优先尝试 `CallbackAPIVersion.VERSION2`。
- 如果 paho 版本不支持该属性，退回到不带该参数的构造函数。
- 这与边缘端 `mqtt_link.py` 的兼容写法一致。

**Section sources**
- [ingest.py:120-170](../../../../server/ingest.py#L120-L170)
- [ingest.py:298-310](../../../../server/ingest.py#L298-L310)
- [mqtt_link.py:7-38](../../../../edge/mqtt_link.py#L7-L38)

### 与 FastAPI WebSocket 端的桥接关系

`app.py` 的 `/ws` WebSocket 端点是 Hub 的前台一侧：

1. 鉴权通过后接受连接。
2. 调用 `hub.register()` 获得一个 `ClientQueue`。
3. 立即发送最新的同步快照：
   - 最新 env；
   - 所有已知设备的 state；
   - 最近 50 条 alarm；
   - 当前 edge heartbeat。
4. 然后起一个 `send_updates` 协程，持续从队列取消息并 `send_json`。
5. 客户端断开后取消发送任务，并在 `finally` 中注销队列。

这个设计保证前端每次新连都能拿到缺失的上下文，而不是只从断线时刻重新开始接收事件。

```mermaid
sequenceDiagram
    participant FE as "前端"
    participant API as "FastAPI /ws"
    participant Hub as "Hub"
    participant Q as "ClientQueue"

    FE->>API: WebSocket /ws
    API->>API: 鉴权并 accept
    API->>Hub: register()
    Hub-->>API: ClientQueue
    API->>API: 发送最新 env、device state、alarm、edge
    API->>Q: 创建 send_updates 协程
    FE-->>API: 保持连接
    Note over Hub,Q: 后端 on_message 写入 Q
    Q-->>API: 协程 get() 取消息并推送给前端
```

**图表来源 **
- [app.py:470-567](../../../../server/app.py#L470-L567)

**Section sources**
- [app.py:470-567](../../../../server/app.py#L470-L567)

### 与前端的 LiveEngine 交互

前端 `LiveEngine` 在连接成功、收到消息和断线时分别处理：

| 消息类型 | 前端动作 |
|---|---|
| `telemetry` | 更新环境变量、历史曲线、脏字段和安全模式。 |
| `state` | 更新设备开关和设备信息对象，并驱动界面渲染。 |
| `edge` | 更新 `edgeOnline` 和服务状态文本。 |
| `alarm` | 去重插入告警列表，最多保留 50 条。 |
| 断线 | 指数退避重连，最长间隔 30 秒，重连时重新拉取全量数据。 |

```mermaid
flowchart TD
    WsOpen["WebSocket 打开"] --> Connected["标记实时连接"]
    Connected --> RefreshAll["刷新全量数据"]
    WsMsg["收到消息"] --> JsonParse["JSON 解析"]
    JsonParse --> TypeCheck{"type 是什么?"}
    TypeCheck --> Telemetry["telemetry → 更新环境与曲线"]
    TypeCheck --> State["state → 更新设备状态"]
    TypeCheck --> Edge["edge → 更新边缘在线状态"]
    TypeCheck --> Alarm["alarm → 添加告警"]
    WsClose["关闭"] --> Reconnect["指数退避重连"]
```

**图表来源 **
- [live.js:200-330](../../../../src/live.js#L200-L330)

**Section sources**
- [live.js:200-330](../../../../src/live.js#L200-L330)

### 断线重建与命令确认流程

`IngestService` 对 Broker 断线采用与 paho-mqtt 原生 reconnection 结合的方式：

- `_on_disconnect` 置空 `_connected`，不再认为 Broker 可用。
- paho-mqtt 本身会依据 `reconnect_delay_set(1, 5)` 自动重试连接。
- `stop()` 会重置启动时间、清空待确认请求、抛出 `BrokerUnavailableError` 并调用 `disconnect` 和 `loop_stop`。

当业务侧调用 `send_command` 时：

1. 验证设备名称和操作类型。
2. 生成 UUID 作为 `requestId`。
3. 如果未连接，直接审计日志并抛出 `BrokerUnavailableError`。
4. 否则将 `Future` 放入 `_pending`，并发布命令到 `gh/{site}/dev/{device}/cmd`。
5. 最多等待 `command_timeout_s` 秒。
6. 若收到 ack，则转换为结果；若超时，返回 `None`；最终清理 pending 并写入审计日志。

```mermaid
sequenceDiagram
    participant UI as "FastAPI 接口"
    participant Ingest as "IngestService"
    participant Broker as "MQTT Broker"
    participant Edge as "边缘 Agent"

    UI->>Ingest: send_command(device, action)
    alt 未连接
        Ingest->>UI: BrokerUnavailableError
    else 已连接
        Ingest->>Broker: publish gh/site/dev/{id}/cmd
        Edge-->>Broker: publish ack with requestId
        Broker-->>Ingest: _handle_ack
        Ingest->>Ingest: set_result(Future)
        Ingest-->>UI: ok 或拒绝结果
    end
```

**图表来源 **
- [ingest.py:376-491](../../../../server/ingest.py#L376-L491)

**Section sources**
- [ingest.py:376-491](../../../../server/ingest.py#L376-L491)

## 依赖关系分析

```mermaid
graph LR
    app["FastAPI app.py"] --> ingest["server/ingest.py"]
    ingest --> db["db 模块"]
    ingest --> alarms["alarms.py"]
    ingest --> mqtt["paho.mqtt.client"]
    edge["edge/mqtt_link.py"] --> mqtt
    live["src/live.js"] --> app
```

- `app.py` 提供 HTTP 和 WebSocket 接口，并持有 `IngestService`、`AlarmService`、`Hub`、`Database`。
- `ingest.py` 依赖 paho-mqtt、本地数据库和 AlarmService。
- 边缘端 `mqtt_link.py` 复用相同的 paho-mqtt 抽象风格。
- 前端 `live.js` 通过 `/ws` 消费广播消息，通过 `/api/*` 查询全量和历史数据。

**图表来源 **
- [app.py:200-567](../../../../server/app.py#L200-L567)
- [ingest.py:1-491](../../../../server/ingest.py#L1-L491)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [live.js:1-330](../../../../src/live.js#L1-L330)

**Section sources**
- [app.py:1-567](../../../../server/app.py#L1-L567)
- [ingest.py:1-491](../../../../server/ingest.py#L1-L491)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [live.js:1-330](../../../../src/live.js#L1-L330)

## 性能与容量特征

### 队列复杂度

| 操作 | `ClientQueue` | 说明 |
|---|---|---|
| `put` | 平均 O(1)，最坏 O(k) | 搜索旧遥测或旧普通事件时需要线性扫描。k 是队列长度。 |
| `get` | O(1) | `deque.popleft()` 是常量时间。 |
| `broadcast` | O(n·m) | n 为客户端数，m 为单个队列扫描代价；实际 m 很小。 |
| `register/unregister` | O(1) | 哈希表操作，加单把锁。 |

### 内存占用

- 每条普通事件约一个 Python dict。
- `telemetry_count` 和 `event_count` 控制两类消息的上限。
- 若前端消费极慢，普通事件可能在队列堆积，直到达到 `event_capacity=8` 后被丢弃。
- 遥测不会被累积多条：新遥测会替换旧遥测，因此前端不会长期看到大量重复遥测。

### 广播开销

当有大量 WebSocket 客户端时，`Hub.broadcast` 会为每条事件尝试调用 `call_soon_threadsafe`。这是 CPU 密集型广播场景的主要成本来源：

- 每条主题消息都复制一次客户端表。
- 每个连接都可能创建一个异步任务。
- 对于高频遥测和批量设备状态，广播次数与客户端数量成正比。

建议监控以下指标：

- WebSocket 连接数。
- `ClientQueue` 中的事件堆积。
- FastAPI 任务总数。
- 单个进程 CPU 占用。
- MQTT 上各主题发布频率。

**Section sources**
- [ingest.py:24-100](../../../../server/ingest.py#L24-L100)
- [app.py:470-567](../../../../server/app.py#L470-L567)

## 排错指南

### 症状：只收到 `env`，没收到 `dev_state` 或 `alarm`

**可能原因**

| 排查点 | 判断方式 |
|---|---|
| 边缘 Agent 没有发布设备状态或告警主题 | 查看 Broker 上是否存在 `gh/{site}/dev/*/state` 和 `gh/{site}/alarm`。 |
| 主题前缀错误 | 确认发布的第二级必须是当前后端配置的 `site`。 |
| 后端站点名不一致 | 后端默认站点是 `gh01`；若边缘使用其他站点，后端不会接收该主题。 |
| 后端订阅了通配符但未正确过滤 | 后端确实订阅 `gh/+/#`，但内部只接受 `gh/{site}/*`，其余会被忽略。 |
| 设备名或负载结构非法 | `_handle_state` 要求 payload 中有 `on` 字段，否则直接忽略。 |
| 前端过滤了未知设备 | `live.js` 中 `applyState` 会跳过不在 `DEVICES` 列表里的设备。 |

**操作步骤**

1. 查看后端日志，看是否有 `Ignoring invalid JSON` 或主题相关警告。
2. 检查 Broker 上 `gh/{site}/dev/*/state` 是否正常到达。
3. 确认 `site` 与后端部署一致。
4. 通过后端 `/api/overview` 观察 `devices` 是否新增。
5. 在前端控制台检查是否收到 `type` 为 `state` 的消息。

**Section sources**
- [ingest.py:332-368](../../../../server/ingest.py#L332-L368)
- [live.js:200-270](../../../../src/live.js#L200-L270)
- [app.py:354-408](../../../../server/app.py#L354-L408)

### 症状：Broker 地址错误导致连接反复重试

**表现**

- Broker 不可达。
- `ingest.py` 不断尝试连接。
- paho-mqtt 使用最小 1 秒、最大 5 秒的重试间隔。
- 前端状态可能表现为 MQTT 离线，但 WebSocket 可以保持在线。
- 定时下发的命令会因为 `_connected=False` 直接拒绝。

**排查步骤**

1. 确认 `MQTT_HOST`、`MQTT_PORT` 环境变量是否与 Broker 真实地址一致。
2. 确认防火墙或容器网络允许 8883（TLS）或 1883 通信。
3. 检查用户名密码是否配置正确，虽然认证失败也会表现为连接被拒绝。
4. 查看后端日志中的 `MQTT connection rejected` 或 `MQTT disconnected`。
5. 使用本地 Broker 先验证基本连通性。

**推荐本地验证方法：用 mosquitto 或 aedes**

- 使用 mosquitto：
  1. 安装 mosquitto。
  2. 使用项目中的配置文件或启动一个默认 mosquitto。
  3. 将后端 `broker.host` 设置为 `127.0.0.1`，端口为 `1883`。
  4. 启动后端服务。
  5. 用 `mosquitto_sub` 订阅 `gh/#` 观察主题。
  6. 用 `mosquitto_pub` 模拟边缘发布测试主题。
- 使用 aedes：
  1. 使用 Node.js 项目已有的开发工具脚本启动本地 Broker（仓库中包含开发工具）。
  2. 将后端指向 aedes 的地址和端口。
  3. 通过 Node.js 侧脚本向 Broker 发布主题验证链路。

```mermaid
flowchart TD
    ErrorStart["MQTT 连接反复重试"] --> CheckConfig["检查 Broker 地址和端口"]
    CheckConfig --> LocalBroker["用 mosquitto 或 aedes 启动本地 Broker"]
    LocalBroker --> Publish["用 Broker 客户端发布测试主题"]
    Publish --> BackendLog["查看后端日志"]
    BackendLog --> FixOrForward{"问题是否在配置?"}
    FixOrForward -->|是| FixConfig["修正配置并重连"]
    FixOrForward -->|否| CheckNetwork["检查 Docker、防火墙、用户名密码"]
```

**图表来源 **
- [ingest.py:120-170](../../../../server/ingest.py#L120-L170)
- [ingest.py:300-330](../../../../server/ingest.py#L300-L330)
- [app.py:232-270](../../../../server/app.py#L232-L270)
- [mosquitto.conf:1-99](../../../../deploy/mosquitto/mosquitto.conf#L1-L99)

**Section sources**
- [ingest.py:120-170](../../../../server/ingest.py#L120-L170)
- [app.py:232-270](../../../../server/app.py#L232-L270)

### 症状：WebSocket 客户端过多造成广播开销上升

**表现**

- 单条消息被多次序列化发送到所有连接。
- 前端任务数量随连接数增加。
- 事件队列积压。
- 遥测看起来正常，但高频 `state` 或 `alarm` 变慢。

**分析与建议**

- `ClientQueue` 默认只保留最多一条遥测，这对高吞吐环境是合理的，可降低冗余。
- 普通事件最大长度为 8，超出后会丢弃旧普通事件；这是为了避免无限积压。
- 广播是 N×M 模型：N 个消息 × M 个连接。
- 如果只有一块大屏，应限制 WebSocket 连接数量。
- 如果要支持更多客户端，建议考虑：
  - 只在必要时广播低频事件。
  - 增加后端分片或反向代理缓冲。
  - 对 `alarm`、`state` 做聚合后再广播。
  - 把高频遥测直接交给前端独立连接或专用通道。

```mermaid
flowchart TD
    HighFanout["大量 WS 连接"] --> Broadcast["每条事件 N 次 call_soon_threadsafe"]
    Broadcast --> Consumer["每个连接一次 get + send_json"]
    Consumer --> Load["CPU、内存、任务数增加"]
    Load --> Impact{"是否出现延迟或丢事件?"}
    Impact -->|是| ReduceConnections["限制连接数量或合并主题"]
    Impact -->|否| Monitor["继续监控队列和广播指标"]
```

**图表来源 **
- [ingest.py:24-100](../../../../server/ingest.py#L24-L100)
- [app.py:470-567](../../../../server/app.py#L470-L567)

**Section sources**
- [ingest.py:24-100](../../../../server/ingest.py#L24-L100)
- [app.py:470-567](../../../../server/app.py#L470-L567)

## 结论

`ingest.py` 实现了一个轻量但边界清晰的 MQTT→WebSocket 实时桥接：

- 它对外屏蔽了 paho-mqtt 的事件循环和版本差异。
- 它用 Hub 和每个连接的 ClientQueue 解耦了消息生产和前端消费。
- 它对消息解析和业务处理提供了健壮的错误隔离，确保个别坏消息不会破坏 Broker 事件线程。
- 它为上层接口提供了统一的命令通道，同时对连接状态、站点前缀和边缘在线性做了封装。

在实际部署中，最常见的故障来自主题前缀不一致、Broker 地址不可达和前端连接规模过大。使用 mosquitto 或 aedes 做本地验证可以快速缩小问题范围；一旦 Broker 连通性确认，再逐步排查边缘 Agent 的主题发布和后端的 `site` 配置。