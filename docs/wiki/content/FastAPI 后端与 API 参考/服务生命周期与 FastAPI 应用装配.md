# 服务生命周期与 FastAPI 应用装配

<cite>
**本文引用的文件**   
- [app.py](../../../../server/app.py)
- [db.py](../../../../server/db.py)
- [ingest.py](../../../../server/ingest.py)
- [reports.py](../../../../server/reports.py)
- [rules_store.py](../../../../server/rules_store.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与并发特性](#性能与并发特性)
8. [故障排查指南](#故障排查指南)
9. [部署与进程退出行为](#部署与进程退出行为)
10. [结论](#结论)

## 简介
本文件面向 FastAPI 后端服务 `server/app.py`，系统化说明其在启动阶段如何构建数据库、MQTT 接入、规则存储、报告服务和 WebSocket 分发通道，以及关闭时如何释放资源。文档还明确 CORS、认证中间件、配置加载、REST 路由和 `/ws` 实时通道的装配位置，并给出在开发环境独立启动 uvicorn 的命令、常见启动失败原因及生产部署下的优雅停机建议。

## 项目结构
本仓库中与服务装配直接相关的关键代码位于 `智能系统-演示/server/`：

```mermaid
graph TB
    App["FastAPI 入口<br/>server/app.py"]
    DB["数据库封装<br/>server/db.py"]
    Ingest["MQTT 接入与广播中心<br/>server/ingest.py"]
    Report["日报聚合服务<br/>server/reports.py"]
    Rules["边缘规则持久化<br/>server/rules_store.py"]
    Alarms["告警处理流程<br/>server/app.py (AlarmService 引用)"]
    Auth["鉴权与审计<br/>server/app.py (AuthService/AuditService 引用)"]
    WS["WebSocket /ws 处理器<br/>server/app.py"]
    REST["REST 路由集合<br/>server/app.py"]
    
    App --> DB
    App --> Ingest
    App --> Report
    App --> Rules
    App --> Alarms
    App --> Auth
    WS --> Ingest
    REST --> App
```

图中 `AlarmService`、`AuthService`、`AuditService` 通过导入在 `app.py` 中使用；数据路径由 `db.py` 定义；`reports.py` 基于 `db.py` 的查询方法输出日维度指标；`rules_store.py` 负责规则文件的校验、原子写入及重入事件；`app.py` 同时承担 FastAPI 应用、生命周期、CORS、认证中间件、REST 路由和 WebSocket 注册等职责。

**章节来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [app.py:201-400](../../../../server/app.py#L201-L400)
- [app.py:401-567](../../../../server/app.py#L401-L567)
- [db.py:1-200](../../../../server/db.py#L1-L200)
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)
- [reports.py:1-139](../../../../server/reports.py#L1-L139)
- [rules_store.py:1-135](../../../../server/rules_store.py#L1-L135)

## 核心组件
| 组件 | 主要职责 | 创建位置 | 关键状态或接口 |
|---|---|---:|---|
| `Database` | SQLite 读写封装、单写者线程、WAL 只读连接、初始化建表 | lifespan 启动阶段 | `history()`、`daily_telemetry_aggregates()`、`latest_alarms()`、`close()` |
| `Hub` | 按客户端维护最新遥测与有界事件队列，提供线程安全广播 | lifespan 启动阶段 | `register()`、`unregister()`、`broadcast()` |
| `IngestService` | MQTT broker 连接、设备心跳与边端在线状态、命令发送 | lifespan 启动阶段调用 `start()` | `connected`、`latest_env`、`latest_devices`、`send_command()`、`stop()` |
| `ReportService` | 本地日期范围的温湿度、光照时长、灌溉次数、报警数聚合，并写入 `daily` 表 | lifespan 启动阶段 | `daily(days)` |
| `RulesStore` | 加载默认规则、校验并原子替换 `rules.json`，触发规则重载 | lifespan 启动阶段 | `list()`、`update(payload, who)` |
| `ConfigStore` | 配置文件导出与导入、与规则合并为边缘可执行配置 | lifespan 启动阶段 | `export_document()`、`import_document()` |
| `AlarmService` | 告警去重、启动后台任务、通知推送与规则重载 | lifespan 启动阶段调用 `start()` | `set_push()`、`set_ingest()`、`reload_config()`、`stop()` |
| `AuthService` / `AuditService` | 请求身份识别、访问控制、审计记录 | lifespan 挂载到 `application.state` | `identify()`、`authorize()`、`record()` |
| `PushService` | VAPID 订阅管理与推送开关逻辑 | lifespan 启动阶段 | `subscribe()` |
| WebSocket 端点 `/ws` | 鉴权后接收 Hub 消息流，并回传最新环境、设备状态、历史告警与边缘心跳快照 | `app.websocket("/ws")` | 无持久对象，依赖 `Hub.register()` 返回队列 |

**章节来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [app.py:201-400](../../../../server/app.py#L201-L400)
- [app.py:401-567](../../../../server/app.py#L401-L567)
- [db.py:1-200](../../../../server/db.py#L1-L200)
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)
- [reports.py:1-139](../../../../server/reports.py#L1-L139)
- [rules_store.py:1-135](../../../../server/rules_store.py#L1-L135)

## 架构总览
`lifespan` 生命周期是 FastAPI 应用中所有外部子系统初始化和清理的中心。其启动序列如下：

```mermaid
flowchart TD
    Start["FastAPI 开始启动<br/>lifespan(application)"] --> ResolvePaths["解析数据库路径、规则路径、配置路径"]
    ResolvePaths --> CreateDB["创建 Database(db_path, alarm_dedup_s)"]
    CreateDB --> CreateHub["创建 Hub(maxsize=8)"]
    CreateHub --> CreateAlarms["创建 AlarmService(CONFIG, database, hub)"]
    CreateAlarms --> CreatePush["创建 PushService(CONFIG, PROJECT_ROOT)"]
    CreatePush --> SetPush["AlarmService.set_push(push)"]
    SetPush --> CreateIngest["创建 IngestService(...)"]
    CreateIngest --> SetIngest["AlarmService.set_ingest(ingest)"]
    SetIngest --> CreateRules["创建 RulesStore(rules_path, default_rules.json, database, publish_reload)"]
    CreateRules --> StartIngest["IngestService.start() 建立 MQTT 连接"]
    StartIngest --> StartAlarms["AlarmService.start() 启动后台任务"]
    StartAlarms --> MountState["将 Config、Auth、Audit、Database、Hub、Alarms、Ingest、Rules、Reports、Push 挂到 application.state"]
    MountState --> Ready["yield → FastAPI 进入就绪状态"]
    Ready --> Shutdown{"收到关闭信号"}
    Shutdown --> StopIngest["ingest.stop()"]
    StopIngest --> StopAlarms["await alarms.stop()"]
    StopAlarms --> ClosePush["push.close()"]
    ClosePush --> CloseDB["database.close()"]
    CloseDB --> End["lifespan 结束"]
```

该图对应 `lifespan` 的 try 主体与 finally 块。需要注意，`Application.state.*` 中的对象并非固定类型属性，而是动态属性；它们不是 Python class 字段，因此不应将其描述为类定义上的成员方法或字段，而应视为容器运行时挂载的属性。

```mermaid
sequenceDiagram
    participant Uvicorn as "Uvicorn"
    participant ASGI as "FastAPI ASGI 层"
    participant Lifespan as "lifespan(application)"
    participant DB as "Database"
    participant Hub as "Hub"
    participant Alarms as "AlarmService"
    participant Ingest as "IngestService"
    participant Rule as "RulesStore"

    Uvicorn->>ASGI: 进程启动
    ASGI->>Lifespan: 调用 lifespan()
    Lifespan->>DB: __init__(路径, 去重间隔)
    Lifespan->>Hub: __init__(maxsize=8)
    Lifespan->>Alarms: __init__(config, db, hub)
    Lifespan->>Alarms: set_push(push)
    Lifespan->>Ingest: __init__(config, db, hub, alarms)
    Lifespan->>Rule: __init__(规则路径, 默认规则, db, publish_callback)
    Lifespan->>Alarms: start()
    Lifespan->>Ingest: start()
    Lifespan-->>ASGI: yield
    ASGI-->>Uvicorn: 应用就绪
    Uvicorn->>ASGI: 收到关闭信号
    ASGI->>Lifespan: finally 块
    Lifespan->>Ingest: stop()
    Lifespan->>Alarms: await stop()
    Lifespan->>PushService: close()
    Lifespan->>DB: close()
    Lifespan-->>ASGI: 关闭完成
```

**图表来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [app.py:201-230](../../../../server/app.py#L201-L230)
- [app.py:231-400](../../../../server/app.py#L231-L400)
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)
- [db.py:120-200](../../../../server/db.py#L120-L200)

**章节来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [app.py:201-260](../../../../server/app.py#L201-L260)

## 详细组件分析

### 配置加载与默认配置
配置系统在模块顶层调用 `load_config()`，并将结果保存在模块级 `CONFIG`。主要行为包括：
- 从环境变量 `P2_CONFIG` 读取配置文件路径，若为相对路径则相对于项目根目录拼接。
- 使用 PyYAML 安全加载并同内置默认配置深度合并。
- 支持环境变量覆盖部分键：`WECOM_WEBHOOK`、`MQTT_HOST`、`MQTT_PORT`、`MQTT_USERNAME`、`MQTT_PASSWORD`、`SITE`、`P2_DB_PATH`、`MTX_*`、`ADMIN_TOKEN`、`GUEST_TOKEN`。
- 强制转换 `broker.port` 为整数，并把 `site` 转为字符串。
- 存在一个模块级的 `_merge(defaults, values)` 递归合并函数，对无效配置结构抛出 `ValueError`。

配置加载失败（例如 YAML 无法解析）会在模块导入阶段抛出异常，从而阻止 FastAPI 应用启动。

**章节来源**
- [app.py:20-120](../../../../server/app.py#L20-L120)

### 生命周期启动顺序
`lifespan` 内部的严格顺序是：

1. 计算绝对路径：`db_path`、`rules_path`、`config_path`。
2. 创建 `Database`，内部会打开只读 WAL 连接并调度后台写线程进行建表初始化。
3. 创建 `Hub(maxsize=8)` 作为 WebSocket 广播中心。
4. 创建 `AlarmService`、`PushService`，并让告警服务持有推送能力。
5. 创建 `IngestService`，并将它注入告警服务。
6. 创建 `RulesStore`，其构造函数可能复制默认规则文件。
7. 调用 `IngestService.start()` 启动 MQTT 连接。
8. 调用 `AlarmService.start()` 启动告警后台任务。
9. 将所有核心对象挂载到 `application.state.*`。
10. 返回 `yield`，表示应用已完成启动。

需要注意：当前实现中，`alarm_dedup_s` 在启动时以默认值 `600` 传入 `Database`，而不是直接从 `CONFIG.get("alarm_dedup_s", 600)` 取值；这可能导致配置文件中的告警去重间隔没有生效。此点是值得关注的潜在缺陷。

**章节来源**
- [app.py:121-210](../../../../server/app.py#L121-L210)

### 关闭时的断开逻辑
关闭阶段的 finally 块按以下顺序执行：

1. 如果 `IngestService` 已创建，则调用 `ingest.stop()`。
2. `await alarms.stop()`，等待告警后台任务结束。
3. `push.close()` 关闭推送服务。
4. `database.close()` 停止数据库写线程并释放连接。

由于 finally 中的 `ingest.stop()` 是同步调用，而不是 `await`，它不会显式等待 MQTT 底层连接断开完成。对于长轮询或异步清理逻辑，应确保 `ingest.stop()` 本身是快速返回；否则它会阻塞后续关闭步骤。当前写法意味着 `alarms.stop()`、`push.close()` 和 `database.close()` 仅在 `ingest.stop()` 返回后才开始执行，而不是并行执行。

**章节来源**
- [app.py:201-210](../../../../server/app.py#L201-L210)

### CORS 与中间件
CORS 使用正则匹配允许的来源，仅允许 `localhost` 和 `127.0.0.1` 的 HTTP/HTTPS 请求，不允许携带凭证，允许 GET、POST、PUT 和 OPTIONS，请求头允许通配符。

认证中间件拦截所有以 `/api/` 开头的请求，但放行 `/api/auth/login`。它读取 Authorization、X-Auth-Token 或 query token，设置 `request.state.identity`，并对匿名或未授权请求返回 401 或 403。

这些中间件属于请求预处理层，发生在路由处理函数之前，但不影响静态文件和服务器的静态挂载。

**章节来源**
- [app.py:205-260](../../../../server/app.py#L205-L260)

### WebSocket 路由注入
`/ws` 通过 FastAPI 的 `@app.websocket("/ws")` 装饰器注册。其连接流程如下：

1. 读取查询参数 `token` 与 `authorization` 请求头。
2. 若开启鉴权且用户为匿名，则以 1008 码关闭连接。
3. 接受 WebSocket。
4. 从 `Hub.register()` 获取每客户端队列。
5. 发送最新环境、设备状态、最多 50 条历史告警和边缘节点心跳快照。
6. 启动 `send_updates()` 协程消费队列。
7. 在主循环中读取客户端消息，遇到断连时退出。
8. finally 中取消发送任务，并从 Hub 注销客户端。

```mermaid
sequenceDiagram
    participant Browser as "浏览器 WebSocket 客户端"
    participant App as "/ws 端点"
    participant Hub as "Hub"
    participant Ingest as "IngestService"
    participant DB as "Database"
    
    Browser->>App: 建立 WebSocket 连接
    App->>App: 解析 token 并鉴权
    App->>Hub: register()
    Hub-->>App: ClientQueue
    App->>Ingest: latest_env
    App->>Ingest: latest_devices
    App->>DB: latest_alarms(50)
    App->>App: 发送环境、设备、告警、edge 快照
    loop 接收事件
        Hub->>App: broadcast(message)
        App->>Browser: send_json(message)
    end
    Browser--x App: 断开连接
    App->>Hub: unregister(ClientQueue)
```

**图表来源**
- [app.py:425-520](../../../../server/app.py#L425-L520)
- [ingest.py:60-130](../../../../server/ingest.py#L60-L130)

**章节来源**
- [app.py:425-520](../../../../server/app.py#L425-L520)
- [ingest.py:60-130](../../../../server/ingest.py#L60-L130)

### REST 路由挂载
REST 路由全部在 `app.py` 中以 `@app.*` 装饰器方式挂载，不依赖额外 router 子模块。主要包括：

- 健康检查 `/api/health`
- 推送元信息 `/api/push/vapid`
- 推送订阅 `/api/push/subscribe`
- 视频流代理 `/api/video/streams`
- 全局概览 `/api/overview`
- 历史曲线 `/api/history`
- 设备控制 `/api/cmd`
- 日报 `/api/report/daily`
- 告警列表 `/api/alarms`
- 未处理告警 `/api/alarms/unhandled`
- 规则查询与更新 `/api/rules`
- 配置导出与导入 `/api/config/export`、`/api/config/import`
- 登录 `/api/auth/login`
- 审计日志 `/api/audit`

此外，应用还提供 `/`、`/index.html`、`/styles.css`、`/app.js`、`/manifest.webmanifest`、`/sw.js` 五个前端页面，并通过 `StaticFiles` 按需挂载 `/assets`。`server/data` 和 `edge` 不被暴露，这是有意为之的安全边界。

**章节来源**
- [app.py:230-400](../../../../server/app.py#L230-L400)
- [app.py:401-567](../../../../server/app.py#L401-L567)

### 数据库封装
`Database` 是同步 SQLite 抽象，使用单写线程模型：
- 初始化时创建只读 WAL 连接，用于 FastAPI 请求读取数据。
- 通过写线程队列执行所有变更，避免多线程竞争。
- 首次写入任务负责 `executescript(SCHEMA)`，自动创建遥测、设备状态、告警、日报与审计表。
- 构造阶段会自动创建数据库目录。
- `closed`、`close()` 等关闭方法由生命周期 finally 调用。

错误语义方面：
- 如果写线程无法建立连接，写入队列会把启动错误传播给等待的任务。
- 查询失败会通过 Future 抛出异常，最终由上层调用者捕获。
- 日期参数经过解析验证，非法格式会抛出 `ValueError`。
- 遥测 stale 字段在反序列化失败时回退为空数组。

**章节来源**
- [db.py:1-200](../../../../server/db.py#L1-L200)

### MQTT 接入与广播
`Hub` 和 `IngestService` 共同承担 MQTT 接入与 WebSocket 扇出：
- `Hub` 管理每个连接的 `ClientQueue`，保留最新遥测并按容量淘汰旧事件。
- `broadcast()` 使用 `call_soon_threadsafe` 向不同事件循环投递消息，并在目标事件循环不可用时移除客户端。
- `IngestService` 使用 paho-mqtt 创建客户端，设置连接、断连、消息回调、重试延时。
- 配置变更后支持 `reload_config()`，当 broker 地址、站点或凭据变化时会重建客户端并重连。
- `BrokerUnavailableError` 用于表达 MQTTB 不可用场景。

**章节来源**
- [ingest.py:1-200](../../../../server/ingest.py#L1-L200)

### 报表服务
`ReportService.daily(days)`：
- 限制 `days` 在 1 到 31 之间。
- 计算日期范围，查询遥测聚合、灯光与灌溉状态、告警计数。
- 根据设备状态转换次数累计光照时长和灌溉次数。
- 写入 `daily` 表，保证重启后报表数据持久化。
- 对数值使用 `Decimal` 四舍五入，空值回退为默认值。

若底层查询出错，异常会向上抛出，由 API 控制器转换为 HTTP 响应。

**章节来源**
- [reports.py:1-139](../../../../server/reports.py#L1-L139)

### 规则存储
`RulesStore`：
- 启动时如数据文件不存在，会复制到默认规则，若默认规则也不存在则抛错。
- 提供结构化校验：非空列表、唯一 id、条件对象、阈值数值、动作布尔值、可选优先级与启用标志。
- 更新时使用临时文件 + `os.replace` 原子替换，并显式 fsync。
- 规则保存成功后尝试调用 `publish_reload()`，即使 MQTT 不可用也不会回滚已保存的规则。
- 无论发布成功与否，都会写入审计记录。

**章节来源**
- [rules_store.py:1-135](../../../../server/rules_store.py#L1-L135)

## 依赖关系分析
```mermaid
graph LR
    A["app.py"] --> B["db.py::Database"]
    A --> C["ingest.py::Hub"]
    A --> D["ingest.py::IngestService"]
    A --> E["reports.py::ReportService"]
    A --> F["rules_store.py::RulesStore"]
    A --> G["AlarmService"]
    A --> H["AuthService"]
    A --> I["AuditService"]
    D --> C
    D --> B
    G --> B
    G --> C
    E --> B
    F --> B
```

耦合特点：
- `app.py` 高度聚合，既是 ASGI 入口又是资源装配中心，耦合度较高。
- `IngestService` 强依赖 `Hub` 和 `Database`，是桥接网络 I/O 与业务系统的核心。
- `AlarmService` 反向依赖 `IngestService` 以便监听边端事件或触发规则重载。
- `Reports`、`Rules` 仅依赖 `Database`，耦合较低。
- 外部依赖包括 PyYAML、paho-mqtt、SQLite、FastAPI 中间件和 Pydantic。

**图表来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [db.py:120-200](../../../../server/db.py#L120-L200)
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)
- [reports.py:1-139](../../../../server/reports.py#L1-L139)
- [rules_store.py:1-135](../../../../server/rules_store.py#L1-L135)

**章节来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [ingest.py:100-200](../../../../server/ingest.py#L100-L200)
- [db.py:120-200](../../../../server/db.py#L120-L200)

## 性能与并发特性
| 层次 | 行为 | 影响 |
|---|---|---|
| WebSocket 广播 | `Hub.broadcast()` 遍历客户端并以 `call_soon_threadsafe` 投递 | 高并发时可批量合并遥测，避免重复推送到同一客户端 |
| MQTT 消息 | 异步接收，但数据库操作走写线程队列 | 降低 WebSocket 线程与 SQLite 写锁竞争 |
| SQLite 读 | WAL 模式、只读连接、`busy_timeout` | 减少读取阻塞，提高 API 并发读取能力 |
| SQLite 写 | 单写者线程串行提交 | 写入吞吐受限于 SQLite 单写者，不适合极高频率写入 |
| 配置加载 | 模块导入时执行 | 启动前即可发现 YAML 解析错误 |
| 规则更新 | 原子文件替换 + fsync | 提升配置文件损坏恢复能力 |
| 离线降级 | `/api/overview` 从数据库回退到最后已知遥测和设备 | MQTT 断线期间基础查看仍可用 |

潜在优化方向：
- 将 `ingest.stop()`、`alarms.stop()`、`push.close()`、`database.close()` 改为并发关闭，减少关闭延迟。
- 在 finally 中增加各组件关闭耗时统计，便于 systemd watchdog 或 Docker health check 判断超时。
- 统一从 `CONFIG` 读取 `alarm_dedup_s`，避免生命周期硬编码默认值绕过配置。

[本节为通用性能讨论，不直接分析具体代码行]

## 故障排查指南

### 启动阶段常见问题

| 现象 | 可能原因 | 排查步骤 |
|---|---|---|
| 进程无法启动且报错集中在 YAML | `config.yaml` 缺失、路径错误或内容不是合法 YAML | 检查 `P2_CONFIG` 环境变量；确认 `SERVER_DIR/config.yaml`；验证 JSON/YAML 语法 |
| SQLite 写入失败 | 数据库目录不可写、磁盘配额不足、SELinux/AppArmor 限制 | 检查 `P2_DB_PATH` 指向的路径权限；确保父目录可创建；检查是否有只读文件系统 |
| MQTT 连接持续失败 | `broker.host/port`、用户名密码错误，或 MQTTB 未运行 | 查看 `CONFIG.broker`；使用 `MQTT_HOST`、`MQTT_PORT` 等环境变量检查；测试 broker 连通性 |
| 规则文件初始化失败 | `default_rules.json` 不存在 | 确认 `edge/rules/default_rules.json` 路径可被 `PROJECT_ROOT` 拼接找到 |
| WebSocket 立即断开 | 鉴权失败或前端未传正确 token | 检查 `/ws` URL 参数或请求头中的 token；确认是否启用了认证 |
| 命令请求返回 503 | MQTT broker 不可达 | `/api/cmd` 会将 `BrokerUnavailableError` 转为 503，先检查 health 中 MQTT 状态 |
| 命令返回 504 | MQTT 命令应答超时 | 边端设备未及时响应，检查边端 Agent 是否在线 |

### 建议诊断命令
- 单独启动 uVicorn：
  
  ```bash
  python -m uvicorn server.app:app --host 0.0.0.0 --port 8080
  ```

- 查看健康接口：

  ```bash
  curl http://127.0.0.1:8080/api/health
  ```

- 检查概述接口是否仍能读取数据库缓存：

  ```bash
  curl http://127.0.0.1:8080/api/overview
  ```

**章节来源**
- [app.py:1-25](../../../../server/app.py#L1-L25)
- [app.py:230-360](../../../../server/app.py#L230-L360)
- [ingest.py:1-60](../../../../server/ingest.py#L1-L60)

## 部署与进程退出行为

### 开发环境
建议在项目根目录运行：

```bash
python -m uvicorn server.app:app --host 0.0.0.0 --port 8080
```

或者显式指定配置文件：

```bash
P2_CONFIG=/path/to/custom-config.yaml python -m uvicorn server.app:app --host 0.0.0.0 --port 8080
```

也可通过环境变量覆盖 broker、数据库路径、站点标识和视频服务配置。

**章节来源**
- [app.py:1-25](../../../../server/app.py#L1-L25)
- [app.py:60-120](../../../../server/app.py#L60-L120)

### Docker 部署
Dockerfile 与 compose 相关文件位于 `deploy/`，但当前依赖的生命周期没有在 app 内显式暴露 readiness/liveness 钩子。建议补充：
- 健康接口已存在 `/api/health`，可作为 liveness 探针。
- readiness 应在 `Hub.client` 连接成功、`RulesStore` 初始化成功后再认为就绪；当前实现没有显式的“准备完成”标志，可通过扩展 `lifespan` 添加一个 `application.state.ready = True` 标志供编排层使用。
- 容器退出时，确保主进程等待 `alarms.stop()` 和 MQTT 连接关闭，避免 MQTT 客户端残留连接被操作系统强行回收。

**章节来源**
- [app.py:201-210](../../../../server/app.py#L201-L210)
- [app.py:230-250](../../../../server/app.py#L230-L250)

### systemd 部署
systemd unit 文件示例位于 `deploy/gh-edge.service`、`deploy/gh-mediamtx.service`。推荐实践：
- 使用 `ExecStart=python -m uvicorn ...` 或直接运行打包后的服务器二进制。
- 设置合理 `Restart=` 策略，避免 MQTT 短暂抖动造成频繁重启。
- 设置 `TimeoutStopSec` 足够大，确保 finally 能完成 `alarms.stop()`、推送服务关闭与数据库关闭。
- 如需更精细控制，可在 `lifespan` 里记录启动时间和关闭耗时，配合 systemd 日志监控。

注意：当前 `finally` 中的关闭顺序是串行的，`ingest.stop()` 若阻塞过久会推迟其余组件关闭。生产环境中若 MQTT 客户端实现延迟较长，应考虑将关闭逻辑拆分为 `asyncio.gather()`，或在 `ingest.stop()` 内部提供异步版本。

**章节来源**
- [app.py:201-210](../../../../server/app.py#L201-L210)

### 等待 WebSocket 与 MQTT 退出的生产建议
- WebSocket 客户端断开由 `hub.unregister()` 清理；但应用关闭时需要等待所有活跃连接空闲。现有 finally 未主动等待 WebSocket 连接归零。
- 建议在生产模式中：
  1. 停止接受新 MQTT 消息。
  2. 等待 `IngestService.connected` 变为 false。
  3. 等待活跃的 WebSocket 连接数归零或达到超时。
  4. 停止告警后台任务。
  5. 关闭推送服务。
  6. 关闭数据库写线程。
- 可将这些步骤封装为 `GracefulShutdown.wait()`，由 `lifespan.finally` 调用，并带上日志输出与超时中断。

[本节为部署建议，不包含可直接映射的具体代码行；涉及 `finally` 行为时引用了 app.py 关闭段]

## 结论
FastAPI 后端通过将 `Database`、`Hub`、`IngestService`、`AlarmService`、`ReportService`、`RulesStore`、`ConfigStore`、`AuthService`、`AuditService` 和 `PushService` 集中装配到 `application.state`，形成一条清晰的装配链。生命周期保证了启动顺序和关闭顺序的一致性，但在生产部署下仍有改进空间：包括并发关闭、显式就绪标志、统一的 `alarm_dedup_s` 配置源，以及更明确的 WebSocket 和 MQTT 退出等待逻辑。配合现有的健康接口、审计记录和原子规则文件写入，该系统可以在开发与轻量生产中稳定运行，并通过合理的超时与监控适配 Docker 与 systemd 部署。