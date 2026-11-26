# WebSocket 实时协议参考

<cite>
**本文引用的文件**
- [src/live.js](../../../../src/live.js)
- [server/app.py](../../../../server/app.py)
- [server/ingest.py](../../../../server/ingest.py)
- [server/auth.py](../../../../server/auth.py)
</cite>

## 目录
1. [引言](#引言)
2. [协议总体结构](#协议总体结构)
3. [连接建立与鉴权流程](#连接建立与鉴权流程)
4. [服务端推送事件类型](#服务端推送事件类型)
5. [客户端上行控制命令](#客户端上行控制命令)
6. [重连策略与延迟计算](#重连策略与延迟计算)
7. [队列、广播与丢帧行为](#队列广播与丢帧行为)
8. [调试方式与示例](#调试方式与示例)
9. [与 LiveEngine 的契约关系](#与-liveengine-的契约关系)
10. [故障排查](#故障排查)
11. [结论](#结论)

## 引言
本文件定义本仓库中 /ws WebSocket 实时协议的完整实现参考。该协议用于前端实时大屏订阅温室环境的遥测数据、设备状态、边缘边缘心跳和告警消息，并通过 REST /api/cmd 向后端下发设备控制命令；前端同时维护自己的 `LiveEngine` 实例来统一处理连接、重连、历史数据和规则评估。

本协议是前端 `LiveEngine`（文件：[src/live.js](../../../../src/live.js)）的直接契约。新增或修改设备、指标、报警类型时，需要同时更新：
- 后端 MQTT 消息处理及数据库写入；
- 后端广播到 WebSocket Hub 的消息格式；
- 前端的 `LiveEngine` 模型字段、解析逻辑、图表和日志文案。

## 协议总体结构
WebSocket 通道仅承载 JSON 消息，由服务端按 `type` 字段分类推送到所有已建立的连接。当前协议不定义“客户端向 /ws 发送上行消息”的上行帧格式；实际的控制命令由浏览器调用 `/api/cmd` REST API 完成。

核心方向划分如下：

| 方向 | 说明 |
|---|---|
| 服务端 → 客户端 | `telemetry`、`state`、`alarm`、`edge` 四类事件 |
| 客户端 → 服务端 | 当前实现未要求主动发送消息；连接断开即为显式终止信号 |

```mermaid
graph TB
    Browser["浏览器 / WS 客户端"]
    FE["Frontend LiveEngine<br/>src/live.js"]
    API["FastAPI 入口<br/>server/app.py"]
    AUTH["鉴权服务<br/>server/auth.py"]
    INGEST["入队广播服务<br/>server/ingest.py"]
    HUB["Hub + ClientQueue<br/>server/ingest.py"]
    MQ["MQTT Broker"]

    Browser --> FE
    FE --> API
    FE --> "REST /api/cmd"
    FE -->|ws URL| API
    API --> AUTH
    API --> HUB
    INGEST --> MQ
    INGEST --> HUB
    HUB --> FE
```

**图示来源**
- [server/app.py:477-526](../../../../server/app.py#L477-L526)
- [server/ingest.py:41-102](../../../../server/ingest.py#L41-L102)
- [server/ingest.py:400-491](../../../../server/ingest.py#L400-L491)
- [src/live.js:212-290](../../../../src/live.js#L212-L290)

**章节来源**
- [src/live.js:212-290](../../../../src/live.js#L212-L290)
- [server/app.py:477-526](../../../../server/app.py#L477-L526)
- [server/ingest.py:41-102](../../../../server/ingest.py#L41-L102)
- [server/ingest.py:400-491](../../../../server/ingest.py#L400-L491)

## 连接建立与鉴权流程

### URL、Token 与基础地址
前端从页面 URL 的 `token` query 参数获取令牌，如果没有则读取本地缓存；随后以相对路径 `/ws` 建立 WebSocket 连接，并自动将 `http(s)` 切换为对应 `ws(wss)` 协议。

| 项目 | 值 |
|---|---|
| WebSocket 路径 | `/ws` |
| 鉴权方式 | URL `token` 查询参数，或 `Authorization: Bearer <token>` 请求头 |
| 基础地址 | 与前端页面同源，或通过 `LiveEngine.apiBase` 覆盖 |
| Token 为空时的默认身份 | 当后端启用了 `auth.enabled` 时视为匿名角色 |

```mermaid
sequenceDiagram
    participant FE as "前端 LiveEngine"
    participant API as "WebSocket 端点"
    participant AUTH as "AuthService"
    participant HUB as "Hub.register()"

    FE->>FE: "从 URL query 获取 token"
    FE->>API: "连接到 /ws?token=xxx"
    API->>AUTH: "identify(token)"
    alt "鉴权启用且角色为匿名"
        API-->>FE: "关闭连接 1008"
    else "允许连接"
        API->>HUB: "register() 创建 ClientQueue"
        API->>FE: "快照 latest_env/state/alarms/edge"
        API->>FE: "接受连接并开始监听"
    end
```

**图示来源**
- [src/live.js:23-40](../../../../src/live.js#L23-L40)
- [src/live.js:212-266](../../../../src/live.js#L212-L266)
- [server/app.py:477-503](../../../../server/app.py#L477-L503)
- [server/auth.py:31-40](../../../../server/auth.py#L31-L40)

### 鉴权行为
`AuthService.identify` 的行为取决于配置项 `auth.enabled`：
- 如果禁用认证，所有连接均以“匿名”身份通过；
- 如果启用认证，只有配置中注册的有效 token 可匹配角色（例如管理员或访客）；空字符串或未知 token 都会返回匿名身份。

在 /ws 端点中，若鉴权已启用且身份为匿名，则直接关闭 WebSocket 连接，关闭码为 `1008`。此时不会接收任何实时数据。

| 场景 | 结果 |
|---|---|
| 鉴权未启用 | 任意 token 或空 token 均可连接 |
| 鉴权启用且 token 无效 | 服务端立即关闭连接 1008 |
| 鉴权启用且 token 有效 | 连接成功，并接收后续推送 |
| 已连接后刷新 token | 需要前端重建连接，因为连接期不重新校验 token |

**章节来源**
- [server/app.py:477-484](../../../../server/app.py#L477-L484)
- [server/auth.py:1-45](../../../../server/auth.py#L1-L45)

## 服务端推送事件类型

WebSocket 下行消息统一为 JSON 对象，包含顶层字段 `type`。

### telemetry
环境变量遥测推送，通常由边缘设备上报的 `gh/<site>/env` MQTT 消息驱动。

| 字段 | 类型 | 含义 |
|---|---:|---|
| `type` | `string` | `"telemetry"` |
| `data` | `object` | 环境测量数据 |
| `data.temp` | `number|null` | 温度 |
| `data.hum` | `number|null` | 湿度 |
| `data.lux` | `number|null` | 光照强度 |
| `data.co2` | `number|null` | 二氧化碳浓度 |
| `data.moist` | `number|null` | 土壤湿度 |
| `data.solar` | `number|null` | 日照相关值（由前端扩展处理） |
| `data.hour` | `number|null` | 小时时间片 |
| `data.ts` | `string` | 时间戳 |
| `data.stale` | `array` | 可能缺失的传感器名称列表 |
| `data.safeMode` | `boolean` | 安全模式标记 |

前端会在收到 `telemetry` 时更新环境变量、最近曲线和 stale 列表。该事件的语义等同于 /api/overview 返回的 `env`，但它是增量实时推送。

### state
设备状态推送，由 `gh/<site>/dev/<id>/state` MQTT 消息驱动。

| 字段 | 类型 | 含义 |
|---|---:|---|
| `type` | `string` | `"state"` |
| `data` | `object` | 设备状态对象 |
| `data.device` | `string` | 设备 ID |
| `data.on` | `boolean` | 是否处于开启状态 |
| `data.source` | `string?` | 状态来源，可选 |
| `data.ts` | `string?` | 时间戳，可选 |
| `data.runtimeMin` | `number?` | 运行时长分钟数，可选 |

注意：后端对设备状态字段做最小构造，只保留 `on/source/ts/runtimeMin`，然后在其上插入 `device` 字段再广播。这意味着如果未来新增其他属性，必须同步修改后端 `_handle_state` 的构造逻辑。

### alarm
告警推送，由 `gh/<site>/alarm` MQTT 消息驱动。

| 字段 | 类型 | 含义 |
|---|---:|---|
| `type` | `string` | `"alarm"` |
| `data` | `object` | 标准化后的告警记录 |
| `data.ts` | `string` | 告警时间戳 |
| `data.level` | `string` | 告警级别，通常为 `"info"` |
| `data.msg` | `string` | 告警消息文本 |

前端收到新告警后，会去重并以最新在前方式插入最多 50 条。

### edge
边缘机心跳与在线状态推送，由 `gh/<site>/edge/heartbeat` MQTT 消息驱动。

| 字段 | 类型 | 含义 |
|---|---:|---|
| `type` | `string` | `"edge"` |
| `data.online` | `boolean` | 边缘机是否在心跳阈值内上线 |
| `data.ageS` | `number` | 心跳距今秒数，连接初始快照也使用该值 |
| `data.heartbeat` | `object?` | 原始心跳载荷 |

初始握手阶段，服务端还会发送一次性 `edge` 消息，展示 `edge_online`、`heartbeat_age_s` 和当前 `heartbeat`。

```mermaid
flowchart TD
    Ingest["IngestService 处理 MQTT"] --> Env["environment.env"]
    Ingest --> DevState["dev.*.state"]
    Ingest --> Alarm["alarm"]
    Ingest --> Heartbeat["edge.heartbeat"]
    Env --> Broadcast["hub.broadcast({type:'telemetry',...})"]
    DevState --> Broadcast
    Alarm --> Broadcast
    Heartbeat --> Broadcast
    Broadcast --> Queue["每个连接的 ClientQueue"]
    Queue --> WS["WebSocket.send_json"]
```

**图示来源**
- [server/ingest.py:352-399](../../../../server/ingest.py#L352-L399)
- [server/ingest.py:80-102](../../../../server/ingest.py#L80-L102)

**章节来源**
- [server/app.py:488-503](../../../../server/app.py#L488-L503)
- [server/ingest.py:352-399](../../../../server/ingest.py#L352-L399)
- [src/live.js:226-266](../../../../src/live.js#L226-L266)

## 客户端上行控制命令

### WebSocket 没有 control 上行通道
源码中没有为 WebSocket 设置上行消息处理器。WS 端点的收包循环只用于检测连接是否断开：

- 接收到正常 WebSocket 关闭事件时退出循环；
- 捕获 `WebSocketDisconnect` 和 `RuntimeError`；
- 不解析 `event.data` 也不判断 `event.type` 以外的业务逻辑；
- 因此不存在文档所说的 “client sends a `control` event to /ws” 的实现。

实际的上行控制命令由前端调用 REST API：

| 项目 | 值 |
|---|---|
| 方法 | `POST` |
| 路径 | `/api/cmd` |
| Content-Type | `application/json` |
| 请求体 | `{ device, action }` |

其中：
- `device`：非空字符串，长度不超过 128，不允许包含 `/`、`+`、`#`、`\x00`；
- `action`：必须是 `on`、`off` 或 `toggle`。

前端对应代码中调用的是 `/api/cmd`，并传入 `device` 和 `action: 'on' | 'off'`。前端还维护 pending 集合防止同一设备并发操作。

```mermaid
sequenceDiagram
    participant UI as "前端界面"
    participant FE as "LiveEngine"
    participant API as "FastAPI"
    participant IN as "IngestService"
    participant DB as "审计与状态"
    participant MQ as "MQTT Broker"
    participant EDGE as "边缘设备"

    UI->>FE: "用户点击开关"
    FE->>FE: "加入 pending 集合"
    FE->>API: "POST /api/cmd {device, action}"
    API->>IN: "send_command(device, action, who)"
    IN->>DB: "写入待处理 future/requestId"
    IN->>MQ: "发布到 gh/site/dev/{id}/cmd"
    MQ-->>EDGE: "分发控制命令"
    EDGE-->>MQ: "返回 ack requestId + ok/on"
    MQ-->>IN: "分派 ACK"
    IN->>DB: "写入审计结果"
    IN-->>API: "{ok, requestId, on}"
    API-->>FE: "返回确认响应"
    FE->>FE: "移除 pending，更新设备状态"
```

**图示来源**
- [src/live.js:268-286](../../../../src/live.js#L268-L286)
- [server/app.py:242-254](../../../../server/app.py#L242-L254)
- [server/app.py:381-393](../../../../server/app.py#L381-L393)
- [server/ingest.py:448-491](../../../../server/ingest.py#L448-L491)

**章节来源**
- [server/app.py:242-254](../../../../server/app.py#L242-L254)
- [server/app.py:381-393](../../../../server/app.py#L381-L393)
- [src/live.js:268-286](../../../../src/live.js#L268-L286)
- [server/ingest.py:448-491](../../../../server/ingest.py#L448-L491)

## 重连策略与延迟计算方法
`LiveEngine.connect` 使用指数退避算法计算重连延迟：

| 重试轮次 | 延迟计算 | 上限 |
|---|---|---|
| 初始连接 | 立即尝试 | — |
| 第 1 次重连 | `1000 × 2^1 = 2000 ms` | 30 秒上限内 |
| 第 N 次重连 | `min(30000, 1000 × 2^N)` | 最大 30 秒 |

重连发生时，前端会先调用 `refreshAll()`，再执行新的 `connect()`。这样即使 WS 已断线，也能通过 HTTP 接口恢复概览、历史、报表、规则和告警等全局状态，然后再重新拉通实时链路。

| 生命周期方法 | 作用 |
|---|---|
| `start()` | 发起第一次刷新，进入连接循环 |
| `connect()` | 根据 `this.ws.readyState` 防止重复建连 |
| `onopen` | 重置 `retry=0`，设置为“实时连接” |
| `onclose` | 记录断开并安排指数退避重连 |
| `stop()` | 停止定时器、清理 `ws` 引用并设置停止标志 |
| `setToken(token)` | 更新 token 并重连 |

```mermaid
flowchart TD
    Open["连接打开"] --> ResetRetry["重置 retry=0"]
    ResetRetry --> StatusConnect["状态设为实时连接"]
    StatusConnect --> Refresh["调用 refreshAll()"]
    Close["连接关闭"] --> SetDisconnected["设置 disconnected 和断线状态"]
    SetDisconnected --> CalcDelay["delay=min(30000, 1000*2^retry)"]
    CalcDelay --> IncRetry["retry+=1"]
    IncRetry --> Wait["setTimeout(delay)"]
    Wait --> RefreshFirst["refreshAll().finally(connect)"]
```

**图示来源**
- [src/live.js:212-266](../../../../src/live.js#L212-L266)

**章节来源**
- [src/live.js:212-290](../../../../src/live.js#L212-L290)

## 队列、广播与丢帧行为

### ClientQueue 的职责
每个 WebSocket 连接通过 `Hub.register()` 得到一个独立的 `ClientQueue`。它的职责不是简单数组，而是有明确优先级和数据去重的受限缓冲：

| 状态 | 含义 |
|---|---|
| `items` | `collections.deque` 队列 |
| `telemetry_count` | 队列中尚未被消费遥测的数量 |
| `event_count` | 非 telemetry 事件数量 |
| `event_capacity` | 非 telemetry 事件容量，默认为 Hub 的 `maxsize`，通常是 8 |
| `ready` | `asyncio.Event`，用于唤醒消费者 |

### 入队语义
`put(message)` 的关键逻辑如下：

1. **如果消息类型为 `telemetry`**：
   - 先检查队列中是否存在旧的 telemetry；
   - 若有旧 telemetry，删除第一个旧 telemetry；
   - 将当前 telemetry 加入队尾；
   - 这表示服务端希望尽快推送最新的环境遥测，而不是堆积过期数据。

2. **如果消息类型不是 `telemetry`**：
   - 如果非 telemetry 事件数已达容量上限，则丢弃队首的第一个“非 telemetry 且非 edge”的事件；
   - 只有在仍有空间或删除成功后，才把新事件加入队尾；
   - `edge` 心跳事件优先于普通状态和告警事件。

3. **每次成功 put**：都设置 `ready` 事件，通知 `get()` 的消费者取出下一条消息。

```mermaid
flowchart TD
    Start["收到 broadcast 消息"] --> CheckType{"是否为 telemetry？"}
    CheckType -->|是| OldTelemetry["队首是否存在旧 telemetry？"]
    OldTelemetry -->|存在| RemoveOld["删除旧 telemetry"]
    RemoveOld --> AddTelemetry["追加新 telemetry"]
    OldTelemetry -->|不存在| AddTelemetry
    AddTelemetry --> Ready["设置 ready 事件"]
    CheckType -->|否| CapacityCheck{"event_count 是否已达容量？"}
    CapacityCheck -->|是| DropCandidate["查找第一个非 telemetry、非 edge 事件"]
    DropCandidate --> FoundDrop{"找到可丢弃事件？"}
    FoundDrop -->|是| DeleteCandidate["删除它并减少计数"]
    FoundDrop -->|否| Abort["丢弃新事件"]
    CandidateFound["无旧 telemetry 且 event_count 未满"] --> AppendEvent["追加事件"]
    DeleteCandidate --> AppendEvent
    AppendEvent --> Ready
```

**图示来源**
- [server/ingest.py:16-74](../../../../server/ingest.py#L16-L74)

### Hub 广播机制
`Hub.broadcast(message)` 遍历所有已注册的 `ClientQueue`，使用 `loop.call_soon_threadsafe` 把消息放入该连接对应的异步事件循环。这样可以避免直接从 Paho MQTT 网络线程调用 asyncio 对象。

```mermaid
classDiagram
    class ClientQueue {
        +int event_capacity
        +deque items
        +int telemetry_count
        +int event_count
        +Event ready
        +put(message)
        +get() message
    }

    class Hub {
        +int maxsize
        -dict _clients
        -threading.Lock _lock
        +register() ClientQueue
        +unregister(queue) void
        +broadcast(message) void
        +client_count int
    }

    Hub "1" --> "*" ClientQueue : "维护每个 WS 连接"
```

**图示来源**
- [server/ingest.py:16-74](../../../../server/ingest.py#L16-L74)
- [server/ingest.py:76-102](../../../../server/ingest.py#L76-L102)

### 负载过大时的丢帧行为
当后端持续高频推送遥测和大量状态、告警事件时：

- 最新的 `telemetry` 会覆盖旧的 `telemetry`，保证客户端看到的是尽量新的采样；
- 非遥测事件受容量限制，超出部分会被丢弃；
- `edge` 心跳事件具有更高优先级，不易被丢弃；
- `Broadcast` 发生在多线程环境中，如果某个 `ClientQueue` 所在的异步事件循环已结束，会触发 `RuntimeError`，然后 `Hub` 会调用 `unregister`，将该连接视为离线。

这种设计的优点是：服务端广播不会被缓慢的前端消费者阻塞；缺点是高峰期可能丢失中间态设备状态或非关键告警。

**章节来源**
- [server/ingest.py:16-74](../../../../server/ingest.py#L16-L74)
- [server/ingest.py:76-102](../../../../server/ingest.py#L76-L102)
- [server/app.py:485-526](../../../../server/app.py#L485-L526)

## 调试方式与示例

以下示例假设后端位于 `http://127.0.0.1:8080`，且 `auth.enabled=false`；若启用了认证，请先通过登录或配置获取有效 token。

| 方式 | 步骤与命令 |
|---|---|
| **浏览器 WebSocket** | 打开 `http://127.0.0.1:8080/?token=your_token`，浏览器中的 `LiveEngine` 会自动建立 `/ws?token=...` 连接并显示实时状态。打开控制台可在开发者工具 Network → WS 面板查看消息。 |
| **Python websocket-client** | 安装依赖后使用 `websocket-client` 连接 `/ws?token=<token>`，打印接收到的 `json.message['type']` 和 `json.message['data']`。 |
| **curl** | curl 无法维持真正的 WS 长连接会话，更适合调试 REST 端点：<br>- `GET http://127.0.0.1:8080/api/overview`<br>- `GET http://127.0.0.1:8080/api/history?points=temp,hum,lux,co2,moist&hours=24&step=5m`<br>- `GET http://127.0.0.1:8080/api/alarms?limit=50`<br>- `POST http://127.0.0.1:8080/api/cmd`，Body 为 `{"device":" vents","action":"on"}`，注意实际设备名需与边缘侧一致。 |

注意：
- 控制命令必须走 `/api/cmd`，不要构造假的 `/ws/control` 报文；
- 如果后端启用了 `auth.enabled=true`，请携带有效的 token，否则 WS 连接可能被立即关闭，REST API 也可能返回 `401`；
- 若 WebSocket 出现在跨域上下文，后端 CORS 中间件允许的来源匹配正则来自 `localhost` 或 `127.0.0.1`。

**章节来源**
- [server/app.py:232-239](../../../../server/app.py#L232-L239)
- [server/app.py:242-254](../../../../server/app.py#L242-L254)
- [server/app.py:381-393](../../../../server/app.py#L381-L393)
- [server/app.py:456-464](../../../../server/app.py#L456-L464)
- [server/auth.py:31-40](../../../../server/auth.py#L31-L40)

## 与 LiveEngine 的契约关系
`src/live.js` 导出的 `LiveEngine` 是该 WebSocket 协议的真正前端契约实现。其关键约定包括：

| 契约范围 | 前端行为 |
|---|---|
| `env` 指标 | 使用 `temp/hum/lux/co2/moist`，并扩展 `solar`、`hour`、`stale`、`safeMode`、`ts` |
| 设备 ID | 基于 `engine.js` 中导出的 `DEVICES`；未在已知设备列表中的 `state` 会被忽略 |
| 告警 | 使用 `normalizeAlarm(ts/level/msg)` 标准化，最多保留 50 条 |
| 边缘连接 | 根据 `edge.online` 判定边缘是否在线 |
| 控制命令 | 调用 `POST /api/cmd`，而非通过 `/ws` 发送 `control` |
| 失败提示 | 失败分支会调用 `pushEvent` 记录前端事件日志 |
| Token 管理 | 支持 `setToken` 更新 token 并重连，同时保存到 `localStorage` |

```mermaid
graph LR
    LJS["LiveEngine<br/>src/live.js"] -->|应用| ENV["环境变量 temp/hum/lux/co2/moist…"]
    LJS -->|订阅| DEV["设备 on/off/state"]
    LJS -->|订阅| ALM["告警 level/message/time/type"]
    LJS -->|订阅| EDGE["边缘 online/ageS/heartbeat"]
    LJS -->|HTTP| CMD["POST /api/cmd"]
```

**图示来源**
- [src/live.js:1-26](../../../../src/live.js#L1-L26)
- [src/live.js:226-290](../../../../src/live.js#L226-L290)

**章节来源**
- [src/live.js:1-26](../../../../src/live.js#L1-L26)
- [src/live.js:212-290](../../../../src/live.js#L212-L290)
- [server/ingest.py:352-399](../../../../server/ingest.py#L352-L399)

## 故障排查

| 症状 | 可能原因 | 处理方式 |
|---|---|---|
| WS 连接建立后立即关闭，错误码 1008 | 已启用鉴权且 token 为空或无效 | 使用 `/api/auth/login` 获取有效 token，或在浏览器 URL 中正确传参 |
| 连接稳定但没有数据 | 边缘机未上报 env、设备或 heartbeat | 检查 MQTT broker 可达性、站点名 `site` 和 topic 前缀 |
| 历史曲线有延迟 | 历史数据仍通过 HTTP `/api/history` 获取，不是 WS 实时通道 | 确认首次加载是否正常，再观察 telemetry 实时刷新 |
| 控制指令超时 | MQTT broker 不可用、边缘机未处理 ACK、或命令超时 | 查看 `/api/cmd` 返回 `504 command acknowledgement timeout` 情况 |
| 频繁重连 | 网络中断、代理断开、或 WS 回调抛出异常 | 检查浏览器网络面板、代理和服务器日志 |
| 后端负载大时丢失中间状态 | ClientQueue 非 telemetry 容量有限 | 这是预期保护行为；关注 `edge` 是否仍在，确保前端仍能恢复关键信息 |

常见错误码与含义：
- `401`：REST 层 token 无效或鉴权配置拒绝；
- `422`：请求体校验失败，例如 `device` 非法字符或过长、不支持的 history step；
- `503`：MQTT Broker 不可用；
- `504`：命令 ACK 超时无响应；
- `1008`：WebSocket 连接因身份验证失败被主动关闭。

**章节来源**
- [server/app.py:477-493](../../../../server/app.py#L477-L493)
- [server/app.py:366-393](../../../../server/app.py#L366-L393)
- [server/app.py:456-464](../../../../server/app.py#L456-L464)

## 结论
WebSocket 实时协议在本项目中是一个“轻前端、强后端”的单向广播通道：后端负责聚合 MQTT 的 environment、device state、alarm 和 edge heartbeat，并把它们发送到每个独立限队的 `ClientQueue`；前端 `LiveEngine` 负责解释这些数据、维护图表、规则命中和用户界面状态。

设计关键点可以总结为：
- 连接鉴权发生在 URL query `token` 或服务端解析请求头；
- WebSocket 只接收下行事件，不存在上行 `control` 消息；
- 控制命令通过 `POST /api/cmd` 完成，由 IngestService 转发到 MQTT 并等待 ACK；
- `telemetry` 在新数据到达时会替换旧 `telemetry`，非遥测事件受容量限制；
- 前端使用指数退避重连，最大延迟 30 秒；
- 新增设备字段、指标字段或告警字段时，必须同时修改后端序列化逻辑和前端 `LiveEngine` 的数据模型，以避免前后端契约不一致。