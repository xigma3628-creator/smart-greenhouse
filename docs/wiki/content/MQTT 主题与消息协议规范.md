# MQTT 主题与消息协议规范

<cite>
**本文引用文件**   
- [智能系统-演示/edge/mqtt_link.py](../../../../edge/mqtt_link.py)
- [智能系统-演示/edge/agent.py](../../../../edge/agent.py)
- [智能系统-演示/edge/config.yaml](../../../../edge/config.yaml)
- [智能系统-演示/server/ingest.py](../../../../server/ingest.py)
- [智能系统-演示/server/app.py](../../../../server/app.py)
- [智能系统-演示/tools/dev_broker.mjs](../../../../tools/dev_broker.mjs)
- [智能系统-演示/deploy/mosquitto/mosquitto.conf](../../../../deploy/mosquitto/mosquitto.conf)
- [智能系统-演示/tools/p4_latency_ocr.py](../../../../tools/p4_latency_ocr.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构与边界](#项目结构与边界)
3. [命名约定](#命名约定)
4. [MQTT 主题与消息定义](#mqtt-主题与消息定义)
5. [端到端通信流程](#端到端通信流程)
6. [命令状态流转图](#命令状态流转图)
7. [开发与生产 Broker 行为对比](#开发与生产-broker-行为对比)
8. [运行时注意事项](#运行时注意事项)
9. [延迟测量与诊断](#延迟测量与诊断)
10. [排查清单](#排查清单)
11. [结论](#结论)

## 引言

本规范定义本项目中边缘设备（Edge Agent）与后端服务之间的 MQTT 通信协议。系统的核心目标是把传感器遥测、执行器状态、告警、心跳与控制指令统一建模为 MQTT 消息，并通过后端的 Ingest 服务桥接到 WebSocket，最终推送到浏览器前端页面。

当前实现采用统一的 site 命名空间前缀 `gh/{site}`：  
- 开发环境通常使用站点名 `gh01`。  
- 部署时可通过环境变量 `SITE` 覆盖服务器侧配置，从而隔离不同大棚的数据流。  
- 主题命名约定遵循“领域—实体—动作”的分层结构，例如设备状态位于 `dev/{id}/state`，控制命令位于 `dev/{id}/cmd`。

该协议不是无约束的纯文本格式，而是围绕 JSON payload、最小字段集、QoS=0 以及时间戳语义设计的轻量型 IoT 协议。

## 项目结构与边界

从协议角度，系统可分为四个主要参与者：

| 参与者 | 角色 | 负责协议职责 |
|---|---|---|
| Edge Agent | 边缘代理 | 采集传感器、驱动执行器、订阅命令、发布遥测和回执 |
| MQTT Broker | 消息总线 | 转发所有 `gh/{site}/*` 主题消息 |
| Server Ingest | 入站处理与广播 | 消费遥测、状态、告警、心跳，执行业务逻辑，保存数据，通过 WebSocket 分发 |
| Server App | API 与 WebSocket 入口 | HTTP API 接收控制请求，WebSocket 向前端推送实时事件 |
| Browser 前端 | 展示层 | 连接 `/ws` 查看遥测、设备状态、告警，并触发下发命令 |

```mermaid
graph TB
    Edge["Edge Agent<br/>边缘代理"] --> Broker["MQTT Broker"]
    Broker --> Ingest["Ingest Service<br/>MQTT 入站处理器"]
    Ingest --> Hub["Hub<br/>客户端队列缓冲"]
    Hub --> WS["FastAPI WebSocket /ws"]
    Client["浏览器前端"] --> WS
    Front["HTTP 前端控制器"] --> Ingest
    Client --> Front
```

**图表来源**   
- [智能系统-演示/edge/agent.py:52-113](../../../../edge/agent.py#L52-L113)
- [智能系统-演示/server/ingest.py:232-311](../../../../server/ingest.py#L232-L311)
- [智能系统-演示/server/app.py:480-567](../../../../server/app.py#L480-L567)

**章节来源**   
- [智能系统-演示/edge/agent.py:13-113](../../../../edge/agent.py#L13-L113)
- [智能系统-演示/server/ingest.py:1-199](../../../../server/ingest.py#L1-L199)
- [智能系统-演示/server/app.py:201-256](../../../../server/app.py#L201-L256)

## 命名约定

### 通用规则

- 根域名为 `gh`。
- 第二层必须是站点标识符，由边缘侧 `cfg["site"]` 或后端默认值 `gh01` 决定。
- 主题必须是小写字母、数字、下划线和斜杠组成的层级路径。
- 禁止在 device ID 中使用 MQTT 通配符字符 `/`、`+`、`#` 和控制字符 `\x00`。
- 所有 JSON payload 均为对象类型；非对象负载在后端会被忽略。

### 合法设备标识符集合

当前可控制的 actuator 类型为以下六种，且是系统中默认预期设备：

| 设备 id | 含义 | 配置名称 |
|---|---|---|
| `vents` | 顶开窗 | vents |
| `fans` | 负压风机 | fans |
| `pad` | 湿帘水泵 | pad |
| `shade` | 内遮阳 | shade |
| `lights` | LED 补光 | lights |
| `fert` | 水肥滴灌 | fert |

当 Edge Agent 收到未知设备的 `cmd` 指令时，会立即返回带 `ok=false` 的执行回执，并在日志中标记为 `unknown device`。

### 子主题总览

| 主题 | 方向 | QoS | Retain | 用途 |
|---|---:|---:|---:|---|
| `gh/{site}/env` | 边→后端 | 0 | 是 | 环境传感器遥测 |
| `gh/{site}/dev/{id}/state` | 边→后端 | 0 | 是 | 执行器状态 |
| `gh/{site}/dev/{id}/cmd` | 后端→边 | 0 | 否 | 下行控制命令 |
| `gh/{site}/dev/{id}/ack` | 边→后端 | 0 | 否 | 设备命令回执 |
| `gh/{site}/alarm` | 边→后端 | 0 | 否 | 边缘告警 |
| `gh/{site}/edge/heartbeat` | 边→后端 | 0 | 否 | 边缘心跳 |
| `gh/{site}/edge/rules/reload` | 后端→边 | 0 | 否 | 规则热载 |
| `gh/{site}/edge/test` | 后端→边 | 0 | 否 | 调试注入（不纳入正式协议） |

**章节来源**   
- [智能系统-演示/edge/agent.py:82-113](../../../../edge/agent.py#L82-L113)
- [智能系统-演示/edge/config.yaml:9-31](../../../../edge/config.yaml#L9-L31)
- [智能系统-演示/server/ingest.py:129-140](../../../../server/ingest.py#L129-L140)
- [智能系统-演示/server/app.py:250-285](../../../../server/app.py#L250-L285)

## MQTT 主题与消息定义

### 一、`gh/{site}/env` 环境遥测

这是 Edge Agent 周期性发布的核心遥测主题。每条消息描述一次周期采集到的环境采样点。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `ts` | ISO 时间字符串 | 是 | 消息生成时刻 |
| `temp` | number/null | 否 | 温度 |
| `hum` | number/null | 否 | 湿度 |
| `lux` | number/null | 否 | 光照强度 |
| `co2` | number/null | 否 | 二氧化碳 |
| `moist` | number/null | 否 | 土壤湿度 |
| `solar` | number/null | 否 | 太阳辐射或模拟太阳能输入 |
| `hour` | number/null | 否 | 小时数值 |
| `stale` | string[] | 是 | 离线或过期的关键传感器列表 |
| `safeMode` | boolean | 是 | 是否处于安全模式 |

#### 最小样例

```json
{
  "ts": "2026-01-01T12:00:00",
  "temp": 31.2,
  "hum": null,
  "lux": 620,
  "co2": null,
  "moist": 38.5,
  "solar": 0.7,
  "hour": 12.0,
  "stale": ["hum"],
  "safeMode": true
}
```

**注意**  
- Edge Agent 对所有传感器采样值允许为空。  
- `stale` 只包含当前周期被判定为超时的关键传感器；非关键传感器离线不会直接加入该数组。  
- 该主题使用 retain=true，因此新的浏览器连接可直接收到最近一次环境快照。

**章节来源**   
- [智能系统-演示/edge/agent.py:256-285](../../../../edge/agent.py#L256-L285)
- [智能系统-演示/server/ingest.py:312-335](../../../../server/ingest.py#L312-L335)

### 二、`gh/{site}/dev/{id}/state` 设备状态

每个执行器都有一个对应的 state 主题。Edge Agent 会在驱动状态变化、系统进入或退出安全模式、以及周期性刷新时发布该主题。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `on` | boolean | 是 | 设备开启状态 |
| `ts` | ISO 时间字符串 | 是 | 状态更新时间 |
| `runtimeMin` | number/null | 否 | 累计运行分钟数 |
| `source` | string | 是 | 当前值为 `edge`，表示来源是边缘侧状态机 |

#### 最小样例

```json
{
  "on": true,
  "ts": "2026-01-01T12:00:01",
  "runtimeMin": 142.3,
  "source": "edge"
}
```

**状态流转说明**  
- 手动接管结束后，设备状态可能按安全态或规则结果继续变化。  
- 互锁条件满足时，依赖设备会自动开启。  
- 连续运行超时保护可在不改变用户意图的情况下关闭设备。

```mermaid
flowchart TD
    Start["驱动状态变更"] --> UpdateState["更新 Driver.states"]
    UpdateState --> Publish["发布 dev/{id}/state<br/>retain=true"]
    Publish --> DB["后端持久化最新状态"]
    DB --> Broadcast{"是否下游消费者？"}
    Broadcast -->|是| WS["通过 WebSocket 广播 state"]
    Broadcast -->|否| End["结束"]
```

**图表来源**   
- [智能系统-演示/edge/agent.py:162-173](../../../../edge/agent.py#L162-L173)
- [智能系统-演示/server/ingest.py:336-354](../../../../server/ingest.py#L336-L354)

**章节来源**   
- [智能系统-演示/edge/agent.py:162-173](../../../../edge/agent.py#L162-L173)
- [智能系统-演示/server/ingest.py:336-354](../../../../server/ingest.py#L336-L354)

### 三、`gh/{site}/dev/{id}/cmd` 下行控制命令

该主题是后端向 Edge Agent 下达控制命令的通道。它属于“请求—回执”协议中的请求方。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `requestId` | string | 是 | 唯一请求标识符，用于匹配 ACK |
| `action` | string | 是 | 必须为 `on`、`off` 或 `toggle` |
| `ttlMs` | number | 否 | 可选 TTL；后端默认发送 5000 毫秒 |

后端还会对传入的 `device` 和 `action` 做输入校验，防止无效或危险的 MQTT 主题构造。

#### 最小样例

```json
{
  "requestId": "a1b2c3d4e5f6",
  "action": "toggle",
  "ttlMs": 5000
}
```

**章节来源**   
- [智能系统-演示/server/ingest.py:434-491](../../../../server/ingest.py#L434-L491)
- [智能系统-演示/server/app.py:267-317](../../../../server/app.py#L267-L317)

### 四、`gh/{site}/dev/{id}/ack` 执行回执

Edge Agent 在处理命令后返回 ack 主题。ACK 不一定总是成功；它可以表示成功、失败、安全拦截、未知设备或拒绝。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `requestId` | string | 是 | 回传原始请求 id |
| `ok` | boolean | 是 | 命令是否被本地接受 |
| `on` | boolean/null | 否 | 执行后的目标状态 |
| `error` | string/null | 否 | 错误原因 |
| `ts` | ISO 时间字符串 | 是 | 回执生成时刻 |

#### 最小样例

```json
{
  "requestId": "a1b2c3d4e5f6",
  "ok": true,
  "on": false,
  "ts": "2026-01-01T12:00:02"
}
```

常见错误场景：

| 场景 | ok | error | on |
|---|---:|---|---|
| 普通成功 | `true` | 无 | 实际目标状态 |
| 未知设备 | `false` | `unknown device` | 无 |
| 安全态拦截 | `false` | `safety interlock` | 当前状态 |
| 重复告警抑制或空回执 | 取决于 Edge 处理 | 可能无 | 可能无 |

**章节来源**   
- [智能系统-演示/edge/agent.py:134-161](../../../../edge/agent.py#L134-L161)
- [智能系统-演示/server/ingest.py:355-371](../../../../server/ingest.py#L355-L371)

### 五、`gh/{site}/alarm` 边缘告警

Edge Agent 主动发布的告警主题用于上报安全模式切换、互锁、超时报警、故障注入等消息。后端会将这些告警写入数据库并可触发外部通知。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `ts` | ISO 时间字符串 | 是 | 告警时间 |
| `level` | string | 是 | 告警级别，示例包括 `err`、`warn`、`info` |
| `msg` | string | 是 | 可读告警信息 |

#### 最小样例

```json
{
  "ts": "2026-01-01T12:00:05",
  "level": "err",
  "msg": "数据过期（temp,hum）→ 进入安全状态：开窗+风机+关补光"
}
```

**注意**  
- Edge 侧对同一 `msg` 告警有 20 秒内的去重抑制。  
- 后端会对 `level` 和 `msg` 做字符串转换，保证能写入数据库。

**章节来源**   
- [智能系统-演示/edge/agent.py:175-182](../../../../edge/agent.py#L175-L182)
- [智能系统-演示/server/ingest.py:355-370](../../../../server/ingest.py#L355-L370)

### 六、`gh/{site}/edge/heartbeat` 心跳

心跳用于判断 Edge Agent 是否在线、是否处于安全模式、是否有离线传感器、是否存在手动接管，以及出站缓冲积压。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `ts` | ISO 时间字符串 | 是 | 心跳生成时间 |
| `uptimeS` | integer | 是 | Edge Agent 启动后的运行秒数 |
| `mode` | string | 是 | `safe` 或 `auto` |
| `stale` | string[] | 是 | 当前过期的关键传感器列表 |
| `overrides` | integer | 是 | 仍有手动接管权限的设备数量 |
| `pending` | integer | 是 | 尚未成功发布的缓存消息数量 |
| `delivered` | integer | 是 | 已成功发往 Broker 的缓存消息数量 |

#### 最小样例

```json
{
  "ts": "2026-01-01T12:00:03",
  "uptimeS": 3120,
  "mode": "auto",
  "stale": [],
  "overrides": 0,
  "pending": 0,
  "delivered": 1045
}
```

后端根据 `edge_timeout_s` 阈值判断在线性。如果心跳长时间未到达，`/api/overview` 中的 `edge.online` 为 `false`。

**章节来源**   
- [智能系统-演示/edge/agent.py:286-299](../../../../edge/agent.py#L286-L299)
- [智能系统-演示/server/ingest.py:372-392](../../../../server/ingest.py#L372-L392)

### 七、`gh/{site}/edge/rules/reload` 规则热载

该主题允许后端热重载 Edge 的自动化规则。Edge Agent 在连接建立后订阅该主题；Broker 通过 Ingest 的 `publish_rules_reload` 发送携带时间戳的对象负载。

#### 字段定义

| 字段 | 类型 | 必填 | 含义 |
|---|---|---:|---|
| `ts` | ISO 时间字符串 | 是 | 后端下发时间 |

#### 最小样例

```json
{
  "ts": "2026-01-01T12:01:00"
}
```

Edge 加载成功后会重建 `RulesEngine`；若加载失败，会记录一条告警而不是崩溃。

**章节来源**   
- [智能系统-演示/edge/agent.py:88-105](../../../../edge/agent.py#L88-L105)
- [智能系统-演示/server/ingest.py:393-412](../../../../server/ingest.py#L393-L412)

## 端到端通信流程

### 遥测与告警：边→Broker→Ingest→WebSocket→浏览器

```mermaid
sequenceDiagram
    participant Edge as "Edge Agent"
    participant Broker as "MQTT Broker"
    participant Ingest as "Ingest Service"
    participant WS as "WebSocket /ws"
    participant Browser as "浏览器前端"

    Edge->>Broker: "gh/{site}/env"<br/>{"ts","temp","hum","moist","safeMode",...}
    Broker-->>Ingest: 路由到 gh/+/#
    Ingest->>Ingest: 存入数据库并评估告警
    Ingest->>WS: {type:"telemetry", data:...}
    WS-->>Browser: JSON 遥测事件
```

**图表来源**   
- [智能系统-演示/edge/agent.py:256-272](../../../../edge/agent.py#L256-L272)
- [智能系统-演示/server/ingest.py:312-335](../../../../server/ingest.py#L312-L335)
- [智能系统-演示/server/app.py:506-537](../../../../server/app.py#L506-L537)

### 控制命令：后端→MQTT→Edge→驱动→ACK→后端事件→前端 pending 变化

```mermaid
sequenceDiagram
    participant Front as "浏览器前端"
    participant API as "Server App POST /api/cmd"
    participant Ingest as "Ingest Service"
    participant Broker as "MQTT Broker"
    participant Edge as "Edge Agent"
    participant Driver as "SimDriver/物理驱动"
    participant WS as "WebSocket /ws"

    Front->>API: POST /api/cmd {device, action}
    API->>Ingest: send_command(device, action)
    Ingest->>Broker: gh/{site}/dev/{id}/cmd
    Broker-->>Edge: 分发 cmd
    Edge->>Edge: apply_command()
    Edge->>Driver: set_state(dev, target)
    Edge->>Broker: gh/{site}/dev/{id}/ack
    Broker-->>Ingest: 分发 ack
    Ingest->>Ingest: 匹配 requestId 完成 Future
    Ingest->>WS: 广播 state/alarm 等事件
    WS-->>Front: 前端看到 pending→resolved/timeout
```

**图表来源**   
- [智能系统-演示/server/app.py:454-479](../../../../server/app.py#L454-L479)
- [智能系统-演示/server/ingest.py:434-491](../../../../server/ingest.py#L434-L491)
- [智能系统-演示/edge/agent.py:116-161](../../../../edge/agent.py#L116-L161)

## 命令状态流转图

这个状态图描述的是“一个命令从后端发起，到前端 UI 中 pending 标记消解”的生命周期。

```mermaid
stateDiagram-v2
    [*] --> Pending : "POST /api/cmd"
    Pending --> ResolvedOk : "dev/{id}/ack 中 ok=true"
    Pending --> ResolvedRejected : "dev/{id}/ack 中 ok=false"
    Pending --> TimedOut : "command_timeout_s 内无 ACK"
    ResolvedOk --> Idle : "UI 显示设备新状态"
    ResolvedRejected --> Idle : "UI 显示拒绝原因"
    TimedOut --> Idle : "UI 提示超时"
```

### 状态含义

| 状态 | 触发条件 | 用户界面影响 |
|---|---|---|
| `Pending` | 后端将命令放入 `_pending` 并等待 future | 按钮或卡片显示“正在执行”等 pending 标识 |
| `ResolvedOk` | 收到匹配的 ACK，且 `ok=true` | pending 解除并刷新设备状态 |
| `ResolvedRejected` | 收到匹配的 ACK，但 `ok=false` | pending 解除并显示拒绝原因 |
| `TimedOut` | `asyncio.wait_for` 超过 `command_timeout_s` | pending 解除并返回 504 或前端错误提示 |

**图表来源**   
- [智能系统-演示/server/ingest.py:434-491](../../../../server/ingest.py#L434-L491)
- [智能系统-演示/server/app.py:454-479](../../../../server/app.py#L454-L479)

**章节来源**   
- [智能系统-演示/server/ingest.py:147-167](../../../../server/ingest.py#L147-L167)
- [智能系统-演示/server/ingest.py:434-491](../../../../server/ingest.py#L434-L491)

## 开发与生产 Broker 行为对比

### Aedes 开发用 Broker

`tools/dev_broker.mjs` 是一个基于 aedes 的最简 MQTT broker，仅绑定本机 `127.0.0.1`。

| 特性 | Aedes 开发 Broker |
|---|---|
| 监听地址 | `127.0.0.1` |
| 认证 | 无用户名密码检查 |
| ACL | 无 |
| 持久化 | 默认不启用文件系统持久化 |
| 日志输出 | 仅记录 client 接入与断开 |
| 适用阶段 | P1 单机联调 |

该 Broker 没有 ACL、持久化、连接消息或队列限制配置，适合快速验证 Edge 与后端能否连接到默认端口。

**章节来源**   
- [智能系统-演示/tools/dev_broker.mjs:1-18](../../../../tools/dev_broker.mjs#L1-L18)

### Mosquitto 部署配置

部署目录下使用 eclipse-mosquitto 2.x，明确启用认证、ACL、持久化、连接消息等生产相关能力。

| 特性 | Mosquitto 部署 Broker |
|---|---|
| 监听地址 | `0.0.0.0:1883` |
| 认证 | `allow_anonymous false`，需要密码与 ACL |
| 持久化 | `persistence true`，默认自动保存，保留客户端会话最多 7 天 |
| ACL | `acl_file` 指定访问控制文件 |
| 最大队列消息 | `max_queued_messages 10000` |
| 并发飞行消息 | `max_inflight_messages 20` |
| retain 支持 | 启用 |
| 连接消息 | `connection_messages true` |
| 日志 | 输出全部日志到标准输出 |

| 比较项 | Aedes 开发 Broker | Mosquitto 生产 Broker |
|---|---|---|
| 安全性 | 低 | 高 |
| 是否保留 Retained Message | 不确定，取决于构建 | 明确启用 |
| 是否保留客户端会话 | 未配置 | 保留 7 天 |
| 可观察性 | 简单接入日志 | 全量日志 + 连接消息 |
| 扩展性 | 单机调试 | 更适合容器化部署 |
| 与当前代码兼容方式 | 空用户名密码 | 需要提供 passwd/acl |

由于应用侧目前默认以空用户名密码连接 broker，部署时若启用 ACL 和密码，需要确保 compose 初始化脚本正确生成认证文件，否则后端和边缘都无法连接。

**章节来源**   
- [智能系统-演示/deploy/mosquitto/mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)
- [智能系统-演示/server/ingest.py:118-145](../../../../server/ingest.py#L118-L145)
- [智能系统-演示/edge/mqtt_link.py:8-30](../../../../edge/mqtt_link.py#L8-L30)

## 运行时注意事项

### QoS

所有协议主题均使用 QoS 0：

- `MqttLink.publish_json` 始终使用 `qos=0`。
- `IngestService._on_connect` 订阅主题为 `qos=0`。
- 下行命令主题也使用 `qos=0`。

这意味着消息至少一次、至多一次的语义无法得到 Broker 或客户端库级别的保证。系统在边缘侧使用 OutboxStore 进行断网落库、连接恢复补发；但在后端与 Edge 之间的单次传输上仍不应假设必达。

### 心跳间隔

边缘侧心跳并非每个采集周期都发送，而是按照心跳间隔换算出的 tick 计数触发。

| 配置项 | 默认值 | 说明 |
|---|---:|---|
| `agent.publish_interval_s` | 2 | 主循环周期 |
| `agent.heartbeat_s` | 10 | 心跳间隔 |
| 实际心跳频率 | 约每 5 个周期一次 | 即 `tick_count % max(1, int(hb_interval / interval)) == 0` |

如果 `publish_interval_s=2` 且 `heartbeat_s=10`，则约 10 秒产生一次心跳。

```mermaid
flowchart TD
    Tick["主循环 tick"] --> Check{"tick_count 能被心跳步长整除？"}
    Check -->|是| SendHB["发布 edge/heartbeat"]
    Check -->|否| NextTick["继续下一个采集周期"]
    SendHB --> NextTick
```

**图表来源**   
- [智能系统-演示/edge/agent.py:272-285](../../../../edge/agent.py#L272-L285)

### 断线重连

Edge 与后端都使用 paho-mqtt，并设置最小 1 秒、最大 5 秒的重连间隔。

| 组件 | 断线行为 |
|---|---|
| Edge MqttLink | 断开后设置 `connected=False`，paho 后台尝试重连；连接成功后重新触发 `on_connected` |
| Edge Store | 连接不可用时消息写入 OutboxStore |
| Server Ingest | 断开后设置 `connected=False`；停止时清除 pending futures |
| Broker | Mosquitto 重启时可利用 retain 和 retained 消息恢复部分状态 |

### 出站缓冲与补发

Edge Agent 的 `MqttLink.publish_json` 在以下情况把消息写入 `store`：

- MQTT 未连接。
- publish 返回失败码。

连接恢复后调用 `flush`，按发布者回调顺序批量重试。

| 指标 | 含义 |
|---|---|
| `pending` | 待补发消息数量 |
| `delivered` | 已发布成功的历史数量 |
| `send()` 返回值 | 本次 flush 成功发送的数量与剩余数量 |

### 命令超时

后端命令超时使用 `command_timeout_s`，上限为 5 秒，下限为 0.1 秒。

| 结果字段 | 含义 |
|---|---|
| `publish_failed` | MQTT publish 返回失败 |
| `timeout` | 未在时间内收到 ACK |
| `ack_ok` | 收到 ACK 且 `ok=true` |
| `ack_rejected` | 收到 ACK 且 `ok=false` |

如果超时，`send_command` 返回 `None`，HTTP API 返回 504；如果 broker 完全不可连接，返回 503。

**章节来源**   
- [智能系统-演示/edge/mqtt_link.py:8-47](../../../../edge/mqtt_link.py#L8-L47)
- [智能系统-演示/server/ingest.py:147-170](../../../../server/ingest.py#L147-L170)
- [智能系统-演示/server/ingest.py:434-491](../../../../server/ingest.py#L434-L491)

## 延迟测量与诊断

延迟测量在本仓库中与测试工具和前端 OCR 识别相关，而不是由 Edge/MQTT 消息本身携带端到端 RTT。

`tools/p4_latency_ocr.py` 主要用于截图式自动化验证：截取屏幕区域后进行文字识别、模板匹配和时间字段抽取。它在延迟相关验证中的作用是辅助读取 UI 上已经绘制的时间、时钟或延时信息，并把结构化结果写出给上层测试脚本。

| 工具职责 | 输入 | 输出 |
|---|---|---|
| `p4_latency_ocr.py` | 图像 + OCR 元数据 | 标准化文本、OCR 评分、模板匹配结果 |
| 时间模板匹配 | 源画面时间区域、参考时间区域 | 校验时间格式是否正确 |
| 自动化测试 | OCR 结果 + 基准期望 | 计算或判断 P4/P5 场景下的可视延迟是否符合预期 |

在实际诊断链路中，建议结合以下时间信号：

| 时间来源 | 精度 | 用途 |
|---|---|---|
| 后端 HTTP 响应时间 | HTTP 层 | 衡量 API 到前端异步响应的可见耗时 |
| Edge Agent 采集 `ts` | Edge 时间 | 衡量遥测数据陈旧度 |
| Edge 心跳 `ts` | Edge 时间 | 衡量心跳新鲜度 |
| WebSocket 发送顺序 | 后端调度时序 | 估算后端事件处理与广播耗时 |
| 屏幕时间截图 | 低精度 | 配合 OCR 做人工确认的端到端可视化延迟证据 |

```mermaid
flowchart TD
    Screenshot["录制或截图前端界面"] --> Crop["裁剪时间与延时区域"]
    Crop --> OCR["调用 Windows OCR 或模板匹配"]
    OCR --> Normalize["规范化中文标点与数字"]
    Normalize --> ParseClock["解析时间与时钟字段"]
    ParseClock --> Validate["校验时间格式"]
    Validate --> Output["输出 JSON 评测结果"]
```

**图表来源**   
- [智能系统-演示/tools/p4_latency_ocr.py:1-120](../../../../tools/p4_latency_ocr.py#L1-L120)

**章节来源**   
- [智能系统-演示/tools/p4_latency_ocr.py:1-200](../../../../tools/p4_latency_ocr.py#L1-L200)

## 排查清单

### 1. 后端收不到遥测

| 排查步骤 | 操作 | 期望结果 |
|---|---|---|
| 检查 Broker 连通性 | 查看 `/api/health` 的 `mqtt` 字段 | `up` |
| 确认站点名称 | 比较 Edge `site` 与后端默认 `site` | 两者一致 |
| 订阅测试主题 | 使用 mqtt 客户端订阅 `gh/{site}/env` | 应能看到周期消息 |
| 检查 Edge heartbeat | 查看 `/api/overview.edge` | `online` 应为 `true` |
| 检查 OutboxStore | 查看 Edge heartbeat 中 `pending` | 不应持续增长 |
| 查看后端日志 | 搜索 MQTTPython MQTT client is not connected 或类似报错 | 定位 Broker 网络或认证问题 |

### 2. 命令无 ACK

| 现象 | 可能原因 | 处置 |
|---|---|---|
| HTTP 504 | 后端在 `command_timeout_s` 内未收到 `ack` | 检查 Edge 是否运行、是否订阅 `dev/+/cmd` |
| HTTP 503 | Broker 不可连接 | 启动 Mosquitto/aedes，确认端口 1883 |
| 回执存在但 `ok=false` | 设备名错误或安全态拦截 | 检查 `error` 字段 |
| 只有 `dev/state` 更新但没有 `ack` | ACK 未到达后端 pending 表 | 检查 ack 主题、requestId 是否与命令一致 |

### 3. 前端按钮一直 pending

| 原因 | 表现 | 修复思路 |
|---|---|---|
| ACK 超时 | 前端状态永远无法清理 pending | 增大 `command_timeout_s` 或排查 Edge 负载 |
| ACK 被拒 | 前端看到命令结果但失败 | 检查安全模式、互锁、设备名 |
| Heartbeat 中断 | 后端认为 Edge 离线 | 检查心跳、reconnect、进程存活 |
| WebSocket 断连 | 前端丢失事件 | 检查后端 `/ws`、CORS、反向代理 |

### 4. 心跳异常或误判离线

| 指标 | 健康范围 | 关注点 |
|---|---:|---|
| `uptimeS` | 应持续增长 | 判断 Edge 是否重启 |
| `stale` | 通常为 `[]` | 检测关键传感器是否离线 |
| `mode` | `auto` 或 `safe` | 解释为何 Edge 强制关闭执行器 |
| `ageS` | 小于 `edge_timeout_s` | 当前默认 30 秒 |
| `pending` | 短期波动正常 | 持续增加表示 Broker 或网络有问题 |
| `delivered` | 单调递增或稳定 | 确认历史补发已完成 |

### 5. 开发与 Mosquitto 配置差异导致的连接失败

| 症状 | 开发 broker | 部署 Mosquitto |
|---|---|---|
| 空用户名能连接 | 可以 | 需关闭 `allow_anonymous false` 或创建用户 |
| Retained 状态丢失 | 重启后消失 | Mosquitto 默认保留 |
| 客户端重新连接后收到上次状态 | 可能没有 | Mosquitto 可凭 retain/会话恢复 |
| 生产日志不足 | 输出少 | Mosquitto 打开 `log_type all` |
| 资源占用不可控 | 受 Node 运行时约束 | Mosquitto 有消息队列与 inflight 限制 |

**章节来源**   
- [智能系统-演示/server/app.py:318-358](../../../../server/app.py#L318-L358)
- [智能系统-演示/server/app.py:454-479](../../../../server/app.py#L454-L479)
- [智能系统-演示/server/ingest.py:372-392](../../../../server/ingest.py#L372-L392)
- [智能系统-演示/edge/mqtt_link.py:8-69](../../../../edge/mqtt_link.py#L8-L69)

## 结论

该 MQTT 协议围绕极简的 JSON payload、固定的 `gh/{site}` 命名空间和 QoS=0 设计，优先保证边缘侧稳定性与实现复杂度可控。Edge Agent 承担传感器聚合、本地安全策略、执行器驱动和回执生成；后端 Ingest 承担消息分类、数据库持久化、业务报警和 WebSocket 广播；浏览器则通过 `/ws` 消费这三类事件：遥测、设备状态和告警。

对于部署和运维，最关键的不是主题数量，而是以下六个维度：

1. **站点一致性**：Edge 与后端必须使用相同的 `site`。
2. **心跳时效**：确保 `heartbeat` 的 `ageS` 小于 `edge_timeout_s`。
3. **命令闭环**：每次控制都能以 `ack`、超时或错误结果结束。
4. **断网容错**：Edge 的 `pending` 在恢复后应清空。
5. **Broker 安全**：开发用 aedes 可跳过鉴权，但生产 Mosquitto 必须启用认证、ACL、持久化并审查配置。
6. **延迟证据**：用 WebSocket 事件时序、Edge 心跳时间和前端 OCR 截图共同佐证端到端表现。