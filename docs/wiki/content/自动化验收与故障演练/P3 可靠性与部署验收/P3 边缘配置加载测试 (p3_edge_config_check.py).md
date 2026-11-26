# P3 边缘配置加载测试 (p3_edge_config_check.py)

<cite>
**本文引用的文件**
- [tools/p3_edge_config_check.py](../../../../tools/p3_edge_config_check.py)
- [edge/agent.py](../../../../edge/agent.py)
- [edge/config.yaml](../../../../edge/config.yaml)
</cite>

## 目录
1. [引言](#引言)
2. [测试目标与边界](#测试目标与边界)
3. [项目结构关联](#项目结构关联)
4. [核心组件与依赖关系](#核心组件与依赖关系)
5. [架构总览](#架构总览)
6. [详细断言解析](#详细断言解析)
7. [测试数据构造流程](#测试数据构造流程)
8. [参数对象与返回值语义](#参数对象与返回值语义)
9. [错误与失败分析](#错误与失败分析)
10. [性能与运行特性](#性能与运行特性)
11. [故障排查清单](#故障排查清单)
12. [安全状态机接口同步指南](#安全状态机接口同步指南)
13. [结论](#结论)

## 引言

`p3_edge_config_check.py` 是 P3 阶段针对边缘侧 `edge/config.yaml` 的关键验证脚本。它的职责不是启动完整的 MQTT 链路，而是：

1. 直接 import `edge.agent.Agent` 和 `load_rules`；
2. 从 `edge/config.yaml` 读取滞回阈值（hysteresis）并验证规则是否被正确合并；
3. 不修改真实规则 JSON，只校验其哈希一致；
4. 使用临时目录创建 `edge.db` 和临时 `rules.json`；
5. 注入控制参数后实例化 `Agent`，调用命令、互锁检查、手动接管、安全态和重启安全窗逻辑；
6. 通过修改并热加载 `rules.json` 验证 `reload_rules()`；
7. 最终返回 `0` 表示全部通过，`1` 表示至少一个断言失败。

该脚本面向的是“配置到行为”的最小闭环，而不是端到端网络连通性。

**章节来源**
- [tools/p3_edge_config_check.py:1-115](../../../../tools/p3_edge_config_check.py#L1-L115)

## 测试目标与边界

| 项目 | 说明 |
|---|---|
| **不验证 MQTT 连接** | 脚本构造的 broker port 为 `1`，但实际不会依赖网络连接来判定断言结果 |
| **不修改原始 rules.json** | 初次加载时使用 `edge/rules/default_rules.json` 的文件哈希确认未被改写 |
| **隔离测试环境** | `edge.db` 和 `rules.json` 均写入 `tempfile.TemporaryDirectory(prefix="p3-edge-config-")` |
| **验证范围** | hysteresis 加载、manual_takeover、interlocks、max_on_min、safe_mode、restart_safe_devices、规则 reload |
| **退出码** | 0 表示所有记录项 ok，非 0 表示存在 FAIL |

注意：虽然 `Agent.__init__` 内部会创建 `MqttLink`，但该测试主要依赖 Python 对象的字段和方法调用，并不要求 broker 真正可用；断言判断主要来自 `driver.states`、`manual_until`、`engine.rules`、`safe_mode` 等内存属性。

**章节来源**
- [tools/p3_edge_config_check.py:33-42](../../../../tools/p3_edge_config_check.py#L33-L42)
- [tools/p3_edge_config_check.py:44-50](../../../../tools/p3_edge_config_check.py#L44-L50)
- [tools/p3_edge_config_check.py:106-115](../../../../tools/p3_edge_config_check.py#L106-L115)

## 项目结构关联

```mermaid
graph TB
    Test["p3_edge_config_check.py<br/>P3 边缘配置检查"] --> AgentModule["agent.py<br/>Edge Agent"]
    Test --> ConfigYaml["config.yaml<br/>边缘运行时配置"]
    Test --> TempDb["临时 edge.db"]
    Test --> TempRules["临时 rules.json"]

    AgentModule --> RulesJson["默认规则 default_rules.json"]
    AgentModule --> SimDriver["sim_driver.SimDriver<br/>仿真驱动"]
    AgentModule --> RulesEngine["rules_engine.RulesEngine<br/>规则引擎"]
    AgentModule --> OutboxStore["store.OutboxStore<br/>离线消息持久化"]
```

**图表来源**
- [tools/p3_edge_config_check.py:1-21](../../../../tools/p3_edge_config_check.py#L1-L21)
- [edge/agent.py:1-26](../../../../edge/agent.py#L1-L26)

**章节来源**
- [tools/p3_edge_config_check.py:1-52](../../../../tools/p3_edge_config_check.py#L1-L52)
- [edge/agent.py:1-55](../../../../edge/agent.py#L1-L55)
- [edge/config.yaml:1-41](../../../../edge/config.yaml#L1-L41)

## 核心组件与依赖关系

### Agent 中与测试相关的关键职责

| 字段 / 方法 | 测试中使用的含义 | 风险点 |
|---|---|---|
| `load_rules(path, overrides)` | 将 config.yaml 的 hysteresis 合并到规则时条件中 | 不应改变原 JSON 文件 |
| `Agent.__init__` | 初始化 driver、rules、actuator 配置、互锁、手动接管超时、重启安全窗口 | 构造函数需满足测试所需的初始值域 |
| `apply_command(dev, payload)` | 设置手动接管时间 `manual_until[dev]` | 安全模式应阻止违反安全态的命令 |
| `step()` | 综合执行：传感器采样、安全态、规则、互锁、连续运行保护、状态下发 | 多条保护顺序不可颠倒 |
| `safety_active(now=None)` | 判断当前是否处于重启安全窗或全局安全态 | 手动接管不应覆盖 |
| `reload_rules()` | 从磁盘重新载入 rules.json | label 更新必须反映在 `engine.rules` |
| `stop()` | 关闭消息存储 | 防止临时文件句柄泄漏 |

```mermaid
classDiagram
    class Agent {
        +cfg
        +site
        +driver
        +engine
        +acts
        +order
        +safe_state
        +interlocks
        +manual_takeover_s
        +interval
        +hb_interval
        +stale_timeout
        +restart_safe_hold_s
        +restart_safe_until
        +restart_hold_logged
        +last_good
        +safe_mode
        +manual_until
        +apply_command(dev, payload)
        +step()
        +safety_active(now)
        +reload_rules()
        +stop()
    }

    class RulesEngine {
        +rules
    }

    class SimDriver {
        +states
        +faults
        +on_minutes
        +tick(dt)
        +read()
        +set_state(device, value)
    }

    class OutboxStore {
        +pending()
        +delivered()
        +close()
    }

    Agent --> RulesEngine : "评估规则"
    Agent --> SimDriver : "读取/设置设备状态"
    Agent --> OutboxStore : "持久化出站消息"
```

**图表来源**
- [edge/agent.py:35-106](../../../../edge/agent.py#L35-L106)
- [edge/agent.py:121-153](../../../../edge/agent.py#L121-L153)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

**章节来源**
- [edge/agent.py:1-106](../../../../edge/agent.py#L1-L106)
- [edge/agent.py:121-283](../../../../edge/agent.py#L121-L283)

## 架构总览

从测试入口到各断言的数据流如下：

```mermaid
flowchart TD
    Start["读取 edge/config.yaml"] --> LoadRules["load_rules(默认规则, hysteresis)"]
    LoadRules --> ValidateHash["校验 rules.json 未被改写"]
    ValidateHash --> CreateTemp["创建临时 edge.db 和 rules.json"]
    CreateTemp --> InjectCfg["注入 manual_takeover_s、hysteresis、actuators.fans.max_on_min"]
    InjectCfg --> CreateAgent["Agent(cfg, temp_dir, args)"]

    subgraph "Agent 行为路径"
        Cmd["apply_command(fans,on)"] --> ManualUntil["设置 manual_until"]
        Tick1["driver.tick()/step()"] --> Interlock["互锁 pad->fans"]
        Tick2["step() + runtime_min"] --> MaxOnMin["fan max_on_min 保护"]
        FaultPath["加入 fault / safe_mode"] --> NoOverride["手动接管不得覆盖安全态"]
        RestartWindow["restart_safe_until 阻塞"] --> Unblock["延迟结束恢复规则输出"]
        Reload["写入 rules.json + reload_rules()"] --> LabelChange["engine.rules label 变更"]
    end

    Collect["汇总 PASS/FAIL"] --> ExitCode["退出码 0 或 1"]
```

**图表来源**
- [tools/p3_edge_config_check.py:33-115](../../../../tools/p3_edge_config_check.py#L33-L115)
- [edge/agent.py:107-153](../../../../edge/agent.py#L107-L153)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

**章节来源**
- [tools/p3_edge_config_check.py:33-115](../../../../tools/p3_edge_config_check.py#L33-L115)

## 详细断言解析

### T2：从 config.yaml 加载 hysteresis

测试流程要点：

1. 以 UTF-8 读取 `edge/config.yaml`；
2. 对默认规则文件计算 SHA-256，保存 `before_hash`；
3. 调用 `load_rules(rules_path, source.get("hysteresis"))`；
4. 将规则按 `id` 转为映射表；
5. 检查每个 hysteresis 条目对应的规则 `when` 条件是否被正确改写；
6. 最后再次比较规则文件哈希，确保磁盘上的 JSON 未被 `load_rules` 永久修改。

关键语义：

| 检查项 | 预期 |
|---|---|
| hysteresis 是否加载成功 | `applied` 中的条件键值应与配置一致 |
| 加载后规则数量是否与含 hysteresis 的规则数匹配 | `len(expected) == len(rules)` |
| rules.json 是否仍只读 | `before_hash == after_hash` |

需要特别注意：`load_rules` 实现会就地修改规则的 `when` 列表；因此测试额外校验文件哈希，而不是仅校验内存对象。

**章节来源**
- [tools/p3_edge_config_check.py:33-42](../../../../tools/p3_edge_config_check.py#L33-L42)
- [edge/agent.py:35-59](../../../../edge/agent.py#L35-L59)

### T2：手动接管剩余时间窗口

测试步骤：

1. 注入 `manual_takeover_s = 7`；
2. 设置一个空的 `SimpleNamespace(site=None, fault_stale=None, stale_timeout=None)`；
3. 创建 `Agent`；
4. 先判断 `agent.manual_takeover_s` 是否接近 `7`；
5. 调用 `apply_command("fans", {"requestId": "...", "action": "on"})`；
6. 计算剩余手动接管时间：`agent.manual_until["fans"] - time.monotonic()`；
7. 期望剩余时间在 `5.5~7.1` 秒之间，用于容忍执行时间和时钟误差。

语义说明：

- 手动接管是对特定设备的短时 override；
- 超过 `manual_until` 后，该设备应回归规则或自动决策；
- 安全模式下的命令不应被接受为正常 on/off。

```mermaid
sequenceDiagram
    participant Test as "测试代码"
    participant Agent as "Agent"
    participant Driver as "SimDriver"
    participant Clock as "time.monotonic"

    Test->>Agent: 构造 Agent(cfg, temp_dir, args)
    Test->>Agent: apply_command("fans", {action:"on"})
    Agent->>Driver: set_state("fans", True)
    Agent->>Agent: manual_until["fans"] = now + manual_takeover_s
    Test->>Clock: 获取当前时间
    Test->>Agent: 读取 manual_until["fans"]
    Test->>Test: 检查剩余时间是否在 5.5 ~ 7.1 秒区间
```

**图表来源**
- [tools/p3_edge_config_check.py:50-65](../../../../tools/p3_edge_config_check.py#L50-L65)
- [edge/agent.py:121-153](../../../../edge/agent.py#L121-L153)

**章节来源**
- [tools/p3_edge_config_check.py:44-67](../../../../tools/p3_edge_config_check.py#L44-L67)
- [edge/agent.py:107-153](../../../../edge/agent.py#L107-L153)

### T2：互锁表生效（pad 禁止 fans）

测试意图是验证配置中的 `interlocks`：当 pad 开启时，必须联动 fans；如果 fans 未开启，则 pad 不允许生效。

断言前准备：

- 显式将 `driver.states["pad"]` 设为 False；
- 显式将 `driver.states["fans"]` 设为 False；
- 清空 `manual_until`；
- 调用一次 `driver.tick(0)`；
- 调用 `agent.step()`；
- 检查 `driver.states["pad"]` 和 `driver.states["fans"]`；
- 同时检查 `agent.interlocks` 是否为 `{"pad": ["fans"]}`。

```mermaid
flowchart TD
    Init["清空 fan/pad 状态与 manual_until"] --> Tick["driver.tick(0)"]
    Tick --> Step["agent.step()"]
    Step --> CheckDesired["检测 desired['pad']"]
    CheckDesired --> NeedFan{"pad 需要 fans？"}
    NeedFan -->|是| ForceFans["强制开启 fans"]
    NeedFan -->|否| ApplyPad["应用 pad 状态"]
    ForceFans --> ApplyPad
    ApplyPad --> Verify{"pad=False AND fans=False？"}
    Verify -->|是| Pass["互锁生效"]
    Verify -->|否| Fail["互锁未生效"]
```

**图表来源**
- [tools/p3_edge_config_check.py:65-73](../../../../tools/p3_edge_config_check.py#L65-L73)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)
- [edge/config.yaml:19-25](../../../../edge/config.yaml#L19-L25)

**章节来源**
- [tools/p3_edge_config_check.py:65-73](../../../../tools/p3_edge_config_check.py#L65-L73)
- [edge/agent.py:106-106](../../../../edge/agent.py#L106-L106)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)
- [edge/config.yaml:19-26](../../../../edge/config.yaml#L19-L26)

### T2：actuators.fans.max_on_min 可配保护

测试重点：将 `actuators.fans.max_on_min` 注入为极小值 `0.001`，并让 `driver.on_minutes["fans"] = 1`，然后执行 `step()`。

预期行为：

- fans 不应变为开启；
- 这模拟连续运行时间超限保护；
- 虽然测试没有断言报警信息，但核心约束是 `driver.states["fans"]` 保持 false。

```mermaid
flowchart TD
    SetTime["设置 driver.on_minutes['fans'] = 1"] --> ClearPad["清空 pad/fert"]
    ClearPad --> RunStep["agent.step()"]
    RunStep --> CheckRuntime["检查 fans 运行时长"]
    CheckRuntime --> OverMax{"runtime_min > max_on_min？"}
    OverMax -->|是| TurnOff["强制关闭 fans"]
    OverMax -->|否| KeepState["保持原状态"]
    TurnOff --> Assert["断言 fans=false"]
    KeepState --> Assert
```

**图表来源**
- [tools/p3_edge_config_check.py:73-79](../../../../tools/p3_edge_config_check.py#L73-L79)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

**章节来源**
- [tools/p3_edge_config_check.py:44-79](../../../../tools/p3_edge_config_check.py#L44-L79)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

### T2：安全态与 manual_until 优先级

测试构造：

- 将 pad、fert 设为 true；
- 向 faults 添加 "temp"；
- 给 pad 设置较长 manual_until；
- 执行 step()；
- 期望：`safe_mode` 为真，pad 和 fert 都为 false。

这里的“被动过覆盖”指：即使有手动接管指令或超时未到的手动覆盖，也不能把设备恢复到不安全状态。

```mermaid
stateDiagram-v2
    [*] --> 正常运行
    正常运行 --> 安全模式 : "critical 传感器 stale 或注入 fault"
    安全模式下 : "手动接管仍存在"
    安全模式下 : "设备应遵循 safe_state"
    安全模式 --> 正常运行 : "故障恢复且不在重启安全窗"
```

**图表来源**
- [tools/p3_edge_config_check.py:80-90](../../../../tools/p3_edge_config_check.py#L80-L90)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)
- [edge/config.yaml:26-26](../../../../edge/config.yaml#L26-L26)

**章节来源**
- [tools/p3_edge_config_check.py:80-90](../../../../tools/p3_edge_config_check.py#L80-L90)
- [edge/agent.py:35-106](../../../../edge/agent.py#L35-L106)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

### T6：泵/滴灌列入重启安全复位

测试检查源配置：

- 读取 `source.get("restart_safe_devices", [])`；
- 断言 `"pad"` 和 `"fert"` 都存在于其中。

这是 P6 交付场景中的关键边界：设备重启后不能立刻按规则打开可能危险的设备。`Agent.__init__` 会对 `restart_safe_devices` 做设备名校验，并在内部设置一个延迟窗口。

**章节来源**
- [tools/p3_edge_config_check.py:90-92](../../../../tools/p3_edge_config_check.py#L90-L92)
- [edge/config.yaml:26-26](../../../../edge/config.yaml#L26-L26)
- [edge/agent.py:100-106](../../../../edge/agent.py#L100-L106)

### T6：重启安全窗先挡规则再恢复

测试步骤：

1. 清理 faults；
2. 设置 `safe_mode = False`；
3. 清空 `manual_until`；
4. 重置 `driver.on_minutes`；
5. 将 pad、fert 初始设为 true；
6. 构造一条规则：label=test，priority=99，动作是开启 pad 和 fert；
7. 设置 `agent.restart_safe_until` 为未来时间；
8. 设置 `agent.restart_hold_logged = False`；
9. 第一次 step()：期望 pad、fert 被阻止，变为 false；
10. 把 `restart_safe_until` 改到过去；
11. 第二次 step()：期望 pad、fert 变回 true。

这个断言直接验证了“重启安全窗口优先于规则输出”，以及窗口结束后设备状态可恢复正常控制。

```mermaid
flowchart TD
    Start["构造 test 规则"] --> Block["设置 restart_safe_until = 未来"]
    Block --> Step1["agent.step()"]
    Step1 --> Blocked{"pad/fert 被规则启用？"}
    Blocked -->|是| FailBlock["断言失败"]
    Blocked -->|否| SuccessBlock["重启安全窗已阻止"]
    SuccessBlock --> Expire["restart_safe_until = 过去"]
    Expire --> Step2["agent.step()"]
    Step2 --> Resume{"pad/fert 恢复启用？"}
    Resume -->|是| SuccessResume["断言通过"]
    Resume -->|否| FailResume["规则未能恢复"]
```

**图表来源**
- [tools/p3_edge_config_check.py:92-105](../../../../tools/p3_edge_config_check.py#L92-L105)
- [edge/agent.py:106-106](../../../../edge/agent.py#L106-L106)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

**章节来源**
- [tools/p3_edge_config_check.py:90-105](../../../../tools/p3_edge_config_check.py#L90-L105)
- [edge/agent.py:100-106](../../../../edge/agent.py#L100-L106)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

### T2：规则 reload

测试流程：

1. 复制默认规则到临时 `rules.json`；
2. 将其写入 `cfg["rules"]`；
3. 将第一条规则的 `label` 改为 `"P3 reload 测试"`；
4. 调用 `agent.reload_rules()`；
5. 检查 `agent.engine.rules` 中是否存在 label 为 `"P3 reload 测试"` 的规则。

关键点：

- `reload_rules()` 会从 `self.rules_path` 重新读取；
- 它会复用当前 `cfg.get("hysteresis", {})` 重新合并 hysteresis；
- 替换整个 `RulesEngine`；
- 标签变化应发生在内存中，不涉及 MQTT。

**章节来源**
- [tools/p3_edge_config_check.py:96-105](../../../../tools/p3_edge_config_check.py#L96-L105)
- [edge/agent.py:121-129](../../../../edge/agent.py#L121-L129)
- [edge/agent.py:142-146](../../../../edge/agent.py#L142-L146)

## 测试数据构造流程

### 输入配置

| 配置文件 | 作用 |
|---|---|
| `edge/config.yaml` | 提供 site、broker、agent、devices、safe_state、interlocks、manual_takeover_s、hysteresis、rules 等运行时参数 |
| `edge/rules/default_rules.json` | 作为规则基线，提供 hysteresis 要覆盖的规则定义 |

`config.yaml` 中与测试强相关的主要字段包括：

- `devices.actuators.fans.max_on_min`；
- `devices.actuators.pad.requires`；
- `safe_state`；
- `restart_safe_devices`；
- `interlocks.pad`；
- `manual_takeover_s`；
- `hysteresis`；
- `rules`。

**章节来源**
- [edge/config.yaml:5-41](../../../../edge/config.yaml#L5-L41)

### 临时数据

| 对象 | 构造方式 | 目的 |
|---|---|---|
| `edge.db` | `temp / "edge.db"` | 隔离 OutboxStore 持久层 |
| `rules.json` | `shutil.copyfile(rules_path, str(test_rules))` | 在不污染原始规则的情况下进行 reload 测试 |
| `Agent` | `Agent(cfg, str(temp), args)` | 以测试专用配置运行 |

### SimpleNamespace 参数占位

脚本传入的参数对象结构：

- `site=None`；
- `fault_stale=None`；
- `stale_timeout=None`。

这表示测试不使用命令行注入故障，也不调整过期超时；它直接使用配置文件中 `agent.stale_timeout_s` 的值，并通过人工注入 faults 来控制安全态分支。

**章节来源**
- [tools/p3_edge_config_check.py:50-50](../../../../tools/p3_edge_config_check.py#L50-L50)
- [edge/agent.py:35-75](../../../../edge/agent.py#L35-L75)
- [edge/agent.py:107-146](../../../../edge/agent.py#L107-L146)

## 参数对象与返回值语义

### SimpleNamespace

```mermaid
flowchart TD
    Args["SimpleNamespace"] --> Site["site=None"]
    Args --> FaultStale["fault_stale=None"]
    Args --> StaleTimeout["stale_timeout=None"]
    AgentInit["Agent.__init__"] --> UseArgSite["使用 args.site 或 cfg.site"]
    AgentInit --> UseFault["可选注入 fault_stale"]
    AgentInit --> UseStale["可选覆盖 agent.stale_timeout_s"]
```

**图表来源**
- [tools/p3_edge_config_check.py:50-50](../../../../tools/p3_edge_config_check.py#L50-L50)
- [edge/agent.py:35-46](../../../../edge/agent.py#L35-L46)

### record() 汇总

脚本内部维护 `RESULTS`，每项是一个三元组：

- `code`：断言标识，如 `T2 ...` 或 `T6 ...`；
- `ok`：布尔化后的断言结果；
- `detail`：人类可读的诊断信息。

`main()` 最后统计失败条数并打印通过率，例如 `N/PASS`。

```mermaid
flowchart TD
    Record["record(code, ok, detail)"] --> Append["追加 (code, bool(ok), detail)"]
    Append --> Print["打印 PASS/FAIL 行"]
    Main["main() 返回前"] --> CountFail["统计 failed 列表长度"]
    CountFail --> ReturnZero{"有失败？"}
    ReturnZero -->|是| ReturnOne["返回 1"]
    ReturnZero -->|否| ReturnZeroOk["返回 0"]
```

**图表来源**
- [tools/p3_edge_config_check.py:21-32](../../../../tools/p3_edge_config_check.py#L21-L32)
- [tools/p3_edge_config_check.py:106-115](../../../../tools/p3_edge_config_check.py#L106-L115)

### exit code

| 返回值 | 含义 |
|---|---|
| `0` | 所有断言通过 |
| `1` | 至少一条断言失败 |
| 抛出异常 | 脚本内部执行错误，例如文件缺失、配置结构不一致或 Agent 初始化失败 |

**章节来源**
- [tools/p3_edge_config_check.py:21-32](../../../../tools/p3_edge_config_check.py#L21-L32)
- [tools/p3_edge_config_check.py:106-115](../../../../tools/p3_edge_config_check.py#L106-L115)

## 错误与失败分析

### 常见失败分类

| 类别 | 可能原因 | 如何定位 |
|---|---|---|
| hysteresis 未加载 | `config.yaml` 中某条 hysteresis 缺少对应 rule id，或 when 数目不匹配 | 检查日志中的 ValueError，并对照 `rule["when"]` |
| rules.json 被改写 | `load_rules` 或其他模块直接写入了磁盘规则 | 检查首次 and 末次 hash 差异 |
| manual_until 不合理 | `manual_takeover_s` 配置异常或命令未设置 | 查看 remaining 输出值 |
| 互锁未生效 | interlocks 配置或 agent.step 逻辑中互锁顺序异常 | 对比 `driver.states["pad"]` 和 `driver.states["fans"]` |
| max_on_min 失效 | actuators 配置缺失、名称不一致、驱动运行时计时代入异常 | 检查 fan 配置和 runtime 设定 |
| 安全态未阻止手动覆盖 | safety_active、effective_safe、safe_state 分支异常 | 检查 `agent.safe_mode` |
| 重启安全窗未按预期阻断 | `restart_safe_devices` 或 `restart_safe_hold_s` 配置异常 | 核对源配置和 Agent 初始化参数 |
| reload 不生效 | `rules` 路径错误、JSON 格式损坏、label 未写入 | 直接读取临时 rules.json 内容 |

### 典型失败样例

1. **Hysteresis 条件数量不匹配**  
   `load_rules` 要求 overrides 的子条件列表长度与原规则 `when` 列表一致。若配置新增了一个条件但没有增加 hysteresis 条目，会抛出参数错误。

2. **rules.json 为空或非列表**  
   `load_rules` 会校验规则类型必须是 list，否则报错。

3. **interlock 引用了未知设备**  
   `Agent.__init__` 会校验互锁目标设备和所需设备是否都在 `actuator_order` 中。

4. **restart_safe_devices 包含未知设备**  
   同样会在 Agent 初始化时抛出配置校验错误。

5. **reload 后 label 未更新**  
   可能是规则路径写错、文件编码问题、或者 Agent.rules_path 指向旧位置。

**章节来源**
- [edge/agent.py:35-106](../../../../edge/agent.py#L35-L106)
- [tools/p3_edge_config_check.py:33-50](../../../../tools/p3_edge_config_check.py#L33-L50)

## 性能与运行特性

| 维度 | 行为 |
|---|---|
| **启动成本** | 只加载 YAML、规则和初始化 Agent，不建立真实 MQTT 连接 |
| **磁盘 IO** | 1 次默认规则哈希读取，1 次 copy，若干次临时文件读写 |
| **CPU 成本** | 规则 eval 仅在 step 中触发少量步数，通常很小 |
| **并发** | 单进程串行执行，无线程竞争 |
| **I/O 暴露面** | 主要位于临时目录，运行结束后由 `TemporaryDirectory` 清理 |
| **外部依赖风险** | 依赖 `yaml`、`hashlib`、内置库，以及 `edge/agent.py` 及其子模块 |

由于该脚本只是单元测试形态，不模拟长期 soak，因此不应把它当作压力测试工具。对于长时间可靠性测试，仓库还另有 soak 脚本。

**章节来源**
- [tools/p3_edge_config_check.py:1-32](../../../../tools/p3_edge_config_check.py#L1-L32)
- [tools/p3_edge_config_check.py:44-115](../../../../tools/p3_edge_config_check.py#L44-L115)

## 故障排查清单

当断言失败时，可按以下顺序检查：

1. **确认入口配置存在**  
   检查 `智能系统-演示/edge/config.yaml` 是否能被读取并解析为 dict。

2. **确认默认规则文件存在**  
   检查 `智能系统-演示/edge/rules/default_rules.json`。

3. **检查临时目录权限**  
   若写入 `edge.db` 或 `rules.json` 失败，通常是 Windows 路径或权限问题。

4. **检查 `ManualTakeoverS` 配置**  
   如果是从 `config.yaml` 加载的行为异常，确认 `manual_takeover_s` 是数字且在 `Agent.__init__` 中被转换。

5. **检查互锁表**  
   `pad:[fans]` 表示 pad 的开启需要 fans 同时开启；若 fans 未开，pad 应保持关闭。

6. **检查 actuator 配置**  
   `actuators.fans.max_on_min` 应为非负数；若为 0 则可能直接禁止 fan 长开。

7. **检查安全态**  
   `safe_state` 与 `safe_mode` 的交互必须保证 critical 数据丢失或安全窗口期间不能反向打开危险设备。

8. **检查重启安全设备**  
   `restart_safe_devices` 必须出现在 `actuator_order` 中。

9. **检查 reload 路径**  
   如果 reload 不生效，检查 `cfg["rules"]`、Agent 的 `rules_path`、以及 JSON 内容是否写入成功。

10. **检查 Agent.stop() 是否被调用**  
    脚本在 finally 块中调用 `agent.stop()`，用于关闭持久化存储。

**章节来源**
- [tools/p3_edge_config_check.py:33-115](../../../../tools/p3_edge_config_check.py#L33-L115)
- [edge/agent.py:35-106](../../../../edge/agent.py#L35-L106)
- [edge/agent.py:277-283](../../../../edge/agent.py#L277-L283)

## 安全状态机接口同步指南

如果 `edge/agent.py` 的安全状态机接口发生变化，需要同步考虑修改或扩展以下位置：

### 必须同步的位置

| 变更类型 | 需要同步的检查点 |
|---|---|
| `load_rules` 签名变化 | 测试调用的 `(path, overrides)` 参数仍有效 |
| `Agent.__init__` 新增必需参数 | `p3_edge_config_check.py` 中 `Agent(cfg, str(temp), args)` 仍需成立 |
| `manual_takeover_s` 类型变化 | 断言 `abs(agent.manual_takeover_s - 7) < 1e-9` 可能失效 |
| `apply_command` 新增返回结构 | 虽然本测试未解析 ack，但若安全拦截行为变化，may still affect state |
| `manual_until` 数据结构变化 | 直接访问 `agent.manual_until["fans"]` 的代码必须同步 |
| `step()` 新增关键保护分支 | 互锁、max_on_min、safe_mode 相关断言必须验证 |
| `safety_active` 语义变化 | 影响“手动接管不覆盖安全态”和“重启安全窗”两类断言 |
| `reload_rules` 签名或行为变化 | label 变更断言必须适配 |
| `Agent.stop` 行为变化 | finally 中 `agent.stop()` 必须继续可调用 |

### 建议补充的断言方向

如果 Agent 安全状态机演进到更复杂模型，建议在 `p3_edge_config_check.py` 中增加：

- 明确断言 `effective_safe` 而非仅 `safe_mode`；
- 断言 `safety_active()` 返回值与 restart window 时间戳一致；
- 断言 `reload_rules()` 后 hysteresis 仍被合并；
- 断言安全态下 `apply_command` 返回错误或被拒绝；
- 断言重启安全窗口结束时能触发一次性日志。

```mermaid
flowchart TD
    AgentEvolve["edge/agent.py 安全状态机演进"] --> CheckSignatures["检查 load_rules 与 Agent 接口"]
    CheckSignatures --> CheckFields["检查 manual_until/safe_mode/effective_safe"]
    CheckFields --> CheckBehavior["重新验证 T2/T6 行为假设"]
    CheckBehavior --> UpdateTests["更新 p3_edge_config_check.py 断言"]
    UpdateTests --> AddCoverage["增加 reload_hysteresis 与 command_safety 断言"]
```

**图表来源**
- [tools/p3_edge_config_check.py:33-105](../../../../tools/p3_edge_config_check.py#L33-L105)
- [edge/agent.py:35-153](../../../../edge/agent.py#L35-L153)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

**章节来源**
- [tools/p3_edge_config_check.py:33-105](../../../../tools/p3_edge_config_check.py#L33-L105)
- [edge/agent.py:35-153](../../../../edge/agent.py#L35-L153)
- [edge/agent.py:164-283](../../../../edge/agent.py#L164-L283)

## 结论

`p3_edge_config_check.py` 的核心价值是用最小依赖验证 `edge/config.yaml` 如何通过 `Agent` 影响实际的边缘控制行为。它绕过了完整部署，转而关注：

- 配置加载是否正确；
- 规则文件是否只读；
- 手动接管是否具有超时；
- 互锁是否正确阻止危险设备；
- 执行器保护是否可以配置；
- 安全态是否能覆盖手动覆盖；
- 重启安全窗口能否暂阻危险设备；
- 规则热加载是否真实生效。

对使用者而言，判断测试结果的首要依据是终端输出的 PASS/FAIL 行和最终的 `N/PASS` 计数；对维护者而言，应该优先维护 `edge/config.yaml`、`default_rules.json` 和 `edge/agent.py` 之间的契约一致性。