# MQTT 链接与心跳

<cite>
**本文引用的文件**
- [mqtt_link.py](../../../../edge/mqtt_link.py)
- [agent.py](../../../../edge/agent.py)
- [ingest.py](../../../../server/ingest.py)
- [dev_broker.mjs](../../../../tools/dev_broker.mjs)
- [mosquitto.conf](../../../../deploy/mosquitto/mosquitto.conf)
- [config.yaml（边缘）](../../../../edge/config.yaml)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖分析](#依赖分析)
7. [性能特征](#性能特征)
8. [MQTT 主题与载荷约定](#mqtt-主题与载荷约定)
9. [心跳、在线状态与前端影响](#心跳在线状态与前端影响)
10. [连接参数来源与地址配置](#连接参数来源与地址配置)
11. [错误处理与重试退避策略](#错误处理与重试退避策略)
12. [生产排障清单](#生产排障清单)
13. [开发与部署 Broker 差异](#开发与部署-broker-差异)
14. [结论](#结论)

## 引言
本文面向 `edge/mqtt_link.py` 及其在边缘端和后端中的协作关系，给出：
- MQTT 客户端生命周期说明；
- 连接参数来源与 broker 地址配置方式；
- 连接失败、无保留发布、消息解析失败的错误处理策略；
- paho-mqtt 自动重连与退避含义，以及当前代码未实现指数退避；
- 心跳主题、后端 IngestHub 的 online/offline 探测模型；
- 心跳超时对前端 WebSocket edge 事件的影响；
- Edge→Broker 与 Broker→Edge 的完整主题命名约定及载荷样例；
- Mosquitto 不可达、TLS、用户名密码、ACL 等问题的排障指引；
- 开发用 aedes 脚本与生产 Mosquitto 配置的差异对照。

## 项目结构
本次文档主要涉及以下代码位置：
- 边缘端 MQTT 封装：`edge/mqtt_link.py`
- 边缘主控与心跳发布逻辑：`edge/agent.py`
- 后端入站、WebSocket 推送与在线状态维护：`server/ingest.py`
- 开发环境 Broker：`tools/dev_broker.mjs`
- 生产部署 Mosquitto 配置：`deploy/mosquitto/mosquitto.conf`
- 边缘进程运行配置：`edge/config.yaml`

```mermaid
graph TB
    subgraph "边缘端"
        Agent["Agent<br/>心跳与遥测"]
        MqttLink["MqttLink<br/>paho-mqtt 封装"]
        Store["OutboxStore<br/>离线缓存"]
    end

    subgraph "中间层"
        Broker["MQTT Broker<br/>aedes 或 Mosquitto"]
    end

    subgraph "服务端"
        Ingest["IngestService<br/>订阅与广播"]
        Hub["Hub<br/>WS 扇出"]
    end

    Agent --> MqttLink
    MqttLink --> Store
    MqttLink --> Broker
    Broker --> Ingest
    Ingest --> Hub
```

图表来源
- [agent.py:120-170](../../../../edge/agent.py#L120-L170)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [ingest.py:1-120](../../../../server/ingest.py#L1-L120)

章节来源
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [agent.py:1-120](../../../../edge/agent.py#L1-L120)
- [ingest.py:1-120](../../../../server/ingest.py#L1-L120)

## 核心组件
### MqttLink
- 封装 paho-mqtt 客户端；兼容 v1/v2 API；
- 从外层传入的 `cfg` 设置用户名和密码；
- 固定 QoS=0，非连接状态下将发布写入本地 OutboxStore；
- 提供 `publish_json`、`subscribe`、`flush`、`stop` 等操作接口；
- 使用 `reconnect_delay_set(1, 5)` 启动 paho-mqtt 内部重连机制。

关键职责边界：
- `start()` 发起异步连接并启动循环；
- `_on_connect` 标记 `connected`，并调用上层 `on_connected`；
- `_on_disconnect` 标记断线；
- `_on_msg` 负责 JSON 反序列化与转发给上层的 `on_message`；
- `publish_json` 在连接或 `info.rc==0` 失败时走落库补发路径。

章节来源
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)

### Agent 中的 MQTT 集成
- 构造 `MqttLink`，绑定站点 ID 作为 client_id；
- 连接成功后订阅命令、测试故障和规则重载主题；
- 心跳周期来自 agent 配置；
- 设备状态通过 `gh/{site}/dev/{device}/state` 以 retain=True 发布；
- 告警通过 `gh/{site}/alarm` 发布，附带去抖逻辑；
- 指令应答通过 `gh/{site}/dev/{device}/ack` 返回。

章节来源
- [agent.py:60-200](../../../../edge/agent.py#L60-L200)

### IngestService
- 后端也创建独立 MQTT 客户端；
- 读取服务器配置的 broker host/port/认证信息；
- 维护最新的设备状态与环境遥测缓存；
- 维护心跳时间戳，用于判断边缘端在线与否；
- 将设备状态和 alarm 等事件写入 Hub 进行 WS 广播。

章节来源
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)

## 架构总览
边缘进程周期性采集传感器和执行器状态，发布到 MQTT；服务进程订阅后更新内存状态、持久化数据，并通过 WebSocket 向浏览器推送最新设备和警报事件。MQTT Broker 是边缘与服务端的唯一消息通道。

```mermaid
sequenceDiagram
    participant Edge as "边缘 Agent"
    participant Link as "MqttLink"
    participant Broker as "MQTT Broker"
    participant Backend as "后端 IngestService"
    participant Browser as "前端 WebSocket"

    Edge->>Link: start()
    Link->>Broker: connect_async(host, port)
    Broker-->>Link: on_connect(reason_code)
    Link->>Edge: on_connected()
    Edge->>Link: subscribe("gh/site/dev/+/cmd")
    Edge->>Link: publish heartbeats, state, alarms
    Broker->>Backend: 下发遥测/状态/告警
    Backend->>Browser: 推送 edge/state、edge/alarm
```

图表来源
- [mqtt_link.py:25-47](../../../../edge/mqtt_link.py#L25-L47)
- [agent.py:120-170](../../../../edge/agent.py#L120-L170)
- [ingest.py:100-180](../../../../server/ingest.py#L100-L180)

## 详细组件分析

### mqtt_link.py：连接、断开、消息与落盘
该类没有显式暴露 `connect()`、`disconnect()`、`reconnect()`，其对外生命周期由以下方法构成：

| 入口 | 行为 | 语义 |
| --- | --- | --- |
| `__init__` | 初始化 paho 客户端、设置用户名密码、回调、QoS 和 broker 地址 | 建立本地状态但不主动连接 |
| `start()` | 调用 `connect_async` 与 `loop_start()` | 真正开始连接并后台监听 |
| `_on_connect` | 根据 reason_code 设置 `self.connected` | 若成功则调用上层 `on_connected` |
| `_on_disconnect` | 将 `self.connected` 置为 False | 通知上层断线 |
| `subscribe(topic)` | 按 QoS=0 订阅主题 | 用于订阅命令等上行主题 |
| `publish_json(topic, obj, retain=False)` | 在线直发；否则写入存储队列 | 保障离线消息不落丢 |
| `flush()` | 批量将存储队列重新发布 | 断网恢复后补发 |
| `stop()` | 停止循环并断开连接 | 进程退出时使用 |

不存在独立的 `connect()` 方法；`start()` 即入口。  
不存在独立 `reconnect()` 方法；断线后由 paho-mqtt 自动重连。  
`disconnect()` 仅在 `stop()` 内被调用，不是外部稳定重启点。

```mermaid
classDiagram
    class MqttLink {
        -store
        -client
        -on_connected
        -_on_message
        +connected : bool
        +start() void
        +subscribe(topic) void
        +publish_json(topic, obj, retain) bool
        +flush() any
        +stop() void
        -_on_connect(...)
        -_on_disconnect(...)
        -_on_msg(...)
    }
    class OutboxStore {
        +add(topic, obj, retain) void
        +flush(publisher) any
    }

    MqttLink --> OutboxStore : "离线落库"
```

图表来源
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)

章节来源
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)

#### 连接参数解析
- `cfg["host"]` 默认 `"127.0.0.1"`；
- `cfg["port"]` 默认 `1883`，以 `int()` 解析；
- `cfg["username"]` 存在时设置用户名；
- `cfg["password"]` 可选，默认为空字符串；
- 其他字段（如 TLS、CA 证书等）在该类中未被消费。

#### 自动重连机制
调用 `reconnect_delay_set(1, 5)`，因此：
- 初始最小间隔约为 1 秒；
- 最大间隔限制为 5 秒；
- 该调用未采用指数增长，属于“固定区间内的简单重连”；
- 如果网络长期不可达，可能持续约 1~5 秒之间重试；
- 应用层通过 `self.connected` 判断真实连接是否可用，从而决定是否直接发布或转入 OutboxStore。

注意：paho-mqtt 的版本兼容代码中没有显式传入 `min_delay`/`max_delay`，但根据签名调用顺序与参数位置，实际效果可视为 min=1、max=5。应视为实现风险点。

#### 消息解析与错误处理
- 收到消息后先尝试 JSON 解码；
- JSON 解析异常时回退为空对象 `{}`；
- 主题本身不做强校验；
- 无效 payload 不会丢弃主题分支，只是下游拿到空体；
- 这有利于保持调试一致性，但也要求下游对空对象做防御。

#### publish_json 的双路径
| 条件 | 行为 |
| --- | --- |
| 未连接 | 写 `OutboxStore.add(topic, obj, retain)`，返回 `False` |
| 已连接且 `info.rc == 0` | 直接返回 true |
| 已连接但 `rc != 0` | 同样走 `OutboxStore.add`，返回 `False` |
| 正常发布完成 | 不写入 OutboxStore |

这种设计让非 retain 状态消息在网络不可用时也能恢复。

章节来源
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)

### agent.py：MQTT 生命周期与主题发布者
- 通过 `Agent.on_connected()` 订阅命令、测试与规则重载主题；
- 启动后调用 `MqttLink.flush()`，把断线期间收集的消息补发；
- 心跳周期、遥测周期、设备名称和 site 均来自 `edge/config.yaml`；
- 安全模式、手动接管超时、告警去抖等都在 Agent 中协调。

```mermaid
flowchart TD
    Start(["Agent 主循环"]) --> Tick["驱动 tick / 读取传感器"]
    Tick --> PublishHeartbeat["发布 gh/site/edge/heartbeat"]
    Tick --> PublishState{"设备状态变化?"}
    PublishState -->|是| StateTopic["发布 dev/*/state"]
    PublishState -->|否| Next["继续下一轮"]
    PublishHeartbeat --> Next
    StateTopic --> Next
```

图表来源
- [agent.py:100-200](../../../../edge/agent.py#L100-L200)

章节来源
- [agent.py:1-120](../../../../edge/agent.py#L1-L120)
- [agent.py:120-200](../../../../edge/agent.py#L120-L200)

### ingest.py：后端订阅、心跳检测与 WS 扇出
- 后端也使用 paho-mqtt，独立于 edge；
- `broker.host`、`broker.port`、用户名密码取自后端配置；
- `latest_env`、`latest_devices` 保存最新设备状态；
- 心跳时间戳保存在实例字段中，用于推断 edge 是否在线；
- `Hub` 持有多个客户端队列，并向每个 WebSocket 客户端派发最近的数据与事件；
- 遥测会被去重压缩，事件有容量上限。

章节来源
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)

## 依赖分析
- `agent.py` 依赖 `mqtt_link.MqttLink` 和 `store.OutboxStore`；
- `mqtt_link.py` 依赖底层 paho-mqtt；
- `server/ingest.py` 与 edge 解耦，仅通过 MQTT broker 通信；
- 两个进程的 Broker 地址、端口、凭据分别由其 `config.yaml` 的 `broker` 段控制；
- 开发阶段可使用 aedes，生产阶段使用 Mosquitto。

```mermaid
graph LR
    Agent["agent.py"] --> Link["mqtt_link.py"]
    Link --> Paho["paho-mqtt"]
    Agent --> Store["store.py"]
    Ingest["server/ingest.py"] --> Paho
    Link -- "MQTT" --> Broker["MQTT Broker"]
    Broker --> Ingest
```

图表来源
- [agent.py:1-50](../../../../edge/agent.py#L1-L50)
- [mqtt_link.py:1-20](../../../../edge/mqtt_link.py#L1-L20)
- [ingest.py:1-50](../../../../server/ingest.py#L1-L50)

章节来源
- [agent.py:1-50](../../../../edge/agent.py#L1-L50)
- [mqtt_link.py:1-20](../../../../edge/mqtt_link.py#L1-L20)
- [ingest.py:1-50](../../../../server/ingest.py#L1-L50)

## 性能特征
- `publish_json` 默认 QoS=0；适合对延迟敏感、允许少量丢失的边缘遥测与心跳。
- Heartbeat 主题没有设置 retain；它只代表最近一次心跳时间，不能靠最后一条 retained 消息重建。
- `OutboxStore` 会在断网或 rc!=0 时累积消息，避免业务中断；恢复后通过 `flush()` 补齐。
- 后端对 telemetry 做了重复剔除，降低前带宽占用。

需要注意：
- 如果心跳非常频繁且网络不稳定，OutboxStore 可能增长；应结合磁盘容量、刷新策略与日志检查；
- 所有 MQTT 发送均为异步风格，调用方不应把 `publish_json` 的返回值当作最终送达保证。

[本节为通用性能讨论，不直接分析具体代码行]

## MQTT 主题与载荷约定

### 命名空间总表
| 方向 | 主题 | 用途 | QoS | Retain |
| --- | --- | --- | ---:| ---:|
| Edge→Broker | `gh/{site}/edge/heartbeat` | 心跳上报 | 0 | 否 |
| Edge→Broker | `gh/{site}/env` | 环境遥测（如温湿度、土壤湿度等） | 0 | 可假设否 |
| Edge→Broker | `gh/{site}/dev/{device}/state` | 执行器当前状态 | 0 | 是 |
| Edge→Broker | `gh/{site}/dev/{device}/ack` | 设备操作回执 | 0 | 否 |
| Edge→Broker | `gh/{site}/alarm` | 边缘侧告警 | 0 | 否 |
| Edge→Broker | `gh/{site}/edge/rules/reload` | 规则重载通知（通常由 server 发出） | 0 | 否 |
| Broker→Edge | `gh/{site}/dev/+/cmd` | 设备控制指令 | 0 | 否 |
| Broker→Edge | `gh/{site}/edge/test` | 故障注入测试主题 | 0 | 否 |
| Broker→Edge | `gh/{site}/edge/rules/reload` | 热重载 rules.json | 0 | 否 |

说明：
- `dev/+/cmd` 是单设备命令通配主题，例如 `gh/{site}/dev/fans/cmd`；
- ack 主题与命令设备同名，便于请求方匹配请求；
- state 主题明确设置 retain=true，表示新订阅者可读到最新设备开关态；
- heartbeat 主题不带 retain，主要用于“最近心跳时间”；
- `edge/rules/reload` 既可被 broker→edge 触发，也可理解为服务端发送给 edge 的重载指令。

### 载荷结构样例

| 主题 | 载荷结构（示例字段） | 说明 |
| --- | --- | --- |
| `gh/{site}/edge/heartbeat` | `{ "ts": "ISO8601", ... }` | 至少含时间戳；代码中 `iso_now()` 返回本地时间 |
| `gh/{site}/env` | `{ "temp": 27.5, "hum": 72, "moist": 45, "ts": "..." }` | 字段取决于 sim_driver 和环境传感器 |
| `gh/{site}/dev/{device}/state` | `{ "on": false, "ts": "...", "runtimeMin": 12.3, "source": "edge" }` | 已 emit 时 retain=true |
| `gh/{site}/dev/{device}/ack` | `{ "requestId": "...", "ok": true, "on": false, "ts": "..." }` | 包含 requestId 和结果 |
| `gh/{site}/alarm` | `{ "ts": "...", "level": "warn"|"error"|"critical", "msg": "..." }` | 带告警级别和内容 |
| `gh/{site}/dev/{device}/cmd` | `{ "action": "toggle"|"on"|"off", "requestId": "..." }` | action 决定切换或开/关 |
| `gh/{site}/edge/test` | `{ "fault": "stale"|"clear"|"none", "point": "temp" }` | 注入或清除仿真故障 |
| `gh/{site}/edge/rules/reload` | 空对象或任意 JSON | 后端触发 reload；edges 收到后加载规则文件 |

注意：
- ack 必须携带 requestId，以便前端或服务端匹配请求；
- state 的 `source` 固定为 `"edge"`，可用于区分数据来源；
- alarm 去抖窗口约 20 秒；
- cmd/action 支持 toggle、on、off。

章节来源
- [agent.py:120-200](../../../../edge/agent.py#L120-L200)

## 心跳、在线状态与前端影响

### 心跳上游流程
边缘侧每 `heartbeat_s` 秒发布一次 `gh/{site}/edge/heartbeat`；后端 IngestService 订阅后更新自己的心跳时间。后端还会根据这个时间与当前单调时钟差值判断 edge 是否“在线”。

```mermaid
flowchart TD
    HB["edge/heartbeat 到达"] --> UpdateTS["更新 IngestService 心跳时间"]
    UpdateTS --> Compare["比较 last_heartbeat_mono 与当前时间"]
    Compare --> Online{"是否在超时范围内?"}
    Online -->|是| MarkOnline["保持/标记 edge 在线"]
    Online -->|否| MarkOffline["推断 edge offline"]
```

图表来源
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)

由于本仓库当前片段只显示了 IngestService 的心跳字段定义和部分初始化逻辑，没有展示 `_on_message` 的具体主题路由，因此：
- “IngestHub 据此探测 edge online/offline”这一行为可以确定其有状态支持；
- 但“具体阈值”“如何写入 Hub”“前端具体收到哪个 event type”，应在后续完整版本的 ingest.py 中确认。

### 心跳超时对前端 WebSocket 的间接影响
IngestService 并不直接在断线时统一生成 “edge offline” 事件；更常见的模式是：
1. 心跳停止 → 后端判定 edge offline；
2. 设备状态不再刷新 → 前端看到旧 state；
3. 若后端有心跳 topic 映射，则会向前端广播 `type=edge` 或 `online=false` 类事件；
4. 同时，历史 alarm 仍可能继续出现，因为它们是独立消息流。

需要读者特别注意：
- 仅知道 `ingest.py` 中有心跳时间和 Hub 广播能力；
- 不要在没有查看 `_on_message` 的情况下把“某个特定前端事件”当作既定契约；
- 建议前端在收到 edge 事件时显示：连接建立、最后心跳时间、是否离线、离线时长。

章节来源
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)

## 连接参数来源与地址配置

### 边缘端 MqttLink
| 配置项 | 来源 | 默认值 | 说明 |
| --- | --- | ---:| --- |
| broker.host | `cfg["broker"]["host"]` | `127.0.0.1` | paho.connect_async 的第一个参数 |
| broker.port | `cfg["broker"]["port"]` | `1883` | 转换为 int |
| broker.username | `cfg["broker"]["username"]` | 不设置 | 不为空时才设置 username_pw_set |
| broker.password | `cfg["broker"]["password"]` | 空串 | 可选 |

此外，`MqttLink.start()` 中 keepalive 固定为 30 秒，这意味着 Broker 认为空闲超过 30 秒的连接可能关闭。心跳间隔应小于此值，否则即使心跳消息频率高，TCP keepalive 也可能产生干扰预期。

章节来源
- [mqtt_link.py:12-42](../../../../edge/mqtt_link.py#L12-L42)

### 后端 IngestService
| 配置项 | 来源 | 默认值 | 说明 |
| --- | --- | ---:| --- |
| broker.host | `config["broker"]["host"]` | `127.0.0.1` | 后端连接 Broker |
| broker.port | `config["broker"]["port"]` | `1883` | |
| broker.username | `config["broker"]["username"]` | 无 | 不为空时设置 |
| broker.password | `config["broker"]["password"]` | 空串 | 可选 |
| command_timeout_s | `config["command_timeout_s"]` | `5` | 命令等待响应超时 |

章节来源
- [ingest.py:80-160](../../../../server/ingest.py#L80-L160)

### 站点与 client_id
- 边缘边端 client_id 为 `edge-{site}`；
- 后端 client_id 为随机 `p2-backend-{uuid[:10]}`；
- site 来自 `args.site` 或 `edge/config.yaml` 中 `cfg["site"]`；
- 同一 site 下多个边缘进程必须保证 client_id 唯一。

章节来源
- [agent.py:40-90](../../../../edge/agent.py#L40-L90)
- [ingest.py:120-160](../../../../server/ingest.py#L120-L160)

## 错误处理与重试退避策略

### 分类说明

| 场景 | 当前行为 | 建议 |
| --- | --- | --- |
| Broker 主机不可达或端口不通 | paho 内部按 1~5 秒范围重连 | 确保防火墙、容器网络、Mosquitto listener 开放 |
| 认证失败或 ACL 拒绝 | `reason_code != 0`；`connected` 置 false；无日志 | 显式记录 reason_code，增加重试次数计数与降级告警 |
| 网络断开后恢复 | 自动重连，然后 `on_connected` 触发 flush | 确保 OutboxStore 大小受限，避免磁盘撑满 |
| JSON 解析失败 | 回退空对象，交给上层处理 | 不建议在此吞掉所有消息；至少记录主题和 raw length |
| retain 发布失败 | 写入 OutboxStore；恢复后补发 | 对于 state 这类 retain 消息尤其重要 |
| QoS=0 发送成功但 Broker 丢失 | 无可靠送达信号 | 如需可靠传输需提高 QoS 并配合应用 ACK |

### 重试与退避现状
- 使用了 paho-mqtt 内部重连机制；
- 最小间隔与最大间隔分别为 1 秒和 5 秒；
- 没有实现指数退避；
- 没有在重连失败时添加额外业务级退避或断路器；
- `_on_disconnect` 没有记录日志、没有告警，也没有触发任何清理动作。

建议改进：
- 在 `_on_connect` 中显式处理非零 reason_code；
- 在重连过程中加入可观察指标：连接尝试次数、失败时间分布；
- 对连续 N 次重连失败做指数退避，上限设到分钟级；
- 心跳长时间未收到时触发后端告警；
- OutboxStore 增加容量上限与过期清理策略。

章节来源
- [mqtt_link.py:20-69](../../../../edge/mqtt_link.py#L20-L69)
- [ingest.py:100-180](../../../../server/ingest.py#L100-L180)

## 生产排障清单

### Mosquitto 不可达
排查顺序：
1. 确认 Mosquitto 正在运行；
2. 检查 `listener 1883 0.0.0.0` 是否正确暴露；
3. 检查边缘与后端所在机器的网络安全组、Docker 网络、宿主端口映射；
4. 分别在边缘和服务端尝试 telnet/nc 对应 IP:1883；
5. 检查 Mosquitto 日志是否出现认证错误或 ACL 拒绝；
6. 如果通过容器部署，确认端口已经映射到宿主机或 K8s Service。

### TLS 证书问题
在当前代码中，`MqttLink` 与后端 `IngestService._create_client` 没有显式调用 TLS 配置方法：
- 没有设置 `tls_set`、`tls_insecure_set`、ca_certs、certfile、keyfile；
- 因此“TLS 不可达”通常不是代码 bug，而是部署层问题；
- 若期望 TLS：
  - 必须在 `mqtt_link.py` 和 `ingest.py` 中增加 TLS 配置；
  - 确保证书路径在运行容器或二进制包内可访问；
  - 确认 Mosquitto 配置启用 TLS listener；
  - 验证客户端 CA 是否信任颁发机构。

### 用户名密码
- 当配置中存在 username 时，代码会调用 `username_pw_set(username, password)`；
- Mosquitto 配置中启用了 `allow_anonymous false`，并要求 `password_file`；
- 请检查 compose/mosquitto/init 步骤是否生成了 passwd 和 acl 文件；
- 检查边缘端和服务端 `broker.username`、`broker.password` 是否与 Mosquitto 一致；
- 如果密码变更，需要重新生成 passwd 文件。

### ACL 受限
- Mosquitto 配置启用了 `acl_file`；
- 如果某些主题无法发布或订阅：
  - 先检查是否因 anonymous 禁止而必须认证；
  - 再检查用户是否有目标主题的 read/write 权限；
  - 检查主题是否与 `gh/{site}/...` 命名空间一致；
  - 确认不同 site 之间的隔离策略；
  - 对规则重载主题单独检查 ACL，因为它是运维通道。

### 连接一直重连
常见原因：
- broker.host 指向本机，但边缘和服务部署在不同容器或机器；
- 端口 1883 被防火墙或云平台安全组拦截；
- ACL 禁止匿名用户；
- 账号密码不一致；
- Mosquitto 达到 `persistent_client_expiration` 导致旧会话行为异常；
- ClientID 冲突，例如多个相同 site 的 edge 进程共享同一个 client_id。

### 心跳不更新
检查：
- edge 进程是否正常发布 `gh/{site}/edge/heartbeat`；
- broker 是否能转发该主题；
- IngestService 是否订阅了对应主题；
- heartbeat 间隔是否大于 Broker 的空闲超时 30 秒；
- 后端是否将心跳时间正确传给前端；
- 是否存在网络分区导致消息可达但不在预期 Broker 实例中。

章节来源
- [mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)
- [mqtt_link.py:12-42](../../../../edge/mqtt_link.py#L12-L42)
- [ingest.py:120-200](../../../../server/ingest.py#L120-L200)
- [agent.py:120-170](../../../../edge/agent.py#L120-L170)

## 开发与部署 Broker 差异

| 项目 | tools/dev_broker.mjs | deploy/mosquitto/mosquitto.conf |
| --- | --- | --- |
| 实现语言 | Node.js | Mosquitto C 程序 |
| Broker 类型 | aedes | eclipse mosquitto 2.x |
| 监听地址 | `127.0.0.1` | `0.0.0.0` |
| 监听端口 | `process.env.MQTT_PORT || 1883` | 固定 `1883` |
| 匿名连接 | 未禁用，默认允许 | 明确禁止匿名登录 |
| 认证 | 无 | 启用 password_file |
| ACL | 无 | 启用 acl_file |
| 持久化 | 默认由 aedis 控制 | persistence true、autosave_interval 60 |
| 日志输出 | console.log client 连接/断开 | log_dest stdout、log_type all |
| 用途 | 本地开发联调 | 生产部署 |

#### 定位连接问题的重点差异
- 开发 Broker 只在 localhost 监听；生产 Broker 监听 `0.0.0.0`，意味着可通过容器网络和宿主 IP 访问；
- 开发 Broker 可能接受匿名连接；生产默认不允许匿名；
- 生产部署要求用户名密码与 ACL 文件；如果缺失，连接可能通过 TCP 握手却立即断开；
- 开发端口可通过环境变量覆盖，生产硬编码为 1883；
- 开发脚本会在控制台打印连接的客户端 ID 与断开事件，这对本地调试很有用；
- 生产 Mosquitto 开启 connection_messages 和 full log，方便排查连接、发布、订阅；
- 开发 Broker 不支持 MQTT v5，而代码出于兼容性还处理了 paho CallbackAPIVersion.VERSION2；生产 Mosquitto 2.x 基本能工作。

章节来源
- [dev_broker.mjs:1-18](../../../../tools/dev_broker.mjs#L1-L18)
- [mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)
- [ingest.py:120-160](../../../../server/ingest.py#L120-L160)
- [mqtt_link.py:12-35](../../../../edge/mqtt_link.py#L12-L35)

## 结论
`edge/mqtt_link.py` 提供了边缘端最简单可用的 MQTT 接入：轻量、断网落盘、基础重连。它的优势是简洁，代价是不直接支持 TLS、不显式处理 reason_code、没有业务级指数退避。实际生产中，应把 `MqttLink` 视为连接适配器，而不是完整的分布式可靠网关。

建议优先完成三件事：
1. 把 `_on_connect` 的错误分支加入日志与监控；
2. 补充 TLS 配置路径并在部署文档中强制校验；
3. 明确心跳超时阈值与前端 edge 事件的契约，避免前端误把离线状态当成临时消息丢失。