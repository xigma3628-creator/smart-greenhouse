# FastAPI 后端与 API 参考

<cite>
**本文引用的文件**
- [app.py](../../../../server/app.py)
- [ingest.py](../../../../server/ingest.py)
- [alarms.py](../../../../server/alarms.py)
- [reports.py](../../../../server/reports.py)
- [config_store.py](../../../../server/config_store.py)
- [rules_store.py](../../../../server/rules_store.py)
- [auth.py](../../../../server/auth.py)
- [backup.py](../../../../server/backup.py)
- [push.py](../../../../server/push.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构与入口](#项目结构与入口)
3. [服务生命周期与组件装配顺序](#服务生命周期与组件装配顺序)
4. [认证与会话机制](#认证与会话机制)
5. [REST API 参考](#rest-api-参考)
6. [WebSocket 协议](#websocket-协议)
7. [内部服务详解](#内部服务详解)
8. [部署与集成示例](#部署与集成示例)
9. [依赖关系分析](#依赖关系分析)
10. [性能特性与注意事项](#性能特性与注意事项)
11. [故障排查指南](#故障排查指南)
12. [结论](#结论)

## 引言
本项目是草莓大棚监控系统服务器端实现，基于 FastAPI，承担以下职责：
- 加载并校验 YAML 配置、规则文件和运行令牌。
- 通过 MQTT 接入边缘设备遥测与命令回执。
- 将环境数据、设备状态、告警和边在线状态实时推送到 WebSocket 客户端。
- 暴露健康、概览、历史、报表、告警、审计、配置导入导出、备份与视频流元数据等 REST API。
- 可选支持 Web Push 和网页推送订阅。
- 通过审计服务记录登录、配置变更、规则更新等操作。

本参考文档聚焦后端代码结构、REST API、WebSocket 协议和内部服务实现，便于系统集成人员与运维人员直接对照源码定位问题。

## 项目结构与入口
| 模块 | 职责 |
|---|---|
| `server/app.py` | FastAPI 应用入口、路由、HTTP 中间件、Lifespan、WebSocket、CORS |
| `server/ingest.py` | MQTT 消费者、IngestService、Hub 广播与 ClientQueue |
| `server/alarms.py` | AlarmService：阈值判断、离线监控、WeCom Webhook、Web Push 转发 |
| `server/reports.py` | ReportService：按天聚合温湿度、照明时长、灌溉次数与报警数 |
| `server/config_store.py` | 配置文件校验、安全导出、原子写入、配置热重载 |
| `server/rules_store.py` | 边缘规则数组存储、校验、原子更新与审计 |
| `server/auth.py` | admin/guest Token 常量时间鉴权与身份对象 |
| `server/backup.py` | CLI 工具：打包 SQLite/YAML/规则为 zip，恢复完整站点 |
| `server/push.py` | Web Push 骨架：VAPID、订阅持久化、pywebpush 调用路径 |

```mermaid
graph TB
    APP["FastAPI 应用<br/>app.py"] --> AUTH["AuthService<br/>auth.py"]
    APP --> HUB["Hub / ClientQueue<br/>ingest.py"]
    APP --> ALARMS["AlarmService<br/>alarms.py"]
    APP --> INGEST["IngestService<br/>ingest.py"]
    APP --> REPORTS["ReportService<br/>reports.py"]
    APP --> STORE["ConfigStore<br/>config_store.py"]
    APP --> RULES["RulesStore<br/>rules_store.py"]
    APP --> PUSH["PushService<br/>push.py"]
    APP --> DB["数据库层<br/>db.py"]
    ALARMS --> HUB
    INGEST --> HUB
    ALARMS --> PUSH
```

**图表来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [app.py:201-L567](../../../../server/app.py#L201-L567)
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)

**分节来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)

## 服务生命周期与组件装配顺序
FastAPI 使用 `@asynccontextmanager lifespan(application)` 启动服务，其执行顺序如下：

1. 解析数据库路径、规则路径与配置文件路径；相对路径统一转为绝对路径。
2. 初始化 `Database`，传入 `alarm_dedup_s`。
3. 初始化最大容量为 8 的 `Hub`。
4. 初始化 `AlarmService`，并将其 push 回调注入。
5. 初始化 `IngestService`，并把 ingest 引用回传 alarm，以便离线检测使用。
6. 初始化 `ReportService`、`AuditService`、`RulesStore`。
7. 启动 alarm 监控任务，再启动 ingest MQTT 连接。
8. 把配置、配置文件路径、所有服务放入 `application.state`。
9. 进入 `yield`，等待请求处理。
10. 服务关闭时停止 ingest、等待 alarm 停止、关闭 push executor、关闭数据库。

```mermaid
sequenceDiagram
    participant Uvicorn as "Uvicorn"
    participant App as "FastAPI Lifespan"
    participant DB as "Database"
    participant Hub as "Hub"
    participant Alarms as "AlarmService"
    participant Ingest as "IngestService"
    participant Rules as "RulesStore"
    participant Reports as "ReportService"
    participant Audit as "AuditService"
    participant Push as "PushService"

    Uvicorn->>App: 启动
    App->>DB: 创建实例
    App->>Hub: 创建 maxsize=8
    App->>Alarms: 构造
    App->>Push: 构造
    Alarms-->>Push: set_push(push)
    App->>Reports: 构造
    App->>Rules: 构造（含规则热重载回调）
    App->>Ingest: 构造
    App->>Alarms: set_ingest(ingest)
    App->>Alarms: start()
    App->>Ingest: start()
    App->>App: application.state 注入所有服务
    Note over App: 进入 yield，开始处理 HTTP/WebSocket
    Uvicorn->>App: 关闭
    App->>Ingest: stop()
    App->>Alarms: await stop()
    App->>Push: close()
    App->>DB: close()
```

**图表来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [app.py:201-L209](../../../../server/app.py#L201-L209)
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)

**分节来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [app.py:201-L209](../../../../server/app.py#L201-L209)

### CORS、配置加载与组件装配要点
- CORS 仅允许来自本地 `localhost` 或 `127.0.0.1` 的前端，携带 `GET/POST/PUT/OPTIONS`，允许任意请求头。
- 配置加载顺序：默认配置 → YAML 文件 → 环境变量覆盖（MQTT、SITE、P2_DB_PATH、MTX_*、ADMIN_TOKEN/GUEST_TOKEN/WECOM_WEBHOOK）。
- `CONFIG` 全局加载一次；运行时可通过 `/api/config/import` 触发 `AlarmService.reload_config` 与 `IngestService.reload_config` 完成热更新。
- 未启用 auth 时，HTTP API 不强制返回 401，但仍把匿名身份注入到 `request.state.identity`。

**分节来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [app.py:211-L240](../../../../server/app.py#L211-L240)

## 认证与会话机制
认证由 `auth.py` 的 `AuthService` 与 app 中 HTTP 中间件共同完成。

| 项目 | 说明 |
|---|---|
| 支持的令牌角色 | `admin`、`guest` |
| 令牌来源 | `Authorization: Bearer <token>`、`X-Auth-Token` 请求头，或查询参数 `token` |
| 鉴权策略 | admin 可访问所有已保护的 API；guest 仅允许 GET、HEAD、OPTIONS |
| 匿名用户 | token 缺失或不匹配时为 anonymous，禁用 auth 时等价于 anonymous |
| 登录接口 | `/api/auth/login` POST，接收 `{ token }` |
| WebSocket 鉴权 | 优先使用 `?token=`，否则尝试 `authorization` 头的 Bearer token；匿名则关闭连接码 1008 |
| 安全性 | 使用 `hmac.compare_digest` 进行常量时间比对，避免时序侧信道 |

HTTP 401 响应体字段为 `detail`，内容为 `authentication required`；403 表示当前身份不是 admin。

**分节来源**
- [auth.py:1-L45](../../../../server/auth.py#L1-L45)
- [app.py:211-L239](../../../../server/app.py#L211-L239)
- [app.py:448-L478](../../../../server/app.py#L448-L478)

## REST API 参考

### 通用鉴权要求
下表中的“方法”列显示的是 FastAPI 装饰器定义的方法；中间件会统一拦截 `/api/` 下除 `/api/auth/login` 外的所有路由。

| URL | HTTP 方法 | 鉴权 | 主要用途 |
|---|---|---|---|
| `/api/overview` | GET | admin 或 guest | 环境、设备、告警、MQTT 与 edge 心跳 |
| `/api/control` | 无直接路由 | — | 见说明：“应改为 `/api/cmd`” |
| `/api/reports/daily` | 无直接路由 | — | 实际接口为 `/api/report/daily` |
| `/api/reports/summary` | 无 | — | 尚未实现单独 summary 路由；可使用 daily 结果推导 |
| `/api/alarms` | GET | admin 或 guest | 最近告警列表 |
| `/api/audit` | GET | admin 或 guest | 审计日志 |
| `/api/config/import` | POST | admin | 导入配置并热重载 |
| `/api/config/export` | GET | admin | 导出配置与规则（JSON） |
| `/api/backup/export` | 无直接 API | — | 提供命令行 `python server/backup.py export` |
| `/api/video/streams` | GET | admin 或 guest | 查询视频流元数据与可用性 |

注意：用户期望的 `/api/control`、`/api/reports/daily`、`/api/reports/summary`、`/api/backup/export` 在 FastAPI 路由中的精确映射如下：

- `/api/control` 不存在，控制命令接口是 `/api/cmd`。
- `/api/reports/daily` 不存在，报表接口是 `/api/report/daily`。
- `/api/reports/summary` 不存在，但 report service 每日汇总本身即最接近“摘要”。
- `/api/backup/export` 不存在，备份导出是命令行工具。

**分节来源**
- [app.py:372-L514](../../../../server/app.py#L372-L514)

### `/api/overview`
- 方法：`GET`
- 鉴权：需 admin 或 guest。
- 查询参数：无。
- 成功响应 JSON：
  - `env`：最新环境遥测对象，可能为 `null`。
  - `devices`：以设备名为键的设备状态对象。
  - `alarms`：最近最多 50 条告警。
  - `safeMode`：布尔，表示是否处于安全模式。
  - `stale`：过时点列表。
  - `envTs`：环境时间戳。
  - `mqtt`：`up` 或 `down`。
  - `edge.online`：边缘设备是否在线。
  - `edge.ageS`：心跳年龄秒。
  - `edge.heartbeat`：心跳对象。
- 错误：若鉴权失败返回 401 或 403。

**分节来源**
- [app.py:300-L340](../../../../server/app.py#L300-L340)

### `/api/cmd`（替代用户描述的 `/api/control`）
- 方法：`POST`
- 鉴权：需 admin。
- 请求体：
  | 字段 | 类型 | 必填 | 约束 |
  |---|---|---|---|
  | `device` | 字符串 | 是 | 长度 1..128，不允许包含 `/+#\x00` |
  | `action` | 字符串 | 是 | 仅允许 `on`、`off`、`toggle` |
- 成功响应：MQTT 命令回执对象，包含 ack 详情。
- 错误码：
  - `422`：请求体验证失败。
  - `503`：MQTT broker 不可用。
  - `504`：命令超时，没有收到回执。

```mermaid
sequenceDiagram
    participant Client as "调用方"
    participant API as "cmd 处理器"
    participant Ingest as "IngestService"
    participant MQTT as "MQTT Broker"

    Client->>API: POST /api/cmd {device, action}
    API->>API: 验证 device/action
    API->>Ingest: send_command(device, action, identity.who)
    Ingest->>MQTT: 发布命令
    MQTT-->>Ingest: 回执
    Ingest-->>API: ack 或 None
    alt 收到回执
        API-->>Client: ack 对象
    else 回执超时
        API-->>Client: 504 "command acknowledgement timeout"
    end
```

**图表来源**
- [app.py:348-L371](../../../../server/app.py#L348-L371)
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)

**分节来源**
- [app.py:342-L371](../../../../server/app.py#L342-L371)
- [app.py:190-L206](../../../../server/app.py#L190-L206)

### `/api/report/daily`（替代用户描述的 `/api/reports/daily`）
- 方法：`GET`
- 鉴权：admin 或 guest。
- 查询参数：
  | 字段 | 类型 | 默认值 | 约束 |
  |---|---|---|---|
  | `days` | 整数 | 7 | 1..31 |
- 成功响应：按日期从小到大排列的日聚合数组，每个元素包含 `date`、`tmax`、`tmin`、`humAvg`、`lightH`、`irrig`、`alarms`。
- 错误码：
  - `422`：`days` 非整数或在范围外。

报表内部还会把当天结果落库，因此即使服务重启也可获得历史零填充日期。

**分节来源**
- [app.py:372-L391](../../../../server/app.py#L372-L391)
- [reports.py:1-L139](../../../../server/reports.py#L1-L139)

### `/api/alarms`
- 方法：`GET`
- 鉴权：admin 或 guest。
- 查询参数：
  | 字段 | 类型 | 默认值 | 约束 |
  |---|---|---|---|
  | `limit` | 整数 | 50 | 1..500 |
- 成功响应：最近 `limit` 条告警数组，每条含 `ts`、`level`、`msg`。
- 其他：告警还可通过 `/api/alarms/unhandled` 查询未处理项。

**分节来源**
- [app.py:393-L401](../../../../server/app.py#L393-L401)

### `/api/audit`
- 方法：`GET`
- 鉴权：admin 或 guest。
- 查询参数：
  | 字段 | 类型 | 默认值 | 约束 |
  |---|---|---|---|
  | `limit` | 整数 | 50 | 1..500 |
  | `action` | 字符串 | 空 | 最大 128 字符，用于过滤操作类型 |
- 成功响应：审计记录数组。

**分节来源**
- [app.py:443-L447](../../../../server/app.py#L443-L447)

### `/api/config/export`
- 方法：`GET`
- 鉴权：admin。
- 返回：`application/json` 附件，文件名 `greenhouse-config.json`，包含 schemaVersion、site、broker（密码脱敏）、wecom_webhook、expected_devices、thresholds、timeout 配置与 rules。
- 副作用：记录审计 `config.export`。

**分节来源**
- [app.py:422-L436](../../../../server/app.py#L422-L436)

### `/api/config/import`
- 方法：`POST`
- 鉴权：admin。
- 请求体：兼容 ConfigStore 验证的结构体，支持 `schemaVersion`、`site`、`broker`、`wecom_webhook`、`expected_devices`、`thresholds`、`alarm_dedup_s`、`webhook_timeout_s`、`command_timeout_s`、`rules`。
- 成功响应：
  ```json
  {
    "ok": true,
    "reloaded": true,
    "site": "站点标识"
  }
  ```
- 行为：
  - 校验并原子写入 YAML。
  - 如果包含 `rules`，调用 `RulesStore.update`。
  - 合并到当前进程配置。
  - 调用 alarms 与 ingest 的 `reload_config`。
- 错误码：
  - `422`：配置格式或边界值非法。
  - `500`：导入过程发生未知异常。

**分节来源**
- [app.py:438-L441](../../../../server/app.py#L438-L441)

### `/api/video/streams`
- 方法：`GET`
- 鉴权：admin 或 guest。
- 成功响应：每个流对象包含：
  | 字段 | 类型 | 说明 |
  |---|---|---|
  | `id` | 字符串 | 配置中的流编号 |
  | `name` | 字符串 | 显示名称 |
  | `whep` | 字符串 | WHEP 播放地址 |
  | `hls` | 字符串 | HLS `.m3u8` 地址 |
  | `online` | 布尔 | 是否从 MediaMTX `/v3/paths/list` 检测到 ready |

健康探测调用 MediaMTX API URL 加 `/v3/paths/list`，超时受 `video.timeout_s` 控制。

**分节来源**
- [app.py:260-L328](../../../../server/app.py#L260-L328)

### 与用户描述不一致的路由说明
- 不存在 `/api/control`：使用 `/api/cmd` POST。
- 不存在 `/api/reports/daily`：使用 `/api/report/daily` GET。
- 不存在 `/api/reports/summary`：使用 `/api/report/daily`，它返回带每日总览的结果集合。
- 不存在 `/api/backup/export`：使用命令行 `python server/backup.py export --output 输出.zip --config ... --rules ... --db ...`。

**分节来源**
- [app.py:372-L447](../../../../server/app.py#L372-L447)
- [backup.py:1-L60](../../../../server/backup.py#L1-L60)

## WebSocket 协议

### 连接建立与鉴权
- URL：`/ws`
- 鉴权方式：
  1. 查询参数 `token`。
  2. 头部 `authorization`，去掉前缀 `Bearer ` 后作为 token。
- 如果启用了 auth 且身份为 anonymous，服务端关闭连接，码为 `1008`。

### 初始快照
连接成功后，服务端按顺序推送四类初始消息：
1. `type=telemetry`，`data` 为最新环境遥测。
2. 多个 `type=state`，`data.device` 为设备名，附带设备状态。
3. 多条 `type=alarm`，每条 `data` 为一条近期告警，最多 50 条。
4. `type=edge`，`data` 包含 `online`、`ageS`、`heartbeat`。

### 后续推送事件
| 事件类型 | 来源 | data 语义 |
|---|---|---|
| `telemetry` | IngestService 收到环境遥测 | 最新环境监测数据 |
| `state` | IngestService 收到设备状态 | 单台设备开关状态 |
| `alarm` | AlarmService | `ts`、`level`、`msg` |
| `edge` | AlarmService 离线监控 | `online`、`ageS`、`heartbeat` |

### 客户端消息
目前连接建立阶段只注册了发送任务与断开处理；代码未实现读取客户端消息的逻辑。因此当前协议的“客户端 control 消息”能力尚未由后端显式处理，实际控制命令应通过 REST `/api/cmd` 提交。

### ClientQueue 长度限制
`ClientQueue` 内部维护一个 `deque`，并使用两类计数器：
- `telemetry_count`：最新 telemetry 数量。
- `event_count`：非 telemetry 事件数量。

核心丢弃规则：
- 新 `telemetry` 到达时会删除队列中最早的 `telemetry`，保证最新遥测替换旧遥测。
- 非 telemetry 事件中，当 `event_count` 达到容量上限，会丢弃最早的非 telemetry、非 edge 事件；如果是 edge 类型则保留。
- 容量通过 `Hub.maxsize` 传入，默认 8。

### Hub.broadcast 机制
- `Hub` 持有 `client_queue -> event_loop` 映射。
- `broadcast` 会复制当前客户端列表。
- 对每个客户端使用 `loop.call_soon_threadsafe(queue.put, message)`，从而允许从非异步线程推送。
- 抛出 `RuntimeError` 时表示对应客户端已无效，会自动注销。

```mermaid
flowchart TD
    Start(["WebSocket 连接"]) --> Auth["检查 token<br/>anonymous?"]
    Auth -->|是| Close["关闭连接 1008"]
    Auth -->|否| Accept["接受连接"]
    Accept --> Register["Hub.register() 获取 ClientQueue"]
    Register --> Snapshot["推送 telemetry/state/alarm/edge 快照"]
    Snapshot --> Sender["创建后台发送任务 queue.get()"]
    Sender --> Wait["阻塞接收客户端消息"]
    Wait --> Disconnect{"断开?"}
    Disconnect -->|是| Cleanup["取消发送任务<br/>Hub.unregister()"]
    Disconnect -->|否| Wait
    Cleanup --> End(["结束"])
```

**图表来源**
- [app.py:448-L478](../../../../server/app.py#L448-L478)
- [ingest.py:1-L120](../../../../server/ingest.py#L1-L120)

**分节来源**
- [app.py:448-L478](../../../../server/app.py#L448-L478)
- [ingest.py:1-L140](../../../../server/ingest.py#L1-L140)

## 内部服务详解

### MQTT→WebSocket 桥接 IngestService
- 负责连接 MQTT Broker，订阅并缓存最近的环境数据与环境设备数据。
- 通过 `Hub.broadcast` 向所有 WebSocket 客户端推送环境、设备、心跳信息。
- 支持命令发送与命令回执通道。
- 支持配置重载：当 host、port、username、password、site、expected_devices 变化时重建连接并重启。
- 暴露属性如 `latest_env`、`latest_devices`、`env_seen`、`heartbeat_age_s`、`edge_online`、`heartbeat` 给上层服务和报告生成。

```mermaid
classDiagram
    class IngestService {
        +string site
        +tuple expected_devices
        +bool connected
        +object latest_env
        +object latest_devices
        +float command_timeout_s
        +start() void
        +stop() void
        +send_command(device, action, who) object
        +reload_config(config) void
    }
    class BrokerUnavailableError {
    }
    class Hub {
        +register() ClientQueue
        +unregister(queue) void
        +broadcast(message) void
        +client_count int
    }
    class ClientQueue {
        +int event_capacity
        +put(message) void
        +get() message
    }

    IngestService --> Hub : "广播遥测与状态"
    Hub --> ClientQueue : "每客户端队列"
```

**图表来源**
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)

**分节来源**
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)

### 超限/离线/恢复告警去重 AlarmService
AlarmService 的核心职责有三类：

1. **阈值告警**：根据 `temp_high`、`hum_high`、`co2_high` 判定环境超限，插入告警并广播。
2. **离线与恢复**：周期性监控 edge 心跳与环境遥测年龄，超过 `edge_timeout_s` 或 `env_timeout_s` 产生离线告警；恢复后生成 info 级别告警，并广播 `edge` 状态。
3. **外部通知**：
   - 调用 WeCom Webhook。
   - 可选调用 PushService。
   - 每次写入数据库后使用 `_scheduled` 集合进行 ID 级别去重，避免同一条告警重复发 webhook。
   - Webhook 单次失败重试一次；成功后再标记已投递，数据库写入失败不会回滚 HTTP 已成功的情况。

```mermaid
flowchart TD
    Input["收到遥测或心跳"] --> Evaluate["evaluate_env 与离线监控"]
    Evaluate --> Threshold{"是否超阈值?"}
    Threshold -->|是| Insert["insert_alarm(ts, level, msg)"]
    Evaluate --> Offline{"是否超过离线时间?"}
    Offline -->|是 and not already offline| InsertOff["插入离线告警"]
    Insert --> Broadcast["Hub.broadcast(type=alarm)"]
    Broadcast --> Webhook["notify_alarm(_executor)"]
    InsertOff --> Broadcast
    Webhook --> Success{"Webhook 成功?"}
    Success -->|是| MarkDelivered["mark_alarm_delivered"]
    Success -->|否| Retry["重试一次"]
```

**图表来源**
- [alarms.py:1-L200](../../../../server/alarms.py#L1-L200)

**分节来源**
- [alarms.py:1-L200](../../../../server/alarms.py#L1-L200)

### History 聚合与 Daily 审计报表 ReportService
`reports.daily(days)` 返回连续 `days` 天的数据，并对每日做如下聚合：
- `tmax`：当日最高温度。
- `tmin`：当日最低温度。
- `humAvg`：湿度平均值，四舍五入。
- `light_min`：开灯累计分钟。
- `lightH`：开灯累计小时。
- `irrig`：灌溉次数。
- `alarms`：当日报警总数。

算法重点：
- 使用十进制精度运算与 `ROUND_HALF_UP`。
- 遍历 `lights`、`fert` 的状态变更，计算光照区间并按自然日切分。
- 先于上次运行时的设备状态起点计算跨日段。
- 将最终结果通过 `upsert_daily` 持久化，保证重启后可用。

```mermaid
flowchart TD
    Params["输入 days=7..31"] --> DateRange["计算起始日到今日"]
    DateRange --> Telemetry["查询每日遥测聚合"]
    Telemetry --> DeviceState["查询 lights/fert 状态行"]
    DeviceState --> AlarmCount["查询每日报警数"]
    AlarmCount --> BuildMap["按日期构建聚合 Map"]
    BuildMap --> ProcessOnOff["处理 on/off 切换间隔"]
    ProcessOnOff --> DaySegments["按自然日拆分光长时间"]
    DaySegments --> Round["Decimal 四舍五入"]
    Round --> Upsert["upsert_daily"]
    Upsert --> Output["返回 daily 数组"]
```

**图表来源**
- [reports.py:1-L139](../../../../server/reports.py#L1-L139)

**分节来源**
- [reports.py:1-L139](../../../../server/reports.py#L1-L139)

### YAML 原子写 ConfigStore
`atomic_write` 实现：
1. 在配置文件的同一目录下创建临时文件。
2. 写入内容、flush、fsync。
3. 使用 `os.replace` 原子替换目标路径。
4. 任何异常都清理临时文件。

`validate_document` 校验：
- 根必须为对象。
- `schemaVersion` 当前只允许 1。
- 只允许已知字段，未知字段报错。
- `site` 最长 128，不包含非法 MQTT 字符。
- `broker.host` 非空且不超过 255，端口 1..65535。
- `wecom_webhook`、`expected_devices`、`thresholds`、各超时字段均有限制。
- 若包含 `rules`，复用 `RulesStore.validate`。

配置导出时，`broker.password` 和 `wecom_webhook` 被隐去为 `***`。

**分节来源**
- [config_store.py:1-L169](../../../../server/config_store.py#L1-L169)

### 规则热重载 RulesStore
- 首次启动若本地 `rules.json` 不存在，会从默认模板复制。
- `update(rules, who="web")` 会验证规则，写入临时 JSON，fsync 后 `os.replace` 替换。
- 随后异步调用注册的重载发布回调，通常让 IngestService 感知规则变化。
- 无论是否发布成功，都会写审计日志记录规则数量和 `reloadPublished`。

规则结构校验包括：
- 规则数组非空。
- 每条规则有非空字符串 `id`，不得重复。
- `when` 为条件数组。
- 条件必须有 `point`，以及至少 `onAbove` 或 `onBelow`。
- 动作必须针对合法设备，数值型字段限制严格。

**分节来源**
- [rules_store.py:1-L135](../../../../server/rules_store.py#L1-L135)

### Admin/Guest Token 鉴权 AuthService
- 支持配置 `auth.enabled` 与 `auth.tokens` 表。
- token → role 映射固定为 admin 或 guest。
- `identify(token)` 常量时间比较，避免 timing attack。
- `authorize(identity, method)` 允许 guest 仅 GET/HEAD/OPTIONS。

**分节来源**
- [auth.py:1-L45](../../../../server/auth.py#L1-L45)

### SQLite/YAML 打包备份恢复 backup.py
命令行接口：
- `export`：从 config、rules、database、可选 edge-config 生成 `greenhouse-p3-backup` v1 zip。
- `restore`：解压并恢复文件，支持数据库 WAL/SHM 侧文件处理、原文件备份、回滚失败文件。
- 归档校验：
  - manifest 不超过 1 MiB。
  - database 不超过 1 GiB，其余成员不超过 16 MiB。
  - sqlite integrity_check 必须 ok。
  - 数据库必须包含 `telemetry`、`device_state`、`alarms`、`daily`、`audit` 表。

**分节来源**
- [backup.py:1-L200](../../../../server/backup.py#L1-L200)

### Web Push 骨架 PushService
- `enabled` 控制功能。
- VAPID public/private key、subject、subscriptions_path、超时。
- `subscribe` 清洗并保存 Web Push 订阅对象，限制最近 50 个。
- `notify_alarm`：若启用 pywebpush，则提交到线程池异步发送 Web Push。
- `_deliver`：记录 404、410 的失效订阅端点并自动清理。
- `status` 可用于诊断 FCM 连通性、依赖与订阅数量。

由于当前平台缺少 `pywebpush` 或可达 FCM，该功能常表现为“骨架可用、实际推送被跳过”；在具备公网能力的机器上可按注释开启。

**分节来源**
- [push.py:1-L200](../../../../server/push.py#L1-L200)

## 部署与集成示例

### 环境变量说明
| 变量 | 作用 | 说明 |
|---|---|---|
| `P2_CONFIG` | 配置文件路径 | 相对路径会被视为相对于仓库根；默认为 `server/config.yaml` |
| `MQTT_HOST` | MQTT broker 主机 | 覆盖配置中 `broker.host` |
| `MQTT_PORT` | MQTT broker 端口 | 覆盖配置中 `broker.port` |
| `MQTT_USERNAME` | MQTT 用户名 | 覆盖配置中 `broker.username` |
| `MQTT_PASSWORD` | MQTT 密码 | 覆盖配置中 `broker.password` |
| `SITE` | 站点前缀 | 覆盖配置中 `site` |
| `P2_DB_PATH` | 数据库路径 | 覆盖配置中 `db_path` |
| `P2_RULES_PATH` | 规则文件路径 | 默认在数据库目录下的 `rules.json` |
| `WECOM_WEBHOOK` | 企业微信 Webhook | 覆盖配置中 `wecom_webhook` |
| `ADMIN_TOKEN` | 管理员令牌 | 设置后即启用 auth，并将 token 绑定 role=admin |
| `GUEST_TOKEN` | 访客令牌 | 设置后即启用 auth，并将 token 绑定 role=guest |
| `MTX_API_URL` | 视频代理 API | 覆盖 `video.api_url` |
| `MTX_PUBLIC_HOST` | 对外主机名 | 覆盖 `video.public_host` |
| `MTX_PUBLIC_SCHEME` | 对外 scheme | 覆盖 `video.scheme` |
| `MTX_WHEP_PORT` | WHEP 端口 | 覆盖 `video.whep_port` |
| `MTX_HLS_PORT` | HLS 端口 | 覆盖 `video.hls_port` |

Token 与站点前缀推荐组合示例：
- `TOKEN`：项目 README 或前端常见写法；后端实际支持 `ADMIN_TOKEN` 与 `GUEST_TOKEN`，两者共用同一个鉴权表。
- `SITE`：建议设为短标识，例如 `gh01`。

### 配置导入与规则重载
`/api/config/import` 会将配置合并到当前进程，重新设置 alarms 阈值、timeout 与 webhook，并重新设置 ingest 的连接参数与站点标识。如果同时传入 `rules`，RulesStore 会先更新规则文件，再通过 publish_reload 回调通知上游。

### Webhook 集成方式
AlarmService 的企业微信 webhook 使用 Markdown 消息，包含告警级别、内容与时间。失败会尝试最多两次，并在成功时将数据库中标记为已投递。若需要第三方告警系统，可在业务层监听 `/api/alarms`、WebSocket 的 `alarm` 事件，或使用报警 webhooks。

### curl 示例
- 查询健康状态：
  ```bash
  curl "http://localhost:8080/api/health"
  ```
- 查看概览：
  ```bash
  curl "http://localhost:8080/api/overview" \
      -H "Authorization: Bearer $TOKEN"
  ```
- 查询告警：
  ```bash
  curl "http://localhost:8080/api/alarms?limit=100" \
      -H "Authorization: Bearer $TOKEN"
  ```
- 查询日报：
  ```bash
  curl "http://localhost:8080/api/report/daily?days=14" \
      -H "Authorization: Bearer $TOKEN"
  ```
- 上报设备控制命令：
  ```bash
  curl -X POST "http://localhost:8080/api/cmd" \
      -H "Authorization: Bearer $ADMIN_TOKEN" \
      -H "Content-Type: application/json" \
      -d '{"device":"fans","action":"on"}'
  ```
- 导入配置：
  ```bash
  curl -X POST "http://localhost:8080/api/config/import" \
      -H "Authorization: Bearer $ADMIN_TOKEN" \
      -H "Content-Type: application/json" \
      -d "$(cat greenhouse-config.json)"
  ```
- 视频流枚举：
  ```bash
  curl "http://localhost:8080/api/video/streams" \
      -H "Authorization: Bearer $TOKEN"
  ```
- 命令行备份：
  ```bash
  python -m server.backup export \
      --output backups/gh01.zip \
      --config server/config.yaml \
      --rules server/data/rules.json \
      --db server/data/p2.db
  ```

### JavaScript fetch 示例
- WebSocket 连接并接收事件：
  ```javascript
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = `${protocol}//${location.host}/ws?token=${encodeURIComponent(TOKEN)}`;
  const ws = new WebSocket(url);
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    console.log('事件类型:', msg.type);
    console.log('事件数据:', msg.data);
  };
  ```
- GET 请求示例：
  ```javascript
  fetch('/api/overview', {
    headers: {
      Authorization: `Bearer ${TOKEN}`
    }
  })
    .then(res => res.json())
    .then(data => console.log('概览', data));
  ```
- POST 控制命令：
  ```javascript
  fetch('/api/cmd', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${ADMIN_TOKEN}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ device: 'vents', action: 'on' })
  })
    .then(res => res.json())
    .then(ack => console.log('命令回执', ack));
  ```

**分节来源**
- [app.py:211-L239](../../../../server/app.py#L211-L239)
- [app.py:260-L514](../../../../server/app.py#L260-L514)
- [config_store.py:1-L169](../../../../server/config_store.py#L1-L169)
- [backup.py:1-L60](../../../../server/backup.py#L1-L60)

## 依赖关系分析

```mermaid
graph LR
    A["app.py<br/>FastAPI 路由与中间件"] --> B["ingest.py<br/>MQTT 接入"]
    A --> C["alarms.py<br/>告警服务"]
    A --> D["reports.py<br/>日报聚合"]
    A --> E["config_store.py<br/>配置存储"]
    A --> F["rules_store.py<br/>规则存储"]
    A --> G["auth.py<br/>Token 鉴权"]
    A --> H["push.py<br/>Web Push"]
    C --> I["db.py<br/>告警写入与历史"]
    C --> H
    B --> J["paho-mqtt<br/>Broker 连接"]
    D --> I
    E --> F
```

**图表来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [ingest.py:1-L50](../../../../server/ingest.py#L1-L50)
- [alarms.py:1-L40](../../../../server/alarms.py#L1-L40)
- [config_store.py:1-L25](../../../../server/config_store.py#L1-L25)

### 耦合与内聚评价
- `app.py` 是高内聚入口，集中管理生命周期、鉴权中间件、静态资源与公开 API。
- `ingest.py` 与 `alarms.py` 双向引用：alarm 需要 ingest 心跳信息判断 edge 离线，ingest 需要 hub 广播实时数据。
- `config_store.py` 依赖 `rules_store.py`，实现配置与规则的联合校验。
- `alarms.py` 向外依赖 `urllib.request` 发送 webhook，依赖 `push.py` 做可选推送。
- WebSocket 通过 `Hub` 解耦生产者与消费端，使 HTTP 路由层无需关心 MQTT 客户端数量。

**分节来源**
- [app.py:1-L200](../../../../server/app.py#L1-L200)
- [ingest.py:1-L200](../../../../server/ingest.py#L1-L200)
- [alarms.py:1-L200](../../../../server/alarms.py#L1-L200)

## 性能特性与注意事项
- `Hub` 使用线程锁保护客户端列表，通过 `call_soon_threadsafe` 把消息转交异步循环，避免多线程直接 await。
- `ClientQueue` 使用双端队列，按事件类型控制最大计数，优先压缩遥测与重要 state/alarm/event，edge 心跳可绕过常规事件容量限制。
- AlarmService webhook 使用线程池提交，单个告警最多重试一次，避免同步阻塞主循环。
- PushService 也使用独立线程池异步发送 Web Push。
- 配置与规则写入使用临时文件与 `os.replace`，减少并发修改导致的不完整文件或裸文件。
- WebSocket 初始快照只取最多 50 条告警，避免大量历史一次性压到浏览器。
- 视频流枚举对 MediaMTX 做短暂超时控制，失败仅打日志不影响 `/api/video/streams` 正常返回配置流。

[本节提供通用指导，不直接分析特定代码片段]

## 故障排查指南

| 现象 | 可能原因 | 排查位置 |
|---|---|---|
| `/api/overview` 或 `/api/alarms` 返回 401 | 未携带有效 token，或 ADMIN_TOKEN/GUEST_TOKEN 未设置 | `app.py` HTTP 中间件、`auth.py` identify |
| 普通请求返回 403 | 使用了 guest token 发起 PUT/POST 等非读请求 | `auth.py` authorize |
| WebSocket 立即关闭 1008 | auth 启用但 token 为空或匿名 | `app.py` websocket_endpoint |
| `/api/cmd` 返回 503 | MQTT broker 不可连接 | `ingest.py` BrokerUnavailableError |
| `/api/cmd` 返回 504 | MQTT 命令未在超时内收到回执 | `app.py` command 超时分支 |
| 配置导入报 422 | site/broker/thresholds/rules 不符合校验规则 | `config_store.py validate_document` |
| 规则更新报 422 | id 重复、when/actions 结构不符 | `rules_store.py RuleValidationError` |
| 企业微信 webhook 未送达 | webhook 地址为空、网络失败或返回 errcode | `alarms.py _push_webhook` |
| Web Push 无手机通知 | 未安装 pywebpush、缺少 FCM 可达性或未配置 VAPID 密钥 | `push.py status/deliver` |
| 历史/报表不正确 | 设备状态边界处理或 timezone/local-date 解释差异 | `reports.py _add_light_interval` |

关键排查建议：
1. 先用 `/api/health` 确认 db 与 mqtt 状态。
2. 通过 `/api/audit` 查看 login、config.import、rules.update 的审计记录。
3. 对配置变更使用 `/api/config/export` 导出，对比 diff 检查敏感字段是否意外丢失。
4. 对数据一致性，优先运行命令行 `python server/backup.py restore` 前的归档校验逻辑。

**分节来源**
- [app.py:300-L514](../../../../server/app.py#L300-L514)
- [config_store.py:1-L169](../../../../server/config_store.py#L1-L169)
- [rules_store.py:1-L135](../../../../server/rules_store.py#L1-L135)
- [alarms.py:60-L160](../../../../server/alarms.py#L60-L160)
- [push.py:1-L200](../../../../server/push.py#L1-L200)
- [reports.py:1-L139](../../../../server/reports.py#L1-L139)

## 结论
FastAPI 后端以 `app.py` 为中心组织生命周期、中间件与路由，并通过 ingest、alarms、reports、config_store、rules_store、auth、backup、push 八个内部模块协作完成边缘接入、实时推送、离线告警、配置治理、规则管理与可选推送功能。API 层面建议调用方：
- 使用 `/api/cmd` 而不是 `/api/control`。
- 使用 `/api/report/daily` 而不是 `/api/reports/daily`。
- 使用 `/api/config/import` 进行热更新，使用命令行工具进行完整备份恢复。
- 在 WebSocket 客户端消费 `env/dev_state/alarm/edge` 四类事件，并以 REST 方式提交控制命令。
- 结合 `TOKEN/admin/guest`、`SITE` 与 MQTT/Video/Webhook 环境变量完成站点化部署与系统集成。