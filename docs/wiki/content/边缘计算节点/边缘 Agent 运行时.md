# 边缘 Agent 运行时

<cite>
**本文引用的文件 **
- [agent.py](../../../../edge/agent.py)
- [sim_driver.py](../../../../edge/drivers/sim_driver.py)
- [rules_engine.py](../../../../edge/rules_engine.py)
- [mqtt_link.py](../../../../edge/mqtt_link.py)
- [store.py](../../../../edge/store.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [关键组件详细分析](#关键组件详细分析)
6. [驱动扩展契约与替换流程](#驱动扩展契约与替换流程)
7. [依赖关系分析](#依赖关系分析)
8. [性能与可靠性特性](#性能与可靠性特性)
9. [故障排查指南](#故障排查指南)
10. [结论](#结论)
11. [附录：最小实现示例](#附录最小实现示例)

## 简介
Agent 是边缘控制机的主循环进程，负责读取传感器数据、调用规则引擎生成执行意图、应用安全模式与互锁策略、执行为设备状态变更指令、发布遥测与心跳，并在 MQTT 断网时通过本地存储进行缓存和恢复。其目标是保证温室设备的自动化运行同时具备可诊断的安全降级能力。

该进程由命令行参数 `--config` 启动，从配置中加载规则、执行器列表、互锁约束、手动接管超时与重启安全窗时间；内部持有驱动对象、规则引擎、MQTT 连接与 OutboxStore。每轮 tick 先更新驱动并读取传感器，再判断是否进入或退出安全模式，然后计算期望动作，最后落盘或发布到 MQTT。

## 项目结构
边缘代码位于 `edge/`，与本说明直接相关的源文件组织如下：

```mermaid
graph TB
    A["agent.py<br/>主循环与安全策略"] --> B["rules_engine.py<br/>规则评估"]
    A --> C["drivers/sim_driver.py<br/>驱动抽象与模拟实现"]
    A --> D["mqtt_link.py<br/>MQTT 桥接"]
    A --> E["store.py<br/>离线缓冲存储"]
    D --> E
```

**图示来源**
- [agent.py:1-48](../../../../edge/agent.py#L1-L48)
- [agent.py:165-200](../../../../edge/agent.py#L165-L200)
- [agent.py:201-273](../../../../edge/agent.py#L201-L273)

**章节来源**
- [agent.py:1-48](../../../../edge/agent.py#L1-L48)

## 核心组件
| 组件 | 职责 | 关键输入 | 关键输出 |
|---|---|---|---|
| `Agent` | 主循环协调、安全模式、手动接管、互锁、指令处理、心跳 | 配置文件、MQTT 消息、模拟驱动状态 | 设备状态、环境遥测、告警、心跳 |
| `SimDriver` | 温室物理仿真驱动 | 驱动配置、时间步长 | 传感器快照、设备状态、在线时长 |
| `RulesEngine` | 条件滞回 + 优先级仲裁 + 滴灌计时 | 传感器值与当前时间 | 期望设备集合及事件描述 |
| `MqttLink` | paho-mqtt 封装、订阅命令、断线落库、恢复补发 | Broker 地址、主题、回调 | 命令回调、已发布消息统计 |
| `OutboxStore` | SQLite 持久化 `outbox`/`delivered` | publish 接口 | 未发送队列长度、已送达数量 |

**章节来源**
- [agent.py:49-164](../../../../edge/agent.py#L49-L164)
- [rules_engine.py:1-55](../../../../edge/rules_engine.py#L1-L55)
- [sim_driver.py:1-88](../../../../edge/drivers/sim_driver.py#L1-L88)
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [store.py:1-58](../../../../edge/store.py#L1-L58)

## 架构总览
Agent 的运行时可以看作“读传感器 → 定状态 → 查互锁 → 写执行器 → 发消息”的闭环。安全模式和重启安全窗是覆盖规则输出的最高优先级保护。

```mermaid
sequenceDiagram
    participant 调度 as "主循环"
    participant 驱动 as "驱动实例"
    participant 规则 as "规则引擎"
    participant 联锁 as "互锁与手动接管"
    participant 总线 as "MQTT 网关"
    participant 存储 as "离线缓存"

    调度->>驱动: "tick(dt)"
    调度->>驱动: "read()"
    驱动-->>调度: "传感器快照"
    调度->>调度: "检测数据过期 → 切换安全模式"
    alt 安全模式有效
        调度->>调度: "使用 safe_state 作为期望"
    else 自动模式
        调度->>规则: "evaluate(sensors, now_s)"
        规则-->>调度: "期望设备集合"
    end
    调度->>联锁: "注入手动接管与互锁"
    调度->>驱动: "set_state(被拒绝或被强制的设备)"
    调度->>总线: "publish dev/state、env、heartbeat"
    opt MQTT 不可达
        总线->>存储: "add(topic,payload,retain)"
    end
```

**图示来源**
- [agent.py:165-171](../../../../edge/agent.py#L165-L171)
- [agent.py:201-273](../../../../edge/agent.py#L201-L273)
- [mqtt_link.py:40-60](../../../../edge/mqtt_link.py#L40-L60)
- [store.py:22-52](../../../../edge/store.py#L22-L52)

## 关键组件详细分析

### Agent：边缘节点主循环
Agent 在构造阶段完成以下装配：
- 确定站点名称。
- 初始化 `OutboxStore`，路径来自配置 `agent.db_path`。
- 装载规则并校验滞后区间；支持配置中的 hysteresis 重写。
- 解析执行器列表 `devices.actuators`、执行顺序 `devices.actuator_order`。
- 加载 `safe_state`、`interlocks`、手动接管超时 `manual_takeover_s`。
- 对每个重启安全的设备，立刻设为关闭并记录初始状态。
- 设置主循环间隔、心跳间隔、stale 超时、重启安全窗保持时间。
- 建立 MQTT 连接并订阅命令主题。

主循环 `step()` 的关键决策顺序如下：

```mermaid
flowchart TD
    Start["进入一步 step()"] --> Tick["驱动 tick(dt)<br/>读取传感器"]
    Tick --> StaleCheck{"关键传感器是否超时或未到达？"}
    StaleCheck -->|是| EnterSafe["标记安全模式生效"]
    StaleCheck -->|否| RuleEval["规则引擎 evaluate()"]
    EnterSafe --> DesiredSafe["以 safe_state 作为期望"]
    RuleEval --> ManualApply["应用手动接管时间窗口"]
    DesiredSafe --> MutualLock["检查互锁依赖"]
    ManualApply --> MutualLock
    MutualLock --> MaxOnLimit["检查执行器连续运行超时"]
    MaxOnLimit --> Apply["写入驱动 set_state"]
    Publish["发布设备状态与环境遥测"] --> Heartbeat{"到达心跳周期？"}
    Heartbeat -->|是| PublishHB["发布 edge/heartbeat"]
    Heartbeat -->|否| PeriodicState{"每 5 次重新发布 retain 状态？"}
    PeriodicState --> PeriodicState[是则刷新设备 retain 状态]
    PublishHB --> End["等待 interval"]
    PeriodicState --> End
```

**图示来源**
- [agent.py:201-273](../../../../edge/agent.py#L201-L273)

#### 安全模式与重启安全窗
- `safe_mode` 为显式安全标志：当 temp、hum、moist 任一关键传感器长期无数据时进入，并告警“数据过期”。退出条件是数据恢复。
- `restart_safe_until` 基于单调时钟，表示启动后的一段安全保守期；期间即使业务上不再过期也视为安全态。
- `effective_safe = safe_mode or restart_safe_until`，即重启安全窗优先于业务状态。
- 安全模式下，期望动作直接使用 `safe_state`，覆盖规则引擎结果。

#### 手动接管边界
- 指令 `apply_command()` 修改驱动状态后会设置 `manual_until[dev]`，持续时间为 `manual_takeover_s`。
- 在主循环中，若某设备仍处于手动接管期内且不在安全模式，则强制用驱动当前状态覆盖规则期望。
- **关键边界：** 当 `effective_safe` 为真时，`manual_until` 不会消除安全模式的覆盖效果，因此手动接管不能绕过安全降级或重启安全窗。

#### 互锁与连续运行保护
- `interlocks` 要求：如果要开启目标设备，其依赖设备也必须处于开启状态；否则会自动将依赖设备设为开启并产生信息级告警。
- `max_on_min`：每个执行器可在配置中声明最长连续开启分钟数；超过后被强制关闭并发出警告。
- 所有强制行为都会在后续统一调用 `driver.set_state()` 执行。

#### 心跳与缓存上报
- 心跳按 `tick_count % max(1, int(hb_interval / interval)) == 0` 触发，携带模式、stale、手动覆盖数量与 `OutboxStore.pending()/delivered()`。
- 环境变量遥测包含所有传感器字段，缺失传感器对应字段可为空。
- `MqttLink.publish_json()` 在断开或不返回成功时会调用 `OutboxStore.add()`，恢复后由 `flush()` 重发。

#### 日志与告警
- `log()` 直接打印带时间的标准输出。
- `alarm()` 对相同消息做 20 秒去抖；不同级别都转发到 MQTT 的 `alarm` 主题。
- 规则事件、互锁联动、连续运行保护、指令拦截等都通过告警或日志暴露。

**章节来源**
- [agent.py:49-164](../../../../edge/agent.py#L49-L164)
- [agent.py:165-200](../../../../edge/agent.py#L165-L200)
- [agent.py:201-273](../../../../edge/agent.py#L201-L273)
- [agent.py:274-320](../../../../edge/agent.py#L274-L320)

### RulesEngine：规则评估
规则引擎按 `priority` 排序处理规则。每条规则的 `when` 支持滞回：
- 开启阈值：`onAbove`；关闭阈值：`offBelow`。
- 关闭阈值：`offAbove`；开启阈值：`onBelow`。
- 如果任一条件值为 None，则该规则整体不触发。
- 同一执行器上高优先级的规则会覆盖低优先级规则的结果。
- `fertMin` 会启动固定时长的自动滴灌：在该时段内，执行器 `fert` 会以优先级 99 强制开启。
- evaluate 返回一个设备到布尔值的映射，以及本次触发的中文事件列表。

```mermaid
classDiagram
    class RulesEngine {
        - rules
        - cond_state
        - fert_until
        + evaluate(sensors, now_s)
    }
```

**图示来源**
- [rules_engine.py:1-55](../../../../edge/rules_engine.py#L1-L55)

**章节来源**
- [rules_engine.py:1-55](../../../../edge/rules_engine.py#L1-L55)

### SimDriver：模拟驱动抽象接口与生命周期
`SimDriver` 是当前唯一默认驱动，同时它定义了 Agent 所依赖的设备驱动协议。新增真实硬件驱动时，应按以下契约实现。

| 方法或属性 | 角色 | 输入 | 返回值/行为 | 注意事项 |
|---|---|---|---|---|
| `__init__(cfg)` | 驱动初始化 | 驱动配置字典 | 无 | 可建立串口/OPC UA/MQTT 等会话 |
| `tick(dt_real)` | 时间推进回调 | 实时间隔 | 无 | 用于硬件异步状态同步或模型积分 |
| `read()` | 读取传感器 | 无 | 传感器字典 | 键为 temp、hum、lux、co2、moist、solar、hour 等；失败字段可为 None |
| `set_state(dev, on)` | 写入执行器 | 设备名、布尔值 | 布尔或 None（当前实现成功返回 True） | 需保证幂等，重复设置不应重复计数 |
| `runtime_min(dev)` | 查询累计开启时长 | 设备名 | 浮点分钟数 | 被最大连续运行保护使用 |
| `states` | 驱动状态视图 | — | 设备名到布尔映射 | Agent 用它比较差异并发布 retain 状态 |
| 可选回调 | 生命周期扩展 | — | — | 见下节 |

生命周期扩展点建议：
- `on_connect()`：在 `start()` 或首次成功后建立真实硬件连接。
- `on_disconnect()`：释放资源、重置易失状态。
- `on_reconnect()`：驱动层自恢复重试。
- `describe()`：返回设备清单、计量单位、可用动作，便于前端或服务器校验。

这些语义应被真实 PLC、串口 Modbus、OPC UA、CAN 等驱动保持一致：它们可能没有 `sim_s`，但必须保证 `read()` 返回与 Agent 约定一致的传感器集合，`set_state()` 能可靠改变设备状态。

```mermaid
classDiagram
    class Driver {
        +tick(dt_real) void
        +read() dict
        +set_state(dev, on) bool
        +runtime_min(dev) float
        +states dict
        +on_connect()
        +on_disconnect()
        +on_reconnect()
        +describe() dict
    }

    class SimDriver {
        +speed float
        +states dict
        +faults set
        +tick(dt_real) void
        +read() dict
        +set_state(dev, on) bool
        +runtime_min(dev) float
    }

    class Agent {
        +step() void
        +apply_command(dev, payload) void
    }

    Driver <|.. SimDriver : "模拟实现"
    Agent --> Driver : "读取与驱动"
```

**图示来源**
- [sim_driver.py:1-88](../../../../edge/drivers/sim_driver.py#L1-L88)
- [agent.py:69-94](../../../../edge/agent.py#L69-L94)
- [agent.py:140-164](../../../../edge/agent.py#L140-L164)
- [agent.py:245-258](../../../../edge/agent.py#L245-L258)

**章节来源**
- [sim_driver.py:1-88](../../../../edge/drivers/sim_driver.py#L1-L88)

### MQTT 与 OutboxStore：断网可靠性
`MqttLink` 处理三个问题：
1. 兼容 paho-mqtt 1.x 与 2.x。
2. 发布失败或连接断开时写入 `OutboxStore`。
3. 连接恢复后 `flush()` 按 ID 顺序重试，直到 publisher 返回成功。

`OutboxStore` 使用 SQLite，维护 `outbox` 与 `delivered` 两张表，并提供待发送量与已送达量计数。Agent 心跳会把这两个数字上报给服务端，用于观测离线积压。

```mermaid
graph LR
    A["Agent.publish_state(...)"] --> B["MqttLink.publish_json(...)"]
    B --> C{"MQTT 连接成功？"}
    C -->|是| D["实际发布"]
    C -->|否| E["OutboxStore.add(...)"]
    F["MqttLink.flush(...)"] --> G["OutboxStore.flush(publisher)"]
    G --> H["publisher(...)"]
```

**图示来源**
- [mqtt_link.py:29-60](../../../../edge/mqtt_link.py#L29-L60)
- [store.py:10-52](../../../../edge/store.py#L10-L52)

**章节来源**
- [mqtt_link.py:1-69](../../../../edge/mqtt_link.py#L1-L69)
- [store.py:1-58](../../../../edge/store.py#1-L58)

## 驱动扩展契约与替换流程

### 新增 PLC/串口/OPC UA 驱动时必须实现的协议
新增驱动时应满足以下语义契约：

1. **构造函数**  
   - 接收配置对象，创建底层通信客户端。  
   - 不要阻塞主线程；若连接需要长时间建立，可放在 `on_connect()` 中处理。

2. **`describe()`**  
   - 返回设备清单与属性，例如设备名、显示名称、是否执行器、测量单位、量程、允许动作。  
   - Agent 当前不强制消费该函数，但可作为前端枚举和后端校验依据。

3. **`tick(dt_real)`**  
   - 接受实时间隔秒。  
   - 用于驱动自身的定时器、异步状态轮询或模型积分。  
   - 不应抛出未被捕获的异常；应将驱动内部错误转化为可观测状态或传感器空值。

4. **`read()`**  
   - 返回稳定的传感器字典。  
   - 无法读取的字段应返回 `None`，而不应抛异常。  
   - 关键字段至少包括 temp、hum、lux、co2、moist、solar、hour；也可增加业务字段，只要 Agent 遥测发布能安全忽略未知键。

5. **`set_state(dev, on)`**  
   - 必须幂等：同一个 `on=True/False` 多次调用不重复计入运行时长。  
   - 返回布尔值表示操作是否成功；失败时可由上层决定是否重试或记录错误。  
   - 如果设备不允许被关闭或已故障，应避免静默成功。

6. **`runtime_min(dev)`**  
   - 返回设备已累计开启分钟数。  
   - 对于真实设备，应以收到成功响应后的持续时间跟踪为准。

7. **生命周期回调**  
   - `on_connect()`：完成握手、登录、认证、订阅、校准。  
   - `on_disconnect()`：清理句柄、释放网络/串口资源。  
   - `on_reconnect()`：指数退避重试重连。  
   - `start()`：建议在外部容器或 Agent 新扩展中调用，以便集中管理多个驱动的生命周期。

### 从模拟驱动迁移到真实驱动的替换步骤
1. 新建驱动模块，例如 `serial_modbus_driver.py` 或 `opcua_driver.py`。
2. 实现上述协议契约类；确保 `read()` 能返回 `None` 表示失败字段。
3. 更新 `Agent` 的驱动实例化逻辑：根据配置中的 `type` 字段选择 `SimDriver` 或真实驱动。
4. 在 `main()` 中保留 `stop()` 与连接清理，避免优雅退出时残留句柄。
5. 先用故障注入测试 `temp/hum/moist` 三个关键传感器的 None 分支，确认能进入安全模式。
6. 验证互锁、`safe_state`、`manual_takeover_s` 与 `max_on_min` 是否仍符合现场工艺要求。
7. 接入实际 PLC 或 OPC UA 后，先在单设备上测试 `set_state` 幂等性和错误路径。
8. 逐步放开更多设备，并观察 `OutboxStore.pending()` 与服务端上报的心跳指标。

### 配置层面的假设
当前 `Agent.__init__` 直接构造 `SimDriver(cfg.get("sim", {}))`。扩展时可新增配置项，如 `driver.type` 与 `driver.config`，并通过工厂函数分发到不同驱动类。这是本仓库当前代码之外的设计建议，不是现有实现。

**章节来源**
- [agent.py:69-94](../../../../edge/agent.py#L69-L94)
- [agent.py:297-320](../../../../edge/agent.py#L297-L320)
- [sim_driver.py:1-88](../../../../edge/drivers/sim_driver.py#L1-L88)

## 依赖关系分析

```mermaid
graph TD
    AgentNode["Agent"] --> DriverNode["SimDriver 或其他 Driver"]
    AgentNode --> RulesNode["RulesEngine"]
    AgentNode --> MqttNode["MqttLink"]
    MqttNode --> StoreNode["OutboxStore"]
```

- Agent 直接依赖四个子系统：驱动、规则引擎、MQTT 连接、离线存储。
- MQTT 层单向依赖存储，形成“实时通道 + 持久后备”的双通道发布路径。
- 规则引擎只依赖静态规则和内部状态，不被驱动反向依赖，耦合度低。
- Agent 通过接口访问驱动，而非具体类，这为替换驱动提供了基础；不过当前源码硬编码了 `SimDriver`。

**图示来源**
- [agent.py:1-20](../../../../edge/agent.py#L1-L20)
- [agent.py:69-94](../../../../edge/agent.py#L69-L94)
- [mqtt_link.py:1-25](../../../../edge/mqtt_link.py#L1-L25)

**章节来源**
- [agent.py:1-20](../../../../edge/agent.py#L1-L20)
- [agent.py:69-94](../../../../edge/agent.py#L69-L94)
- [mqtt_link.py:1-25](../../../../edge/mqtt_link.py#L1-L25)

## 性能与可靠性特性

| 场景 | 当前行为 | 改进建议 |
|---|---|---|
| 传感器读取失败 | 返回字段为 None；关键传感器为空导致 stales，进而触发安全模式 | 驱动层面区分暂时性错误与永久故障，必要时单独记录 |
| driver.read() 抛出异常 | 当前 `step()` 直接向上抛出，中断本轮 tick | 包裹 try/except，记入日志，将全部传感器置空并进入安全模式 |
| driver.tick() 抛出异常 | 同样中断主循环 | 同 read，降级但不崩溃进程 |
| driver.set_state() 抛异常 | 命令执行失败路径不明确，可能留下不一致状态 | 记录驱动编号、设备、异常类型；保留上一次可信状态 |
| 命令 ack 未到达 | MQTT 丢失属于 QoS 0 语义；Agent 无本地请求回执匹配 | 可在 Agent 侧加入 requestId 追踪，服务端侧对比 request/ack |
| MQTT 断网 | 发布失败时写入 `OutboxStore`；reconnect 后 flush | 添加重试次数上限、丢弃旧消息策略和监控指标 |
| 手动接管超时 | 过期后从 `manual_until` 移除，随后由规则或互锁决定最终值 | 增加手动状态历史日志，便于审计 |
| 连续运行超限 | 关闭设备并记录警告 | 增加累计超限计数，避免频繁告警 |
| 心跳漏发 | 按整数周期计算，可能因间隔取整偏差累积 | 改用单调时钟差值判定下次心跳时间 |
| 重启安全窗 | 启动后固定时间内强制安全模式 | 可考虑结合进程存活次数或上次非正常关机标记 |

[本节为通用可靠性建议，未直接分析具体代码片段]

## 故障排查指南

### 传感器数据一直报 stale
- 检查驱动 `read()` 是否能返回非空的 temp、hum、moist。
- 如果使用模拟驱动，注意 `faults` 集合会把指定传感器设为 None；可通过 MQTT 主题 `edge/test` 注入或清除故障。
- 关注 Agent 日志中的“数据过期”告警以及心跳中的 `stale` 数组。

### 设备命令被拒绝
- 安全模式开启时，任何与 `safe_state` 不同的目标状态都会被拦截。
- 手动接管仅在当前设备仍在 `manual_until` 窗口内才覆盖期望值，且不覆盖安全模式。
- 查看 MQTTS 回复的主题 `dev/<设备>/ack`，其中 `error="safety interlock"` 表示被安全态拦截。

### 互锁误启动
- 检查配置 `interlocks` 是否与设备顺序和工艺要求一致。
- 日志会输出“互锁：X 开启需 Y 联动，已强制开启”。
- 若 Y 本身受互锁约束，可能导致级联联动。

### 设备一直开着或关不了
- 检查执行器的 `max_on_min` 是否过短，导致持续被保护性关闭。
- 确认驱动 `set_state()` 是否真正改变了底层设备。
- 确认驱动 `states` 与 Agent 本地视图是否一致。

### 离线数据未上报
- 检查 `edge/heartbeat` 中的 `pending` 和 `delivered`。
- 查看 OutboxStore 对应的 SQLite 文件是否存在增长。
- 确认 Broker 恢复正常后 `flush()` 能否依次删除 `outbox` 并记录 `delivered`。

**章节来源**
- [agent.py:87-117](../../../../edge/agent.py#L87-L117)
- [agent.py:140-164](../../../../edge/agent.py#L140-L164)
- [agent.py:201-273](../../../../edge/agent.py#L201-L273)
- [mqtt_link.py:31-56](../../../../edge/mqtt_link.py#L31-L56)
- [store.py:22-52](../../../../edge/store.py#L22-L52)

## 结论
Agent 是一个结构简单但责任明确的边缘控制器：它把传感器采集、规则评估、安全模式、互锁约束、手动接管、驱动执行和消息上报串成一条有边界的流水线。其安全模型以“关键传感器失效 → 安全模式 → 固定安全状态”为核心，并辅以重启安全窗、互锁和连续运行保护，防止局部故障扩散成事故。

对于扩展人员而言，最关键是遵守驱动契约：`describe()/read()/set_state()/on_connect()/on_disconnect()/on_reconnect()` 的职责清晰、返回值稳定、异常可观察，并能与 Agent 的数据流保持一致。真实驱动替换后，仍应以故障注入和安全模式作为基线验证。

[本节为总结性内容，不直接引用具体源码行]

## 附录：最小实现示例

以下为面向开发者的操作步骤说明，不包含可直接粘贴的代码块；对应实现位置可通过下方源码路径定位。

### 目标
在 agent.py 中注册一个新设备，使其既参与规则控制，又可被手动命令切换；同时注入自定义安全检查，比如只允许在光照低于某个阈值时才开启加热设备。

### 步骤
1. **定义设备常量**  
   - 在驱动层定义新设备名，例如 `heat_pump`。  
   - 参考 `DEVICES` 的定义风格，将该设备纳入驱动可见集合。

2. **实现驱动读取**  
   - 在驱动 `read()` 中补充新设备需要的传感器输入，例如环境温度、湿度等，供规则引擎使用。  
   - 如果该传感器暂时不可读，返回 `None`，让 Agent 正确判定 stale。

3. **实现驱动写入**  
   - 在 `set_state("heat_pump", on)` 中，把 on 值写入底层设备或状态机。  
   - 若写入失败，应返回 False 或抛出明确异常；不要让“失败成功”成为静默状态。
   - 在 `runtime_min("heat_pump")` 中正确累计开启时长。

4. **注入自定义安全检查**  
   - 在 Agent 主循环的期望动作计算之后、最终应用之前增加一层检查：  
     - 如果 `heat_pump` 要被开启，检查光照或温度是否符合限制。  
     - 不符合时记录警告日志并将期望值改为关闭。  
   - 此检查位于 `step()` 中，互锁保护之后、设备状态应用之前。

5. **配置执行器与顺序**  
   - 在配置的 `devices.actuators` 中添加 heat_pump 条目及其显示名称、单位、最大值等元数据。  
   - 在 `devices.actuator_order` 中加入 `"heat_pump"`，保证状态发布顺序稳定。

6. **配置互锁与安全状态**  
   - 如果需要 heat_pump 开启时必须先打开通风或遮阳，加入 `interlocks`。  
   - 如果安全模式下需要关闭加热泵，将 `"heat_pump": false` 放入 `safe_state`。

7. **编译前最小验证**  
   - 启动 Agent，确认热启后 heat_pump 的状态能在前端或 MQTT 中看到。  
   - 使用 `edge/test` 注入 temp/hum/moist 故障，确认进入安全模式。  
   - 手动下发 heat_pump 命令，确认命令 ack、状态发布、心跳上报均正常。

### 相关源码定位
- 模拟驱动设备集合与状态：`sim_driver.py` 中的设备定义、`states`、`set_state()`、`runtime_min()`。
- Agent 构建与执行器加载：`Agent.__init__` 中解析 `devices.actuators`、`actuator_order`、`safe_state`、`interlocks`。
- Agent 主循环期望动作合并与状态应用：`step()` 中规则评估、手动接管、互锁、连续运行保护与最终 `set_state` 序列。
- 命令处理与 ack：`apply_command()` 中对安全模式拦截、状态更新、retain 状态发布与 ack。
- 心跳与 Outbox 指标：`publish_heartbeat()`、`MqttLink.publish_json()`、`OutboxStore.flush()`。

**章节来源**
- [sim_driver.py:4-88](../../../../edge/drivers/sim_driver.py#L4-L88)
- [agent.py:69-94](../../../../edge/agent.py#L69-L94)
- [agent.py:140-258](../../../../edge/agent.py#L140-L258)