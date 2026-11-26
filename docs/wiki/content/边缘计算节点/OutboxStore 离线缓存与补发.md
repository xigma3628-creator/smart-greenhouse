# OutboxStore 离线缓存与补发

<cite>
**本文引用的文件**   
- [agent.py](../../../../edge/agent.py)
- [mqtt_link.py](../../../../edge/mqtt_link.py)
- [store.py](../../../../edge/store.py)
- [rules_engine.py](../../../../edge/rules_engine.py)
- [config.yaml](../../../../edge/config.yaml)
- [ingest.py](../../../../server/ingest.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与边界条件](#性能与边界条件)
8. [运维排障指南](#运维排障指南)
9. [扩展到 Redis 或 PostgreSQL](#扩展到-redis-或-postgresql)
10. [结论](#结论)

## 简介
OutboxStore 是边缘 agent 的“上行 outbox”离线缓存层。它的作用是：当 MQTT broker 不可达、发布失败、进程正在关闭，或者断网期间产生的设备状态、指令回执、告警等消息，不落盘即丢失；而应稳定写入 SQLite，待网络恢复后按主键顺序逐条补发。

需要落盘的关键数据有三类：

| 数据类别 | 为什么不能丢 | 实际入口 |
|---|---|---|
| 设备 state（如 `dev/{id}/state`） | broker 断连时新状态无法立即推送，客户端只能看到旧 retained 值 | `Agent.publish_state` 经由 `MqttLink.publish_json` |
| 指令 ack/env/ack（如 `dev/{id}/ack`） | 控制平台发出滴灌、开关窗指令后，如果 edge 未落盘回复，平台可能误判为超时、重试或长时间等待 | `Agent.apply_command` 直接调用 `mqtt.publish_json` |
| alarm/env | 温度、湿度、传感器过期、安全态切换等事件是运维审计关键信息；即使非实时回放，也不宜消失 | `Agent.alarm`、`Agent.step` 的遥测与心跳发布均通过 `mqtt.publish_json` |

当前实现中，这些路径最终都会经过 `MqttLink.publish_json`。若 `connected` 为假或底层 publish 返回失败，则把主题和载荷转为 JSON 字符串后交给 `OutboxStore.add`。

注意：alarm/env 在代码中目前并不使用 `requestId`，因此它的“幂等去重”主要依赖下游 broker 的 retain、服务端合并最新值，以及业务逻辑对同一条告警的去抖；command ack 才真正依赖 `requestId` 做请求-响应语义上的唯一性。

**章节来源**
- [agent.py:75-131](../../../../edge/agent.py#L75-L131)
- [agent.py:133-170](../../../../edge/agent.py#L133-L170)
- [agent.py:172-254](../../../../edge/agent.py#L172-L254)
- [agent.py:256-261](../../../../edge/agent.py#L256-L261)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)

## 项目结构
Edge agent 相关代码组织非常扁平：

```mermaid
graph TB
    A["edge/agent.py<br/>边缘控制主体"] --> B["edge/mqtt_link.py<br/>MQTT 连接封装"]
    A --> C["edge/rules_engine.py<br/>规则引擎"]
    A --> D["edge/drivers/sim_driver.py<br/>仿真驱动（被导入）"]
    B --> E["edge/store.py<br/>SQLite outbox 存储"]
    A --> F["broker MQTT 服务器"]
    G["server/ingest.py<br/>后端接入服务"] --> F
```

**图表来源**
- [agent.py:10-30](../../../../edge/agent.py#L10-L30)
- [mqtt_link.py:1-25](../../../../edge/mqtt_link.py#L1-L25)
- [store.py:1-12](../../../../edge/store.py#L1-L12)
- [ingest.py:1-40](../../../../server/ingest.py#L1-L40)

- `agent.py` 负责组合 `SimDriver`、`RulesEngine`、`MqttLink`、`OutboxStore`，并运行主循环 `step()`。
- `mqtt_link.py` 负责 paho-mqtt 生命周期、连接回调、订阅、发布，并把离线消息交给 `OutboxStore`。
- `store.py` 提供基于 SQLite 的最小可靠写入队列。
- `rules_engine.py` 决定期望执行器状态，不直接写 outbox，但影响指令产生频率。
- `config.yaml` 配置 broker、采样间隔、心跳周期、安全状态、actuator 列表及 outbox 数据库路径。

**章节来源**
- [config.yaml:1-41](../../../../edge/config.yaml#L1-L41)

## 核心组件

### OutboxStore：SQLite outbox 表结构
`OutboxStore.__init__` 创建两张表和一行索引：

| 对象 | 字段 | 用途 |
|---|---|---|
| `outbox` 表 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | 严格递增主键，用于定义全局发送顺序 |
| | `ts REAL` | 入队时的 Unix 时间戳 |
| | `topic TEXT` | MQTT 主题 |
| | `payload TEXT` | 已 JSON 序列化的载荷 |
| | `retain INTEGER` | 是否对应 retain 消息 |
| `delivered` 表 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | 已完成发送记录的序号 |
| | `ts REAL` | 完成记录时间 |
| | `topic TEXT` | 主题 |
| | `payload TEXT` | 原载荷 |
| `idx_outbox_ts` 索引 | 基于 `outbox.ts` | 便于按时间范围查询 pending/delivered 数量 |

关键点：

- 当前没有显式 `DELETE FROM delivered` 清理逻辑。
- 没有设置 `PRAGMA journal_mode=WAL` 或其他 WAL 显式配置。
- `limit=200` 是 `flush` 一次批处理的批次上限，不是 outbox 最大长度。
- 每条成功发送到 MQTT 的记录会先删除 outbox 行，再插入 delivered 行，最后一起 commit。

**章节来源**
- [store.py:1-58](../../../../edge/store.py#L1-L58)

### MqttLink：在线直发与离线降级
`MqttLink.publish_json` 的核心判断：

1. 若 `self.connected` 为假，直接 `store.add(topic, payload, retain)`。
2. 否则调用 `client.publish(..., qos=0)`。
3. 如果 paho 返回的返回码不等于 0，说明同步发送失败，也走 `store.add`。
4. `flush(self.publish_json)` 会把 outbox 中的消息重新喂给同一个 publish 方法。

这意味着：**同一主题在同一路径上不会重复出队**。不过，`reconnect` 后调用 `on_connected` → `flush`，而 `publish_json` 本身又是“在线直发 + 离线落库”的同一路径，所以正常流程下不会出现“第一次直发成功、第二次又入队”的分支。

**章节来源**
- [mqtt_link.py:17-69](../../../../edge/mqtt_link.py#L17-L69)

### Agent：与 outbox 的交互点
`Agent` 在以下位置使用 outbox：

- 构造时读取 `cfg["agent"]["db_path"]` 初始化 `OutboxStore`。
- `publish_state` 通过 `mqtt.publish_json` 发送 retained 设备状态。
- `apply_command` 成功后调用 `mqtt.publish_json` 发送 command ack。
- `step` 中的 env 遥测、heartbeat、周期性 device state，也都通过 `mqtt.publish_json`。
- `on_connected` 收到连接回调后主动订阅命令主题并 flush。
- heartbeat 中将 `pending` 和 `delivered` 计入监控。

`step` 主循环每隔 `publish_interval_s`（默认 2s）推进一次传感器采样、规则计算和设备状态更新。由于 outbox 只在 `publish_json` 或 `flush` 中被消费，不会干扰主循环的 CPU 耗时路径。

**章节来源**
- [agent.py:54-91](../../../../edge/agent.py#L54-L91)
- [agent.py:133-150](../../../../edge/agent.py#L133-L150)
- [agent.py:172-208](../../../../edge/agent.py#L172-L208)
- [agent.py:208-254](../../../../edge/agent.py#L208-L254)
- [agent.py:256-261](../../../../edge/agent.py#L256-L261)

### RulesEngine：规则不直接写 outbox
规则引擎返回的是期望设备值和自动滴灌启动事件，不直接访问 `OutboxStore`。它只影响 `Agent.step` 中 desired state 的计算，从而间接影响之后通过 mqtt_link 发出的 state 和 command ack。

这很好，因为它保证了“规则计算”和“outbox I/O”两个关注点解耦。

**章节来源**
- [rules_engine.py:1-55](../../../../edge/rules_engine.py#L1-L55)

## 架构总览
下图展示一次正常命令、断网、恢复后的完整链路。

```mermaid
sequenceDiagram
    participant Client as "控制平台"
    participant Broker as "MQTT broker"
    participant Link as "MqttLink"
    participant Store as "OutboxStore"
    participant Agent as "Agent/RuleEngine"

    Client->>Broker: 下发设备指令
    Broker-->>Link: 接收 cmd
    Link->>Agent: on_message(dev/id/cmd)
    Agent->>Agent: apply_command()
    Agent->>Link: publish_json(dev/id/ack)

    Note over Link,Broker: 情况 A：网络正常
    Link->>Broker: publish(qos=0)
    Broker-->>Client: ack(OK)

    alt 断网
        Link->>Store: add(topic,payload,retain)
        Store-->>Link: 本地落库成功
    end

    Note over Client,Broker: 恢复连接
    Link-->>Agent: on_connected()
    Agent->>Link: flush()
    Link->>Store: flush(publisher=publish_json)

    Store->>Store: SELECT id, topic, payload FROM outbox ORDER BY id LIMIT 200

    loop 按主键顺序
        Store->>Link: publisher(topic, payload, retain)
        alt MQTT 可发
            Link->>Broker: publish
            Store->>Store: DELETE outbox; INSERT delivered
        else 仍然失败
            Store-->>Agent: sent,count
            下一条 flush 继续尝试
        end
    end
```

**图表来源**
- [mqtt_link.py:35-69](../../../../edge/mqtt_link.py#L35-L69)
- [store.py:21-58](../../../../edge/store.py#L21-L58)
- [agent.py:75-91](../../../../edge/agent.py#L75-L91)

## 详细组件分析

### 入队流：publish_json → OutboxStore.add
当 MQTT 不可用时，任何经 `publish_json` 的消息都不会停留在内存队列里；它会直接写入 `outbox` 表并触发事务提交。这是最关键的设计保证：操作系统崩溃、Python 进程退出或 broker 重启，只要 SQLite 文件持久化，就不会丢失本次写入。

入队参数为：

| 字段 | 来源 | 含义 |
|---|---|---|
| `ts` | `time.time()` | 入队时 wall clock 时间 |
| `topic` | MQ 主题字符串 | 例如 `gh/site/dev/fert/ack` |
| `payload` | `json.dumps(payload_dict, ensure_ascii=False)` | 文本型载荷 |
| `retain` | 是否为 retain 发布 | 仅 device state 等为真 |

注意：`agent.py` 中所有直接调用的 MQTT 发布都通过 `mqtt.publish_json`，因此不必在 agent 层再单独包一层 “try-catch-then-store”。

```mermaid
flowchart TD
    Start(["调用 publish_json"]) --> Conn{"网络连接可用？"}
    Conn -->|否| Queue["调用 store.add(topic, payload, retain)"]
    Conn -->|是| TryPub["client.publish(...)"]
    TryPub --> Ok{"返回码等于 0？"}
    Ok -->|是| ReturnTrue["返回 True"]
    Ok -->|否| Queue
    Queue --> End(["调用完成"])
```

**图表来源**
- [mqtt_link.py:47-58](../../../../edge/mqtt_link.py#L47-L58)

**章节来源**
- [mqtt_link.py:40-58](../../../../edge/mqtt_link.py#L40-L58)
- [store.py:21-30](../../../../edge/store.py#L21-L30)

### 补发流：reconnect → on_connected → flush
Agent 在 `on_connected` 中订阅命令主题，然后立刻 `self.mqtt.flush()`。这里的语义是：网络刚连上，先把积压消息尽可能发出去。

`flush` 接受一个 `publisher` 函数指针，默认为 `MqttLink.publish_json`。也就是说：

- 第一次 `flush` 时如果 broker 可用，消息会被直发而不是再次入队。
- 如果某条消息的 publish 返回失败，循环立即停止，保留后续消息；下一次 flush 从下一条继续。
- 每次成功发送都删除 outbox 对应行，并向 delivered 插入记录，保证原子性。

```mermaid
flowchart TD
    FStart(["flush(publisher, limit=200)"]) --> Select["SELECT ... ORDER BY id LIMIT 200"]
    Select --> Loop{"有行？"}
    Loop -->|否| FEnd(["返回 sent, pending"])
    Loop -->|是| CallPub["publisher(topic, payload, retain)"]
    CallPub --> IsOk{"返回 OK？"}
    IsOk -->|否| StopLoop["break"]
    IsOk -->|是| Delete["DELETE outbox WHERE id=?"]
    Delete --> InsertDel["INSERT INTO delivered(ts, topic, payload)"]
    InsertDel --> Commit["commit"]
    Commit --> Loop
    StopLoop --> CountSent["累加 sent"]
    CountSent --> Loop
```

**图表来源**
- [store.py:39-58](../../../../edge/store.py#L39-L58)

**章节来源**
- [agent.py:75-91](../../../../edge/agent.py#L75-L91)
- [mqtt_link.py:56-69](../../../../edge/mqtt_link.py#L56-L69)
- [store.py:39-58](../../../../edge/store.py#L39-L58)

### 按序补发的主键排序
`OutboxStore.flush` 使用 `ORDER BY id`。由于 `id` 是自增主键，它在单进程内天然给出严格的 LIFO/FIFO 入队次序。这样可避免不同 tick 的设备状态乱序，也能让指令 ack 与其生成时间先后一致。

但它并不是“消息确认后再删除”的实现：

- 成功调用 publisher 后立即 DELETE；
- 如果 broker 在应用层返回成功，但在传输层丢失 ACK，MQTT QoS 0 不保证送达；
- outbox 已经删除；
- delivered 表也没有外部确认回写能力。

这说明：**outbox 提供的强一致性是“进程内提交成功”，而不是“MQTT 订阅者一定永久收到”**。对于本项目的 QoS 0 设计，这一差距通常由 retain、客户端重连后拉取最新 retained 状态和后端最新值覆盖机制来弥补。

**章节来源**
- [store.py:39-58](../../../../edge/store.py#L39-L58)

### 为什么不影响传感器采样和规则计算
`Agent.step()` 是一个简单的时间步进主循环：读传感器 → 规则引擎求值 → 更新执行器 → 发布 state/env/heartbeat。它不会在每一步都 flush outbox；flush 仅在连接回调中显式调用。

因此：

- 磁盘写入只发生在 `publish_json` 失败或 `flush` 时。
- `step` 中的正常发布如果在线，不走 SQLite。
- 即使 outbox 积压很多，规则引擎和传感器读取仍按 `publish_interval_s` 推进。
- heartbeat 每固定倍数 tick 上报一次 pending 与 delivered，也不会阻塞主逻辑。

这种分离使离线缓存成为辅助 I/O 通道，而不是主线延迟的主要来源。

**章节来源**
- [agent.py:180-254](../../../../edge/agent.py#L180-L254)
- [agent.py:256-278](../../../../edge/agent.py#L256-L278)

## 依赖关系分析

```mermaid
classDiagram
    class Agent {
        +step()
        +apply_command(dev, payload)
        +publish_state(dev)
        +alarm(level, msg)
        +on_connected()
    }
    class MqttLink {
        +start()
        +subscribe(topic)
        +publish_json(topic, obj, retain)
        +flush()
        +stop()
    }
    class OutboxStore {
        +add(topic, payload, retain)
        +pending()
        +delivered()
        +flush(publisher, limit)
        +close()
    }
    class RulesEngine {
        +evaluate(sensors, now_s)
    }

    Agent --> MqttLink : "发布 MQTT / 订阅命令"
    Agent --> RulesEngine : "计算期望状态"
    MqttLink --> OutboxStore : "断网落库"
```

**图表来源**
- [agent.py:45-91](../../../../edge/agent.py#L45-L91)
- [mqtt_link.py:3-69](../../../../edge/mqtt_link.py#L3-L69)
- [store.py:1-58](../../../../edge/store.py#L1-L58)
- [rules_engine.py:3-55](../../../../edge/rules_engine.py#L3-L55)

当前耦合度较低：

- Agent 同时持有 driver、rules_engine、mqtt link 和 store。
- MqttLink 只知 store 接口，不知 Agent。
- OutboxStore 只依赖 SQLite 标准库。
- RulesEngine 完全独立于网络层。

需要注意的风险：

- Agent 把自身引用传给 `MqttLink.on_connected`，并通过 `self.mqtt.flush` 回调。这构成一个弱闭环：连接恢复后，Agent 主动要求 flush。只要 flush 内部不无限递归，就能安全。
- 当前 `on_connected` 只调用 `flush`，不调用额外的 `store.delivered()` 检查或异常恢复路径。

**章节来源**
- [agent.py:54-91](../../../../edge/agent.py#L54-L91)
- [mqtt_link.py:17-39](../../../../edge/mqtt_link.py#L17-L39)

## 性能与边界条件

### 文件大小与最大队列长度
- `OutboxStore` **没有实现 outbox 最大长度限制**。
- 当前只有 `flush(limit=200)` 单次批量处理 200 条。
- `delivered` 表也没有清理策略，只会持续累积。

长期运行的生产环境建议：

| 指标 | 当前行为 | 建议扩展 |
|---|---|---|
| outbox 最大长度 | 无上限 | 达到 N（例如 5000）时丢弃最旧或拒绝入队 |
| delivered 清理 | 不清理 | 保留 T 小时，或删除前 X 条历史以释放空间 |
| 单次 flush 上限 | 200 | 保持，但应与 broker 吞吐和锁竞争评估 |
| WAL 模式 | 未显式开启 | 显式启用 WAL 减少读写锁争用 |
| 空盘保护 | 未显式检查 | 检测到磁盘满时改为只告警、停止入队 |

### 失败重试语义
- 如果 `client.publish` 返回错误，OutboxStore 会新增一行记录。
- `flush` 遇到失败的 publisher 就 break，不会立即重试整段；下一次 flush 会从剩余条目继续尝试。
- 如果 broker 一直失败，消息不会自动退避或指数重试，只是每次 flush 或连接回调时尽快试发。
- 没有按 topic、device、requestId 的分片重试；是按自增 id 顺序扫描。

这个行为适合少量断网场景；但若网络反复抖动导致反复 flush，应加上最小重试时间间隔和日志限流，以避免重复日志风暴。

### reconnect 不重复、不乱序的前提
当前实现的“不重复”前提是：

1. `on_connected` 仅在连接成功时调用。
2. `publish_json` 的 online 分支成功时不入 outbox。
3. `flush` 成功后删除 outbox，并写入 delivered。
4. 应用重启后不再从 delivered 重建 outbox（current code 不会用 delivered 恢复）。

因此，“网络恢复后收到两次 ack”一般不是因为 `OutboxStore` 把同一 id 的 outbox 行发了两遍；更可能是上层 control plane 在 edge 无响应时进行了业务级重试，或者边缘侧在断开前已经发送过 ack，而客户端只在上次窗口中未收到。

### 线程安全性
`sqlite3.connect` 传入 `check_same_thread=False`，允许跨线程访问同一连接。这在 Python 默认多线程环境下可减少连接问题，但也意味着 SQLite 操作本身要承担并发风险。

当前代码中：

- `OutboxStore.add` 和 `flush` 都没有显式互斥锁。
- `Agent.step` 在一个循环里调用 mqtt 发布。
- `MqttLink._on_msg` 可能在线程回调中调用 `on_message`，进而可能执行命令逻辑。
- 如果未来引入异步或多线程 producer/consumer，需要对 outbox 加细粒度锁或改单 writer 模型。

## 运维排障指南

### 故障场景：断网期间发出滴灌指令，恢复后收到两次 ack

#### 复现步骤
1. 停止模拟 MQTT broker，或临时修改 `edge/config.yaml` 指向不可达主机。
2. 从控制平台向 `fert`（水肥滴灌）或任一 actuators 设备下发 toggle/toggle on/off 指令。
3. 观察 edge agent heartbeat 中 pending 数量增加。
4. 恢复 broker 连接。
5. 观察 agent 日志中补发消息数量和连接日志。
6. 检查平台是否收到多条相同 `requestId` 的 ack。

#### 预期结果（基于当前实现）
- 断网阶段 ack 进入 outbox。
- 连接恢复后，Agent 订阅命令主题并 flush。
- 正常情况下每条 ack 只从 outbox 出队一次。
- 如果平台看到两条 ack，优先排查是否在 broker 未返回 ack 后，平台侧业务重试了同一指令。

#### 排查清单
- 查看 edge agent 输出中的 `[MQTT 已连接，补发缓存 N 条]`。
- 查看 heartbeat 的 `pending` 和 `delivered` 计数是否归零。
- 检查 platform 侧是否在 edge 超时时重复下发相同指令。
- 检查 MQTT broker 是否有订阅者多实例或额外转发层。
- 检查命令行输入是否被重复发送，例如 UI、脚本或测试 harness 重放。

#### 增强验证手段
建议在将来实现：

- 对 command ack/outbox 建立 `request_id_to_outbox_id` 映射。
- ack 发送成功后，除 delete outbox 外，标记该 requestId 已 ack。
- flush 前检查 delivered 中是否已有相同 requestId 的记录。
- 在 heartbeat 或健康 API 中暴露 `dup_acked` 统计。

```mermaid
flowchart TD
    RStart["收到控制平台指令"] --> CheckAck["查已处理请求表"]
    CheckAck --> Known{"之前是否已发 ack？"}
    Known -->|是| IgnoreDup["忽略重复请求"]
    Known -->|否| FlushOutbox["flush outbox"]
    FlushOutbox --> SendAck["发送 ack"]
    SendAck --> MarkDone["记录 requestId + outbox id"]
    MarkDone --> CheckRetry{"平台是否重发？"}
    CheckRetry -->|是| IgnoreDup
    CheckRetry -->|否| End["完成"]
```

[本图为概念设计图，不对应现有源码的具体实现，故不附“图表来源”]

### WAL-like 写保护失败
当前 SQLite 并未显式启用 `WAL`，也没有捕获 `sqlite3.OperationalError` 类型的 IO 异常。常见失败原因包括：

- 根分区只读且未正确设置 `ReadWritePaths`。
- 文件系统权限不足。
- 容器 volume 挂载为只读。
- 磁盘或 SD 卡出现坏块。

建议：

- 启动时对 outbox 路径进行可写探测。
- 捕获 `sqlite3.OperationalError` 或 `IOError`，并上报严重告警。
- 失败时禁止继续入队，同时切换到纯内存缓冲区，直到磁盘恢复。
- 将故障写入本地 error log，而非继续抛出导致 agent 崩溃。

### 磁盘满
当前没有任何磁盘满检测。可能表现：

- `store.add` 的 INSERT 抛出磁盘空间不足异常。
- outbox 行数停止增长。
- `pending` 不再变化。
- 后续 MQTT 发布也不再入队（如果异常未被 try/catch 包裹）。

建议：

- 在入库前检查目录磁盘使用率。
- 达到阈值时拒绝 new outbox entry 并报警。
- 优先清理 `delivered`，然后考虑丢弃最旧的 outbox。
- 不要把 outbox 放在 `/root` 或系统卷上；建议使用专用 data partition。

参考部署文档建议：SQLite WAL、edge outbox、规则和备份只写数据分区；备份必须离开 Pi 和根盘。

### SQLite 损坏
损坏可能表现为：

- `CREATE TABLE IF NOT EXISTS` 在重启后报错。
- `INSERT` 失败。
- `SELECT` 返回异常或部分数据损坏。

建议恢复流程：

1. 停止 edge agent。
2. 备份 `edge_buffer.db`。
3. 使用 `sqlite3` 工具执行 `PRAGMA integrity_check;`。
4. 若损坏，尝试 `sqlite3 db.file '.recover'`（取决于版本与构建）。
5. 若无法恢复，删除 `outbox` 与 `delivered` 表，重新初始化 schema。
6. 谨慎评估：这会清空未完成出队消息与已交付审计记录。
7. 重启 agent，观察心跳 pending/delivered。
8. 对 server 端 alarms 与 ingest 做数据对账，确定是否有断网空洞。

### 命令 ACK 重复的业务对策
由于当前 MQTT 为 QoS 0，且 delivered 表不做业务级 id 去重，平台侧也应具备幂等性：

- 对同一 `requestId` 的第二次 ack 视为重复，不二次执行业务动作。
- 平台侧对无 ack 的指令设置合理超时。
- 日志中记录 requestId、edge site、timestamp 以便溯源。

**章节来源**
- [agent.py:75-91](../../../../edge/agent.py#L75-L91)
- [agent.py:256-278](../../../../edge/agent.py#L256-L278)
- [mqtt_link.py:35-58](../../../../edge/mqtt_link.py#L35-L58)
- [store.py:21-58](../../../../edge/store.py#L21-L58)
- [config.yaml:1-41](../../../../edge/config.yaml#L1-L41)

## 扩展到 Redis 或 PostgreSQL

### 替换目标
OutboxStore 目前只提供极简接口，理想外部 adapter 应实现：

| 方法 | 职责 | 返回值 |
|---|---|---|
| `add(topic, payload, retain)` | 入队 | 成功或抛出异常 |
| `pending()` | 查询积压数量 | int |
| `delivered()` | 查询已交付数量 | int |
| `flush(publisher, limit)` | 按序取出并发送 | `(sent, remaining)` |
| `close()` | 关闭连接 | void |

### Redis 方案要点
Redis 是无事务队列的高性能替代：

- 入队：`LPUSH outbox:<site>`，同时可 `HSET meta:<msg_id> topic,payload,retain,created_at`。
- 按序出队：`RPOP outbox:<site>`，配合 `LRANGE` 或游标扫描。
- 交付记录：`SADD delivered:<site> <msg_id>`，或用 sorted set 带时间戳。
- 清理：按 created_at TTL 清理 old messages；定期 `DEL` 历史 message id。
- 事务：可使用 Lua 脚本保证弹出与元数据查询的一致。
- 容量控制：限制 list length，超过时丢弃最旧消息。
- 幂等：维护 `seen_request_ids` 去重集合，使用 Bloom filter 降低内存占用。

Redis 适合高吞吐短周期缓存，但不提供 SQL 层面的 ACID。若需要审计 delivered 明细，仍需持久化层。

### PostgreSQL 方案要点
PostgreSQL 可更接近当前 SQLite 设计：

- outbox 表增加 site、status、attempt_count、last_attempt_at、max_attempts。
- delivered 表加入 retryable、error_message。
- 使用事务包裹 DELETE outbox + INSERT delivered。
- 使用 `FOR UPDATE SKIP LOCKED` 或 job queue 模式避免锁竞争。
- 添加索引：`(topic, ts)`、`(id, status)`。
- 清理策略：定时任务删除超出 retention 的 delivered，并按 topic/timezone 归档。
- 支持重试策略：根据 attempt_count 退避重试，失败后写入 failed_outbox。

### flush 语义迁移
无论换哪种后端，flush 都必须遵循：

1. 按严格顺序选择一组尚未 delivered 的消息。
2. 对每条消息调用业务 publisher。
3. 只有 publisher 返回 true 后才标记为 delivered。
4. 失败消息保持 pending，下次再尝试。
5. 每个 batch 末尾提交事务或至少确保已删除与 delivered 写入原子。
6. 如果后端是分布式队列，需明确 leader election、checkpoint 和恰好一次补偿。

```mermaid
flowchart TD
    OStart["调度 flush"] --> Acquire["获取一批未交付消息"]
    Acquire --> Iterate{"遍历消息"}
    Iterate -->|更多| Publish["调用 publisher"]
    Publish --> Success{"成功？"}
    Success -->|是| MarkDelivered["记录 delivered"]
    Success -->|否| Backoff["延迟重试"]
    MarkDelivered --> Commit["提交事务"]
    Backoff --> Commit
    Commit --> Iterate
    Iterate -->|结束| OEnd["返回 sent, remaining"]
```

[此图为概念设计图，不对应具体源码，故不附“图表来源”]

## 结论
OutboxStore 用 minimal 的 SQLite 实现了边缘 agent 的基础离线可靠性：MQTT 不可用时设备状态、指令 ack、遥测和心跳不直接丢失；重连后按自增主键顺序补发。其核心优势是简单、易部署；代价是没有内置 outbox 长度限制、delivered 清理、WAL 显式配置、写入错误处理和真正的“业务级恰好一次”。

推荐在生产环境中逐步补充：

- outbox 容量上限与过期清理；
- delivered 审计表的历史回收；
- SQLite 异常与磁盘异常的统一捕获与降级；
- 命令 request id 的幂等追踪；
- flush 最小重试间隔与限流；
- health endpoint 暴露 pending、delivered、disk_usage、oldest_message_age。

对于更高吞吐或集群部署，可替换为 Redis 或 PostgreSQL outbox，但应保持 `add/pending/delivered/flush/close` 的内部抽象不变，以免向上层 Agent 暴露过多基础设施细节。