# 实时接入与 WebSocket 协议

<cite>
**本文引用的文件**   
- [智能系统-演示/src/live.js](../../../../src/live.js)
- [智能系统-演示/src/engine.js](../../../../src/engine.js)
- [智能系统-演示/src/main.js](../../../../src/main.js)
- [智能系统-演示/server/app.py](../../../../server/app.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件总览](#核心组件总览)
4. [架构总览](#架构总览)
5. [LiveEngine 接口设计](#liveengine-接口设计)
6. [WebSocket 连接与认证流程](#websocket-连接与认证流程)
7. [服务端事件协议](#服务端事件协议)
8. [客户端控制指令流程](#客户端控制指令流程)
9. [pending/ack 状态跟踪与断线同步](#pendingack-状态跟踪与断线同步)
10. [LiveEngine 与 Engine 的接口差异](#liveengine-与-engine-的接口差异)
11. [UI 注入方式](#ui-注入方式)
12. [性能与安全考虑](#性能与安全考虑)
13. [故障诊断指南](#故障诊断指南)
14. [结论](#结论)

## 引言
本文聚焦于实时大屏前端中的 `src/live.js`，完整说明 `LiveEngine` 如何连接后端、如何处理遥测与环境数据、如何发送设备控制指令，以及它与本地模拟 `Engine` 的关系。同时给出服务端 `/ws` 和 `/api/cmd` 的职责边界，便于排查 Token、重连、命令回执和环境状态不同步等问题。

## 项目结构定位
本项目的实时能力集中在以下文件：
- `智能系统-演示/src/live.js`：实时引擎实现，负责 WebSocket、REST 轮询、状态缓存及 UI 回调。
- `智能系统-演示/src/engine.js`：纯本地模拟引擎，用于离线演示。
- `智能系统-演示/src/main.js`：页面主逻辑，选择使用 LiveEngine 或 Engine，并把两者统一的字段暴露给渲染层。
- `智能系统-演示/server/app.py`：FastAPI 服务，提供 REST API、可选鉴权中间件和 `/ws` WebSocket 广播通道。

```mermaid
graph TB
  UI["浏览器界面<br/>main.js 渲染"] --> LE["LiveEngine<br/>src/live.js"]
  UI --> EN["Engine<br/>src/engine.js"]
  LE -- "HTTP /api/*" --> S["服务器 FastAPI<br/>server/app.py"]
  LE -- "WS /ws" --> S
  EN -- "本地模拟" --> UI
```

**图示来源**
- [智能系统-演示/src/live.js:1-330](../../../../src/live.js#L1-L330)
- [智能系统-演示/src/engine.js:1-318](../../../../src/engine.js#L1-L318)
- [智能系统-演示/src/main.js:1-304](../../../../src/main.js#L1-L304)
- [智能系统-演示/server/app.py:200-567](../../../../server/app.py#L200-L567)

**章节来源**
- [智能系统-演示/src/live.js:1-50](../../../../src/live.js#L1-L50)
- [智能系统-演示/src/main.js:1-30](../../../../src/main.js#L1-L30)
- [智能系统-演示/server/app.py:200-260](../../../../server/app.py#L200-L260)

## 核心组件总览
| 组件 | 角色 | 关键行为 |
|---|---|---|
| `LiveEngine` | 实时数据接入层 | 构造带 token 的 ws:// URL；订阅环境遥测、设备状态、告警、边缘在线信息；通过 `/api/cmd` 下发控制；15 秒同步一次全量状态；记录 pending 控制任务。 |
| `Engine` | 本地演示引擎 | 维护时间驱动的环境模拟值、策略规则、曲线和告警；不发起任何网络请求。 |
| `main.js` | UI 调度器 | 按 URL 参数决定注入 `LiveEngine` 还是 `Engine`；为两种引擎统一暴露 `env`、`act`、`rules`、`alarmList` 等字段。 |
| `app.py` | 服务端入口 | 提供 REST API；对 `/api/*` 实施可选鉴权；在 `/ws` 中广播 hub 消息，并为新连接快照最新环境、设备和告警。 |

**章节来源**
- [智能系统-演示/src/live.js:10-50](../../../../src/live.js#L10-L50)
- [智能系统-演示/src/engine.js:1-30](../../../../src/engine.js#L1-L30)
- [智能系统-演示/src/main.js:1-25](../../../../src/main.js#L1-L25)
- [智能系统-演示/server/app.py:430-520](../../../../server/app.py#L430-L520)

## 架构总览
LiveEngine 既读又写：读取端靠 WebSocket，写入端靠 HTTP `/api/cmd`；所有状态变化都通过 `emit()` 通知 UI。

```mermaid
sequenceDiagram
  participant Client as "浏览器<br/>LiveEngine"
  participant Server as "FastAPI<br/>server/app.py"
  participant Ingest as "Hub/Ingest"

  Client->>Client: "从 URL 查询参数或 localStorage 读取 token"
  Client->>Server: "HTTP GET /api/overview, /api/history …"
  Client->>Server: "WebSocket 建立 ws:// 或 wss:// /ws?token=..."
  Server-->>Client: "快照 env、devices、alarms、edge"
  loop 后台轮询
    Client->>Server: "每 15 秒刷新全量状态"
  end
  Client->>Server: "POST /api/cmd { device, action }"
  Server->>Ingest: "转发至边缘控制链路"
  Server-->>Client: "返回 ack { ok, on, requestId }"
  Ingest-->>Server: "下游设备状态更新"
  Server-->>Client: "WS state / telemetry / alarm / edge"
```

**图示来源**
- [智能系统-演示/src/live.js:50-130](../../../../src/live.js#L50-L130)
- [智能系统-演示/src/live.js:208-330](../../../../src/live.js#L208-L330)
- [智能系统-演示/server/app.py:460-567](../../../../server/app.py#L460-L567)

## LiveEngine 接口设计
`LiveEngine` 对外暴露的对象结构与 `Engine` 保持一致，以便 UI 不需要区分数据来源：

| 字段/属性 | 含义 | 数据来源 |
|---|---|---|
| `isLive` | 是否真实实时模式 | 构造函数硬编码为 `true` |
| `speed` | 回放速度，实时模式下通常保持原值 | 未主动推进 |
| `mode` | 当前控制模式 | 由 UI 触发 `setMode()` 更新 |
| `env` | 当前环境遥测 `temp/hum/lux/co2/moist` | WS `telemetry` 或 `/api/overview` |
| `out` | 棚外/气象站输出，如温度、风速 | 主要由 `/api/overview` 填充，部分保留旧字段 |
| `act` | 设备开关集合 `{device: boolean}` | 初始化时由 `DEVICES` 生成，再由 WS/state 和 overview 覆盖 |
| `deviceInfo` | 每个设备的详细信息 | WS `state` 或 `/api/overview.devices` |
| `alarmList` | 最近告警列表 | `/api/alarms` 及 WS `alarm` |
| `events` | 客户端事件日志 | `pushEvent`，最多保留 60 条 |
| `series` / `historySeries` / `historyX` | 历史曲线数据 | WS `applyEnv` 追加并裁剪到 360 点 |
| `rules` / `ruleHit` | 规则列表与命中状态 | `/api/rules` + `updateRuleHits` |
| `reportRows` / `today` / `ppHistory` | 日报与植保历史 | `/api/report/daily` |
| `pending` | 正在等待回执的控制任务 | 操作开始时加入 Set |
| `stale` | 传感器超时的点位 | 来自 overview/telemetry |
| `safeMode` | 安全降级标志 | 来自 overview/env |
| `connected` | WebSocket 是否处于打开状态 | onopen/onclose |
| `status` | 面向用户的连接状态文本 | 多种来源合并计算 |
| `edgeOnline` | 边缘机在线标志 | WS `edge` 或 overview.edge |
| `envTs` | 最新环境数据的 ts 时间戳 | 用于格式化时间和去重 |
| `token` / `authHandler` | Token 与 401 处理钩子 | 构造函数与 main.js 注入 |
| `tickFns` | UI tick 回调集合 | `onTick(fn)` 注册，`emit()` 调用 |

该设计的关键是 `engine.emit()`：每次重要状态变更都会遍历所有注册监听器，把当前 `LiveEngine` 对象传给 UI，因此 UI 可一次性读取所有字段重新渲染。

**章节来源**
- [智能系统-演示/src/live.js:10-45](../../../../src/live.js#L10-L45)
- [智能系统-演示/src/live.js:132-206](../../../../src/live.js#L132-L206)
- [智能系统-演示/src/live.js:276-330](../../../../src/live.js#L276-L330)

## WebSocket 连接与认证流程
### URL 构造
`connect()` 中以 `this.apiBase` 为基础路径构造 `/ws`。如果当前页面协议以 `http` 开头，则自动将协议替换为 `ws`，否则替换为 `wss`。若存在 token，则将 token 作为查询参数附加。

这导致实际连接目标通常是：
- 开发调试：`ws://localhost:8080/ws?token=xxx`
- 生产 HTTPS：`wss://example.com/ws?token=xxx`
- 非 HTTP 环境：回退到 `http://127.0.0.1:8080`

`apiBase` 的来源是：
- 若 `location.protocol` 以 `http` 开头：使用空字符串，即当前 origin。
- 其他情况：使用 `http://127.0.0.1:8080`，方便 Electron 等外壳调试。

### 认证失败与 Token 输入框
当 `request()` 发起任意 `/api/*` 请求并获得 `401` 时，会调用已设置的 `authHandler()`。`main.js` 在 `source=live` 模式下创建令牌输入框，并将它赋值给 `engine.authHandler`。收到 `401` 后移除隐藏类名，让用户输入新 token；提交后调用 `engine.setToken(value)` 保存至 `localStorage`，然后关闭面板、停止旧连接、重建连接。

URL 中的 `token` 会在首次加载时写入 `localStorage`，并从浏览器地址栏中删除，避免用户误复制过期链接。

### 连接状态
| WebSocket 事件 | 行为 |
|---|---|
| `onopen` | `connected=true`，清空重试计数，显示“实时链路已连接”，再次 `refreshAll()` |
| `onmessage` | 根据 `type` 分派到 `applyEnv`、`applyState`、`edge`、`alarm` |
| `onclose` | 设置 `connected=false`；状态提示包含自动重连；按指数退避最短延迟重连，最大 30 秒；重试前先 `refreshAll()`，再 `connect()` |
| `onerror` | 仅触发一次错误回调，随后正常走 close；具体断开原因应结合浏览器开发者工具查看 |

```mermaid
flowchart TD
  Start["点击连接或 401 后重建"] --> Build["构造 /ws 地址并附加 token"]
  Build --> Open{"WebSocket 打开？"}
  Open -->|是| Connected["connected=true<br/>状态=实时连接<br/>刷新全量状态"]
  Open -->|否| CloseEvent["onclose 处理"]
  CloseEvent --> Wait["指数退避等待<br/>最小 1 秒，上限 30 秒"]
  Wait --> Refresh["先 refreshAll()"]
  Refresh --> Reconnect["再次 connect()"]
  Reconnect --> Open
```

**图示来源**
- [智能系统-演示/src/live.js:214-252](../../../../src/live.js#L214-L252)
- [智能系统-演示/src/live.js:305-329](../../../../src/live.js#L305-L329)
- [智能系统-演示/src/main.js:8-24](../../../../src/main.js#L8-L24)
- [智能系统-演示/src/live.js:32-43](../../../../src/live.js#L32-L43)

**章节来源**
- [智能系统-演示/src/live.js:32-43](../../../../src/live.js#L32-L43)
- [智能系统-演示/src/live.js:214-252](../../../../src/live.js#L214-L252)
- [智能系统-演示/src/main.js:8-24](../../../../src/main.js#L8-L24)
- [智能系统-演示/server/app.py:480-510](../../../../server/app.py#L480-L510)

## 服务端事件协议
服务端在 WebSocket 建立成功后发送四类消息：

### 1. 环境遥测 `telemetry`
- 类型字段：`{ type: "telemetry", data: {...} }`
- `data` 典型字段：
  - `temp`：棚内温度
  - `hum`：湿度
  - `lux`：光照强度
  - `co2`：二氧化碳浓度
  - `moist`：基质含水量
  - `solar`：太阳辐射（新增）
  - `hour`：小时浮点值（新增）
  - `ts`：时间戳，用于历史曲线对齐与去重
  - `stale`：超时时限未更新的点位列表
  - `safeMode`：安全降级标志

客户端进入 `applyEnv(env, append=true)`，将所有有效数值填入 `this.env`，并根据 `env.ts` 增量追加历史曲线；每条曲线最长保留 360 个样本点。

### 2. 设备状态变更 `state`
- 类型字段：`{ type: "state", data: { device, ... } }`
- 必须包含 `device`，且值需属于已知设备集合。
- `data.on` 表示设备最终状态。
- 其余字段合并进 `deviceInfo[device]`，供 UI 显示更多信息。

### 3. 边缘机在线状态 `edge`
- 类型字段：`{ type: "edge", data: { online, ageS, heartbeat } }`
- `online` 为布尔值，客户端据此切换“边缘离线”或“实时连接”。
- `ageS`、`heartbeat` 可由监控展示；当前主要依赖 `online`。

### 4. 告警事件 `alarm`
- 类型字段：`{ type: "alarm", data: { ts, msg, level } }`
- 客户端将其标准化为统一格式：`{ ts, t, level, msg }`。
- 如果同一条告警已经存在，不再重复插入。
- 告警数组最大长度为 50。

### 连接初始快照
新连接会被投递以下内容：
1. 最新的 `telemetry` 数据；
2. 每个设备一次 `state` 快照；
3. 最多 50 条历史告警；
4. 当前 `edge` 在线信息。

```mermaid
sequenceDiagram
  participant WS as "WebSocket /ws"
  participant Client as "LiveEngine"

  WS-->>Client: "{\"type\":\"telemetry\",\"data\":{...}}"
  Client->>Client: "applyEnv(data)"
  loop 对所有设备
    WS-->>Client: "{\"type\":\"state\",\"data\":{\"device\":id,\"on\":bool,...}}"
    Client->>Client: "applyState(data)"
  end
  loop 最近告警
    WS-->>Client: "{\"type\":\"alarm\",\"data\":{ts,msg,level}}"
    Client->>Client: "标准化并合并"
  end
  WS-->>Client: "{\"type\":\"edge\",\"data\":{\"online\":bool,...}}"
  Client->>Client: "更新 edgeOnline 与 status"
```

**图示来源**
- [智能系统-演示/src/live.js:132-195](../../../../src/live.js#L132-L195)
- [智能系统-演示/server/app.py:492-510](../../../../server/app.py#L492-L510)

**章节来源**
- [智能系统-演示/src/live.js:132-195](../../../../src/live.js#L132-L195)
- [智能系统-演示/server/app.py:492-510](../../../../server/app.py#L492-L510)

## 客户端控制指令流程
注意：客户端侧的实际 control 事件是通过 HTTP `/api/cmd` 发送的 JSON 体，而不是 WebSocket 消息。其载荷为：

```text
{
  "device": 设备 id,
  "action": "on" | "off" | "toggle"
}
```

当前 `LiveEngine.toggle(id)` 的逻辑是：
1. 若设备未知或已在 `pending` 中，直接返回；
2. 立即把设备加入 `pending` 并刷新 UI；
3. POST 到 `/api/cmd`，载荷为 `{ device: id, action: current_on ? "off" : "on" }`；
4. 成功时把 `act[id]` 设置为回执中的 `ack.on`，记录事件日志；
5. `finally` 块总是删除 `pending`；
6. 若超时或服务端拒绝，记录警告事件并抛出异常，供 `main.js` 的捕获链处理。

服务端 `/api/cmd` 接收 Pydantic 模型 `CommandRequest`，校验 `device` 长度与非法字符、校验 `action` 必须是 `on/off/toggle`，然后通过 `ingest.send_command` 下发，最终返回回执或相应错误码。

```mermaid
sequenceDiagram
  participant UI as "用户交互"
  participant Live as "LiveEngine"
  participant HTTP as "/api/cmd"
  participant S as "FastAPI"
  participant Hub as "Hub/Ingest"

  UI->>Live: "toggle(device)"
  Live->>Live: "pending.add(device)"
  Live->>HTTP: "POST { device, action }"
  HTTP->>S: "鉴权 → 参数校验"
  S->>Hub: "send_command(device, action)"
  Hub-->>S: "command_ack 或 None"
  S-->>HTTP: "{ ok, on, requestId } 或 HTTP 错误"
  HTTP-->>Live: "ack"
  Live->>Live: "clear pending<br/>刷新 UI 与事件"
  note over Live,S: "WS 后续可能推送 state 或 overview"
```

**图示来源**
- [智能系统-演示/src/live.js:238-275](../../../../src/live.js#L238-L275)
- [智能系统-演示/server/app.py:511-540](../../../../server/app.py#L511-L540)

**章节来源**
- [智能系统-演示/src/live.js:238-275](../../../../src/live.js#L238-L275)
- [智能系统-演示/server/app.py:500-519](../../../../server/app.py#L500-L519)

## pending/ack 状态跟踪与断线同步
### pending 机制
`Pending` 是一个 `Set`，用于防止重复点击同一设备。点击后立即添加，并在 try/catch/finally 结束时移除。UI 层面把 `engine.pending.has(id)` 渲染为“锁定/待确认”样式，且禁用切换按钮。

### ack 与超时
当前实现没有独立的超时计时器：控制权依赖 `/api/cmd` 本身的超时语义。若请求成功但 `!ack.ok`，客户端抛出“边缘机拒绝指令”错误；若请求抛错，客户端也记录“控制失败”警告。无论成功还是失败，`finally` 都会清理 `pending`。

需要注意：若 WebSocket 断开后长时间未恢复，而 UI 仍显示 pending，可能的原因是 UI 没有重新渲染。因为 `toggle` 本身不会触发 `emit()` 的成功回调路径；所以 `main.js` 应在 Promise resolve/reject 后调用一次 `showPop(id)` 或触发 `render()`。代码中确实有针对 Live 模式异步结果的重渲染分支，用于弹窗场景，但列表项仍需外部保证刷新。

### 断线后需要重新同步
`onclose` 中会执行：
1. `refreshAll()`：重新拉取 overview、历史、报告、规则和告警；
2. `connect()`：重建 WebSocket，并再次获得新的 state/telemetry 快照。

因此正常情况下，断线重连后 UI 会从后端重新同步 `act`、`deviceInfo`、`alarmList` 和 `stale/safeMode`。若 UI 仍然异常，首先检查：
- 是否有定时器继续调用 `render()`；
- 是否在重连过程中被阻止了 `emit()`；
- 401 后是否调用了 `setToken` 并完成重启；
- 是否存在多个 UI 刷新竞争导致状态不一致。

```mermaid
flowchart TD
  Click["点击设备"] --> Pending["加入 pending 集"]
  Pending --> Request["POST /api/cmd"]
  Request --> AckOk{"请求成功且 ok？"}
  AckOk -->|是| Apply["应用 ack.on<br/>清除 pending"]
  AckOk -->|否| Error["记录失败事件<br/>抛出异常<br/>finally 中清除 pending"]
  Disconnect["断线"] --> ReSync["refreshAll()"]
  ReSync --> ReConnect["connect()"]
```

**图示来源**
- [智能系统-演示/src/live.js:238-275](../../../../src/live.js#L238-L275)
- [智能系统-演示/src/live.js:253-255](../../../../src/live.js#L253-L255)
- [智能系统-演示/src/live.js:227-251](../../../../src/live.js#L227-L251)

**章节来源**
- [智能系统-演示/src/live.js:214-275](../../../../src/live.js#L214-L275)
- [智能系统-演示/src/main.js:45-67](../../../../src/main.js#L45-L67)

## LiveEngine 与 Engine 的接口差异
| 特性 | LiveEngine | Engine |
|---|---|---|
| 数据源 | 后端 WebSocket + REST 轮询 | 纯内存模拟 |
| `start()` | 初始同步 + 开始 WS 连接 + 启动 15 秒轮询 | 启动 1 秒步进定时器 |
| `env` | 接收服务端遥测数据 | 由物理近似公式递增更新 |
| `act` | 从 `/api/overview.devices` 或 WS `state` 同步 | 本地手动/策略修改 |
| `toggle(id)` | 向后端发送控制指令并等待回执 | 只反转本地状态 |
| `pending` | 控制任务队列 | 无此状态 |
| `connected` | 记录 WS 连接状态 | 不使用 |
| `status` | “实时连接”“边缘离线”“后端连接失败”等 | 一般不更新或沿用默认值 |
| `refreshAll()` | 同步 overview/history/report/rules/alarms | 不存在 |
| `applyEnv()/applyState()` | 接收后端消息并更新内部数据 | 不存在 |
| `setToken()` | 设置 token 并重连 | 不存在 |
| 运行时开销 | 网络 I/O、定时同步、WebSocket 监听 | CPU 周期模拟物理过程 |
| 适合场景 | 真实边缘设备运行环境 | 本地演示、离线测试 |

UI 层通过 `main.js` 的三元表达式选择引擎：
```js
const engine = liveMode ? new LiveEngine() : new Engine();
```
之后 UI 始终访问 `engine.env`、`engine.act`、`engine.rules`、`engine.alarmList`、`engine.events` 等公共字段，从而复用同一套渲染逻辑。

**章节来源**
- [智能系统-演示/src/main.js:1-10](../../../../src/main.js#L1-L10)
- [智能系统-演示/src/engine.js:30-120](../../../../src/engine.js#L30-L120)
- [智能系统-演示/src/live.js:10-50](../../../../src/live.js#L10-L50)

## UI 注入方式
`main.js` 的注入逻辑如下：

1. 判断 `source=live`：若是，则实例化 `LiveEngine`，否则实例化 `Engine`。
2. Live 模式下创建隐藏的表单容器，内含密码输入框、“连接”按钮和本地存储说明。
3. 将容器添加到 `document.body`。
4. 设置 `engine.authHandler`，当后端返回 `401` 时显示输入框。
5. 表单提交时读取输入值、调用 `engine.setToken`，并隐藏面板。
6. 若 URL 已有 `token`，立即保存到 `localStorage`，然后从地址栏去除，避免泄露。
7. 设备列表、模式切换、Tab 切换、三维场景、告警列表、小折线图等全部使用统一的 `engine` 对象渲染。

特别注意：
- Live 模式下，模式按钮被禁用，标题说明实时模式由边缘策略控制，单次手动接管约 60 秒。
- Live 状态下“边缘离线”和“MQTT 离线”的状态文案由 `LiveEngine.status` 生成。
- 图表中 co2、moist 等点只在 Live 模式下显示引擎提供的系列，否则使用模拟缓冲。

**章节来源**
- [智能系统-演示/src/main.js:8-24](../../../../src/main.js#L8-L24)
- [智能系统-演示/src/main.js:25-77](../../../../src/main.js#L25-L77)
- [智能系统-演示/src/main.js:104-210](../../../../src/main.js#L104-L210)
- [智能系统-演示/src/main.js:211-260](../../../../src/main.js#L211-L260)

## 性能与安全考虑
### WebSocket 重连间隔
- 指数退避起步延迟为 1 秒。
- 每次重试将 `retry += 1`，计算 `Math.min(30000, 1000 * 2 ** retry)`，最大不超过 30 秒。
- 重连前会调用 `refreshAll()`，使下一次 `connect()` 具备最新 REST 上下文。

潜在问题：
- 当前实现缺少上限保护，`retry` 长期增长可能导致指数退避很快达到 30 秒上限；不过 30 秒上限可防快速风暴。
- 建议增加最大重试次数或稳定窗口，例如连续成功几次后重置 `retry`。
- 如果频繁触发 `onerror`，会导致频繁 `close()`；生产环境应配合网络健康检查和更严格的断线判据。

### 队列大小限制
- 环境曲线和全局历史曲线都限制在 360 个点。
- 客户端事件日志限制 60 条。
- 告警列表限制 50 条。
- 服务端 hub 最大大小为 8，代表 WebSocket 连接的入队规模；`/api/history` 的历史步长和服务端 `HISTORY_STEPS`、数据库采样间隔共同影响数据量。
- 这些限制能有效防止长时间打开页面后内存持续增长。

### Token 过期处理
- `401` 触发 `authHandler`，引导用户重新输入 token。
- `setToken()` 保存 `localStorage`，并关闭旧连接、重置重试计数后再重新启动。
- 但 `LiveEngine` 目前没有定期刷新 token 的机制；如果后端 Token 单独轮换，应在登录成功后由上层刷新并主动设置。
- 注意：`Authorization: Bearer` 头由 `request()` 对 `/api/*` 添加，但 WebSocket URL 中的 token 通过 `wsUrl.searchParams.set('token', this.token)` 附加，两者路径一致。

### 生产环境 HTTPS/WSS 与鉴权
- 若页面通过 HTTPS 加载，`LiveEngine.connect()` 会把 `/ws` 提升为 `wss://`。
- 服务端 CORS 允许的前缀正则目前仅匹配 `http://localhost`、`http://127.0.0.1` 及其端口形式；生产跨域时必须调整 `CORS` 配置或使用同域部署。
- `auth.enabled=false` 时，服务端会将未登录请求视为匿名身份继续运行，因此调试时可以跳过认证。
- `auth.enabled=true` 时：
  - 未授权访问 `/api/*` 返回 `401`；
  - 权限不足返回 `403`；
  - `/ws` 中若启用鉴权且身份为匿名，会以关闭码 `1008` 断开连接。
- 生产环境应：
  - 仅部署 HTTPS；
  - 开启 `auth.enabled`；
  - 配置可信 CORS 白名单；
  - 限制 Token 有效期和作用域；
  - 禁止在 URL、日志或前端状态中泄露 Token；
  - 对 `/api/cmd` 做审计记录和最小权限控制。

**章节来源**
- [智能系统-演示/src/live.js:227-251](../../../../src/live.js#L227-L251)
- [智能系统-演示/src/live.js:147-195](../../../../src/live.js#L147-L195)
- [智能系统-演示/src/live.js:305-330](../../../../src/live.js#L305-L330)
- [智能系统-演示/server/app.py:238-260](../../../../server/app.py#L238-L260)
- [智能系统-演示/server/app.py:278-314](../../../../server/app.py#L278-L314)
- [智能系统-演示/server/app.py:460-510](../../../../server/app.py#L460-L510)

## 故障诊断指南
### 1. 401 Token 无效或未传递
**现象**
- `/api/*` 返回 401；
- WebSocket 连接建立后被迅速关闭；
- 界面弹出 Token 输入框。

**排查步骤**
1. 检查浏览器 Network 请求是否携带 Authorization 头或 query token。
2. 检查 WebSocket URL 是否包含 `?token=...`。
3. 确认 `server.app.py` 中 `auth.enabled` 是否为真。
4. 如果使用环境变量设置 admin/guest token，确认容器或进程是否真正读到 `ADMIN_TOKEN`/`GUEST_TOKEN`。
5. 检查后端日志中 `/api/auth/login` 或鉴权中间件的拒绝记录。

**相关代码位置**
- [智能系统-演示/src/live.js:32-43](../../../../src/live.js#L32-L43)
- [智能系统-演示/src/main.js:8-24](../../../../src/main.js#L8-L24)
- [智能系统-演示/server/app.py:214-252](../../../../server/app.py#L214-L252)
- [智能系统-演示/server/app.py:480-510](../../../../server/app.py#L480-L510)

### 2. WebSocket 断开后事件丢失
**现象**
- 短暂断线后，UI 中某些环境点或告警缺失；
- 断线期间用户操作未看到期望的状态变化。

**可能原因**
- WS 断线时没有独立排队队列：后端 hub 按连接注册通道，断线后尚未到达的事件会丢失。
- 客户端重连时先发 `refreshAll()` 获取 overview/history 等全量数据，再发 `connect()` 恢复 WS，但若 UI 没有在重连期间刷新，可能暂时看到陈旧状态。

**缓解措施**
- 重连后依赖 snapshot 消息恢复 environment、devices、alarms、edge；
- 确保 UI 渲染器订阅 `engine.onTick` 且不受断线中断；
- 对关键控制操作可增加本地暂存队列；
- 若断线频繁，优先排查网络、反向代理和后端 broker 可用性。

**相关代码位置**
- [智能系统-演示/src/live.js:227-252](../../../../src/live.js#L227-L252)
- [智能系统-演示/server/app.py:492-510](../../../../server/app.py#L492-L510)

### 3. 设备一直处于 pending 状态
**现象**
- 点击设备后开关按钮变灰，设备标记 pending，但长时间不恢复。

**可能原因**
1. `/api/cmd` 请求失败、超时或被拒绝。
2. 后端 Broker 不可用或边缘机未应答，导致返回 503、504 或异常。
3. UI 未在 Promise resolve/reject 后刷新；虽然 `LiveEngine.toggle` 的 finally 会清理 pending，但 DOM 状态仍可能陈旧。
4. 用户重复点击设备，但由于 pending 已在 finally 中清理，这种情况更多会走“忽略已 pending”的快速返回路径。

**排查步骤**
1. 查看浏览器控制台中的 “控制失败” 警告事件。
2. 检查后端 `/api/cmd` 返回值；关注 503（Broker 不可用）、504（ack 超时）、422（参数非法）。
3. 检查 `main.js` 中对 Live 模式异步 toggle 的重渲染逻辑是否被触发。
4. 验证后端 edge 是否在线、MQTT broker 是否正常。

**相关代码位置**
- [智能系统-演示/src/live.js:238-275](../../../../src/live.js#L238-L275)
- [智能系统-演示/server/app.py:511-533](../../../../server/app.py#L511-L533)
- [智能系统-演示/src/main.js:54-67](../../../../src/main.js#L54-L67)

### 4. 环境与设备状态不同步
**现象**
- UI 中某设备显示状态与真实边缘机不一致；
- 历史曲线突然停止或长时间不变。

**可能原因**
1. `/api/overview` 返回的 devices 数据与 WS `state` 不一致；后者通常更接近实时。
2. 边缘机离线或 MQTT down，导致遥测 stale。
3. 客户端只追加 `append=true` 的 telemetry 到 series，如果多条相同 `ts` 的数据到达，`lastPushedTs` 会去重。
4. `applyEnv` 和 `applyState` 分别更新 `env` 和 `act`，如果 UI 只监听其中一部分 `emit()`，可能出现部分字段陈旧。

**排查步骤**
1. 观察 `engine.connected` 是否为 true。
2. 检查 `engine.edgeOnline` 是否为 false，以及 `stale` 中是否包含对应点位。
3. 核对 `/api/overview` 的 `mqtt` 字段是否为 up。
4. 在网络面板中查看 `/api/overview` 和 WS 消息顺序，确认是否先拿到 overview 后收到 state。
5. 确保 UI 渲染函数能响应多次 `emit()`。

**相关代码位置**
- [智能系统-演示/src/live.js:67-146](../../../../src/live.js#L67-L146)
- [智能系统-演示/src/live.js:147-206](../../../../src/live.js#L147-L206)
- [智能系统-演示/server/app.py:420-458](../../../../server/app.py#L420-L458)

## 结论
`LiveEngine` 是该系统的实时前端桥接层：它将后端 WebSocket 的 telemetry、state、alarm 和 edge 消息，以及 REST 的全量概览数据，收敛为与本地 `Engine` 相同的对象接口。这种设计使得 UI 能在本地演示和真实生产环境之间无缝切换。

但在生产环境中，还需重点关注：
- WebSocket 重连策略的可观测性与上限保护；
- Token 生命周期管理与安全传输；
- CORS、HTTPS/WSS、最小权限访问；
- 控制命令的本地确认与 UI 一致性；
- 断线后全量同步是否真正反映到用户界面。

只要把这些契约、时序和容错点写进运维手册和生产 Checklist，就能大幅降低线上出现 Token 失效、控制卡死和数据不同步的概率。