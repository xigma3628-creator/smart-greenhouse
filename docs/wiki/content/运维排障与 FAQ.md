# 运维排障与 FAQ

<cite>
**本文引用的文件**
- [server/app.py](../../../../server/app.py)
- [server/auth.py](../../../../server/auth.py)
- [server/ingest.py](../../../../server/ingest.py)
- [server/db.py](../../../../server/db.py)
- [server/alarms.py](../../../../server/alarms.py)
- [server/backup.py](../../../../server/backup.py)
- [src/video.js](../../../../src/video.js)
- [edge/agent.py](../../../../edge/agent.py)
- [deploy/nginx.conf](../../../../deploy/nginx.conf)
- [deploy/mosquitto/mosquitto.conf](../../../../deploy/mosquitto/mosquitto.conf)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件与数据流](#核心组件与数据流)
4. [按症状分组的常见问题](#按症状分组的常见问题)
5. [交叉定位方法](#交叉定位方法)
6. [依赖关系分析](#依赖关系分析)
7. [性能调优建议](#性能调优建议)
8. [快速排障清单](#快速排障清单)
9. [结语](#结语)

## 简介
本手册面向现场运维、二次开发和演示汇报用户，以“症状分组”的方式汇总本项目中常见的故障现象。每个问题均给出可能原因、应查看的日志位置、相关源码路径、快速诊断命令和修复步骤，并说明如何通过后端 API、边缘 Agent、Mosquitto Broker 日志以及浏览器视频组件进行交叉定位。文档末尾提供 WebSocket ClientQueue 背压、告警去重、SQLite WAL、策略规则执行等关键路径的性能与稳定性建议。

## 项目结构
本项目的后端为 FastAPI 应用，负责 HTTP/WebSocket、MQTT 订阅、报警判定、SQLite 持久化和审计；边缘 Edge Agent 通过 MQTT 上报遥测、设备状态和心跳；视频能力由 MediaMTX 通过 WHEP/HLS 提供；Nginx 作为反向代理同时转发 API、WebSocket 和静态资源；部署目录包含 Mosquitto 配置与 compose 编排。

```mermaid
graph TB
    Browser["浏览器<br/>HTTP / WS / 视频播放"] --> Nginx["Nginx 反向代理"]
    Nginx --> API["FastAPI 后端<br/>app.py"]
    API --> Ingest["MQTT 入站<br/>ingest.py"]
    Ingest --> DB["SQLite<br/>db.py"]
    API --> Alarms["报警服务<br/>alarms.py"]
    API --> Auth["鉴权<br/>auth.py"]
    API --> VideoAPI["视频流列表<br/>MediaMTX"]
    Browser --> VideoClient["video.js 视频墙"]
    EdgeAgent["Edge Agent<br/>agent.py"] --> Broker["Mosquitto<br/>mosquitto.conf"]
    Ingest --> Broker
    VideoClient --> VideoAPI
    Nginx -. 401 拦截 .-> Auth
```

图示来源
- [server/app.py:200-320](../../../../server/app.py#L200-L320)
- [server/ingest.py:80-150](../../../../server/ingest.py#L80-L150)
- [server/alarms.py:10-120](../../../../server/alarms.py#L10-L120)
- [deploy/nginx.conf:20-78](../../../../deploy/nginx.conf#L20-L78)
- [deploy/mosquitto/mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)

章节来源
- [server/app.py:20-220](../../../../server/app.py#L20-L220)
- [deploy/nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

## 核心组件与数据流
- FastAPI 在应用生命周期中初始化 Database、Hub、AlarmService、IngestService、RulesStore，并将它们挂载到 application state。
- MQTT broker 连接失败时，IngestService 暴露 `connected` 状态；`/api/health`、`/api/overview`、WS 握手后的首次快照都会读取该状态或最新内存数据。
- WebSocket `/ws` 先做 Token 鉴权，再注册一个带容量的 ClientQueue，并一次性推送当前环境遥测、设备状态、最近 50 条报警和 edge 在线信息。
- 报警服务根据遥测阈值、env 超时、edge 心跳和设备离线状态生成去重报警，并通过 Hub 广播至所有客户端及 Webhook。
- SQLite 写入走单写线程队列，读端启用独立 WAL 连接；备份工具使用 Python sqlite3 backup 后跑完整性检查。
- video.js 优先尝试 WHEP，失败后根据浏览器能力回退到 HLS；断流后触发 watchdog 并在约 3 秒内重连。

```mermaid
sequenceDiagram
    participant Client as "浏览器"
    participant WS as "/ws"
    participant Hub as "Hub + ClientQueue"
    participant Ingest as "IngestService"
    participant DB as "Database"
    participant Alarms as "AlarmService"

    Client->>WS: "携带 token 打开 WebSocket"
    WS-->>Client: "101 Switching Protocols"
    WS->>DB: "读取最近 50 条报警"
    WS->>Client: "发送环境、设备、报警、edge 状态"
    Ingest->>Hub: "broadcast(telemetry/state/alarm)"
    Hub->>Client: "推送新消息"
    Alarms->>DB: "insert_alarm + mark_delivered"
```

图示来源
- [server/app.py:460-545](../../../../server/app.py#L460-L545)
- [server/ingest.py:100-160](../../../../server/ingest.py#L100-L160)
- [server/db.py:30-120](../../../../server/db.py#L30-L120)
- [server/alarms.py:60-120](../../../../server/alarms.py#L60-L120)

章节来源
- [server/app.py:200-320](../../../../server/app.py#L200-L320)
- [server/ingest.py:80-160](../../../../server/ingest.py#L80-L160)
- [server/alarms.py:60-170](../../../../server/alarms.py#L60-L170)
- [server/db.py:1-120](../../../../server/db.py#L1-L120)

## 按症状分组的常见问题

### 一、无法连接 MQTT broker

| 检查项 | 说明 |
|---|---|
| 后端健康接口 | `/api/health` 返回 `mqtt` 为 `"down"` 时表示后端未建立有效连接。 |
| overview 接口 | `/api/overview` 会返回 `mqtt`、`edge.online`、`edge.ageS`、`heartbeat`，可判断是否完全无连接或心跳老化。 |
| reconnection delay | IngestService 设置 min_delay=1、max_delay=5；若长时间不可用，是 broker 拒绝或网络不通，而不是指数退避不足。 |
| Nginx | MQTT 不走 Nginx，因此无需检查 proxy_read_timeout。 |
| Mosquitto 配置 | Mosquitto 启用了 ACL 且不允许匿名；client_id 使用 UUID，不会与 Edge Agent 冲突。 |

可能原因
- broker host/port 错误，或未通过 `MQTT_HOST`/`MQTT_PORT` 环境变量覆盖。
- broker 要求认证但未设置用户名密码。
- Mosquitto 权限文件缺失或端口被阻断。
- server/data 数据库初始化失败导致整个 lifespan 启动异常。

需要查看的位置
- server/app.py 中的 load_config、lifespan、/api/health 和 /api/overview。
- ingest.py 中 `_create_client` 和 `reconnect_delay_set`。
- mosquitto.conf 中 listener、allow_anonymous、password_file、acl_file。

快速诊断
- 在浏览器访问：`http://<主机>:8080/api/health`，确认 `mqtt` 值。
- 访问：`http://<主机>:8080/api/overview`，检查 `mqtt`、`edge.online`、`edge.ageS`。
- 检查环境变量是否包含 `MQTT_HOST`、`MQTT_PORT`、`MQTT_USERNAME`、`MQTT_PASSWORD`。
- 进入容器或宿主机查看 Mosquitto 输出是否出现认证失败或连接拒绝。

修复步骤
1. 修正 broker host/port 或使用环境变量覆盖配置。
2. 在 Mosquitto 中添加对应 client 的用户名/密码与 ACL。
3. 重启 FastAPI 服务，确认 `/api/health.mqtt` 变为 `"up"`。
4. 如仍频繁断开，检查防火墙、Docker 网络和 broker 日志，而非调整 `reconnect_delay`，因为上限已设为 5 秒。

章节来源
- [server/app.py:40-190](../../../../server/app.py#L40-L190)
- [server/app.py:260-310](../../../../server/app.py#L260-L310)
- [server/ingest.py:120-160](../../../../server/ingest.py#L120-L160)
- [deploy/mosquitto/mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)

### 二、WS 401 未鉴权或 token 过期

可能原因
- 前端调用 `/ws` 时未传 token，或 token 字符串错误。
- `auth.enabled` 开启但令牌不存在于配置中。
- 前端把 token 放在请求体而不是 URL 查询参数或 Authorization header。
- 演示环境中 ADMIN_TOKEN/GUEST_TOKEN 未正确配置环境变量。

行为分析
- HTTP `/api/auth/login` 使用请求体中的 `token` 字段校验，成功返回角色。
- HTTP 其他 `/api/` 路由统一从 Authorization header、X-Auth-Token 或 query token 取 token。
- WebSocket `/ws` 使用 URL 查询参数 `token` 或 Authorization header 中的 Bearer token。
- 鉴权失败时，HTTP 返回 401，WebSocket 使用关闭码 1008。

需要查看的位置
- auth.py：身份识别和角色校验逻辑。
- app.py：request_token、auth_middleware、/api/auth/login、/ws。
- deploy/nginx.conf：确保 `/ws` 和 `/api/` 都转发到 FastAPI。

快速诊断
- 调用 `curl -X POST http://127.0.0.1:8080/api/auth/login -H 'Content-Type: application/json' -d '{"token":"ADMIN_TOKEN"}'`，观察返回角色。
- 检查浏览器开发者工具的 WebSocket 握手响应是否为 101，或直接查看 1008 close frame。
- 查看 `/api/audit?action=auth.login`，确认登录记录结果是 ok 还是 rejected。

修复步骤
1. 确保环境变量包含有效的 ADMIN_TOKEN 或 GUEST_TOKEN。
2. 前端使用正确的 token 来源：HTTP API 使用 Authorization、X-Auth-Token 或 query，WS 使用 `?token=` 或 `Authorization: Bearer xxx`。
3. 若仅需演示且不启用鉴权，可清除 TOKEN 环境变量，让 `auth.enabled` 关闭。

章节来源
- [server/auth.py:1-45](../../../../server/auth.py#L1-L45)
- [server/app.py:200-230](../../../../server/app.py#L200-L230)
- [server/app.py:490-545](../../../../server/app.py#L490-L545)

### 三、报警重复或遗漏

可能原因
- 同一硬件传感器持续超标时，服务端 AlarmService.alarm 会插入去重；但若上游 Edge Agent 也发布相同文本告警，则可能形成两条不同 message 内容。
- WeCom webhook 投递成功后标记 delivered，即使后续数据库操作失败也不会重新发通知；反之如果 delivery 失败但有重试机制，可能导致外部只收到一次。
- 离线报警基于 `env_timeout_s`、`edge_timeout_s`、`device_timeout_s`，阈值过大可能延迟产生，过小则容易抖动。
- edge agent 侧有 20 秒的同内容告警抑制，用于防止短时间内大量重复日志输出。

需要查看的位置
- alarms.py：alarm、notify_alarm、_push_webhook、_monitor/_check_offline。
- edge/agent.py：alarm_seen 抑制和 alarm 发布。
- db.py：alarms 表结构和 insert_alarm/mark_alarm_delivered。

快速诊断
- 使用 `GET /api/alarms?limit=500` 查看数据库中是否真的有多条报警。
- 使用 `GET /api/alarms/unhandled` 查看未投递成功的报警。
- 对比 Edge Agent 输出与 Broker 主题中的原始告警消息。

修复步骤
1. 如仅后端误判：降低 Env/device/edge 超时时间，避免长时间不更新才触发。
2. 如存在前端重复展示：确认前端是否重复绑定 WS 监听。
3. 如需减少告警数量：调整 thresholds，并在 Edge Agent 侧保持统一的告警 message，以便后端去重。
4. 如果 WeCom 重复，检查 webhook 返回值是否被判定为 2xx，避免第三方再次回调造成重复。

章节来源
- [server/alarms.py:60-170](../../../../server/alarms.py#L60-L170)
- [server/alarms.py:170-233](../../../../server/alarms.py#L170-L233)
- [edge/agent.py:160-210](../../../../edge/agent.py#L160-L210)

### 四、Edge 离线但后端仍显示在线

这通常不是“数据库缓存过期”，而是心跳状态未刷新。

可能原因
- Edge Agent 正常运行但没有能更新时间戳的心跳消息到达后端。
- site 配置不一致：Edge Agent 通过 `cfg.site` 或参数决定站点前缀，后端 IngestService 通过 `config.site` 决定期望设备与站点上下文。
- Edge 安全模式（safe_mode）或 interlock 拦截了指令回执，但不影响心跳上报；此时表现为遥测可用但控制不动。
- `/api/overview.edge.online` 来自 ingest.state，而 edge age 来自 `heartbeat_age_s`，需区分两个字段。

需要查看的位置
- ingest.py：heartbeat、heartbeat_age_s、env_age_s、edge_online。
- alarms.py：edge_timeout_s、edge offline 分支。
- edge/agent.py：on_connected、心跳上报循环。

快速诊断
- 访问 `/api/overview`，对比 `mqtt`、`edge.online`、`ageS`、`heartbeat`。
- 查看 broker 主题 `gh/<site>/...` 是否有边端心跳或 env/dev 消息。
- 在 Edge Agent 输出中寻找“MQTT 已连接”“心跳”“安全态”相关日志。

修复步骤
1. 确认 Edge Agent 配置中 `site` 与后端一致。
2. 确认 Mosquitto ACL 允许 Edge Agent 订阅/发布对应 topic。
3. 确认 backend 进程启动后 IngestService.start() 已完成。
4. 如果是安全模式导致的指令动作异常，检查 safe_state 和 interlocks。

章节来源
- [server/app.py:300-340](../../../../server/app.py#L300-L340)
- [server/ingest.py:140-200](../../../../server/ingest.py#L140-L200)
- [server/alarms.py:140-170](../../../../server/alarms.py#L140-L170)
- [edge/agent.py:120-180](../../../../edge/agent.py#L120-L180)

### 五、视频只白屏或回落到 HLS

可能原因
- MediaMTX 未在运行，或未暴露 WHEP/HLS 端口。
- public_host/scheme 配置错误，导致前端拿到相对或错误的 host。
- 浏览器不支持 WebRTC，或者浏览器禁止自动播放。
- WHEP 协商失败（SDP/ICE），video.js 主动切换到 HLS。
- 媒体源停止后，watchdog 检测到超过 2 秒无帧，触发重连；若仍无流，则状态变为 fallback 或 error。

需要查看的位置
- server/app.py：/api/video/streams，拼装 whep/hls/url。
- src/video.js：StreamPlayer.start、handleFailure、startHls、watchdog。
- nginx.conf：是否代理了视频服务端口；默认由后端直接 urllib 调用 media api_url。

快速诊断
- 调用 `/api/video/streams`，检查 stream 的 whep、hls、online 字段。
- 在浏览器控制台查看 video.js 的事件记录：WHEP 失败后是否打印 HLS 兜底。
- 直接访问 `<whep>` 和 `<hls>` URL，验证媒体服务可用性。

修复步骤
1. 配置 `video.api_url` 指向 MediaMTX。
2. 配置 `video.public_host`、`video.scheme`、`video.whep_port`、`video.hls_port`，确保浏览器能访问。
3. 确认 MediaMTX 正在推流并已创建对应 path。
4. 若只需演示，可通过模拟数据或 MediaMTX test source；若仅支持 HLS，则接受降级体验。

章节来源
- [server/app.py:310-345](../../../../server/app.py#L310-L345)
- [src/video.js:1-120](../../../../src/video.js#L1-L120)
- [src/video.js:120-200](../../../../src/video.js#L120-L200)
- [src/video.js:200-358](../../../../src/video.js#L200-L358)

### 六、PWA 不显示可安装徽标

本项目的 Service Worker 主要处理离线提示和应用更新，而不实现 PWA installable 元数据和图标。

可能原因
- index.html 缺少 `name`、`short_name`、`icons` 等可安装所需的 manifest 字段。
- 没有声明至少 512×512 的可投屏图标。
- Service Worker scope 限制在 `./`，不影响安装，但如果部署路径变化也可能影响 sw.js 发现。
- 部署服务器未对 `.well-known` 或 manifest.webmanifest 返回正确 MIME 类型。

需要查看的位置
- src/pwa.js：ServiceWorker 注册、updateViaCache、controllerchange。
- server/app.py：/manifest.webmanifest 和 /sw.js 的 static response。
- deploy/nginx.conf：静态资源代理行为。

快速诊断
- 在浏览器开发者工具的 Lighthouse 或 Application 面板检查 PWA 指标。
- 直接加载 `http(s)://host/manifest.webmanifest`，查看是否正确返回 JSON。
- 查看 Network 面板中 sw.js 是否成功 200。

修复步骤
1. 补充 webmanifest 的 name、short_name、icons。
2. 添加合适的启动 URL 和 display 模式。
3. 保证 https 或通过支持安装的调试入口访问。
4. 如果只需要缓存和更新提示，当前 pwa.js 已够用；若要“可安装”，需要补齐 PWA install 元数据。

章节来源
- [src/pwa.js:1-52](../../../../src/pwa.js#L1-L52)
- [server/app.py:530-567](../../../../server/app.py#L530-L567)

### 七、SQLite 备份 restore 失败

可能原因
- 压缩包缺少 manifest.json、config.yaml、rules.json 或 database.sqlite。
- database 成员过大超过 1GB，或配置文件超 16MB。
- 压缩包内数据库 integrity_check 失败。
- 缺少 telemetry、device_state、alarms、daily、audit 表。
- restore 目标 config、rules、database、edge-config 路径重复。
- 恢复过程中现有文件被占锁，或 WAL/shm sidecar 文件残留。
- 使用 `restore` 时未停止后端服务，或目标路径与临时目录冲突。

需要查看的位置
- server/backup.py：database_snapshot、validate_archive、restore、main。

快速诊断
- 在命令行执行导出：`python server/backup.py export --output backups/test.zip`。
- 执行恢复：`python server/backup.py restore test.zip --config server/config.yaml --rules server/data/rules.json --db server/data/p2.db`。
- 检查错误输出是否为 JSON，包含 `"ok": false` 和具体 error 字段。
- 确认目标目录下是否存在 `-wal`、`-shm` 文件干扰替换。

修复步骤
1. 停止后端服务后再执行完整 archive restore。
2. 清理旧的 WAL/shm sidecar 或移除旧数据库文件。
3. 检查 archive 是否由本工具生成，不要混用其他程序的 SQLite dump。
4. 分别指定 --config、--rules、--db，并确保三者不在同一绝对路径上。
5. 如果是 WAL 一致性失败，先用 `sqlite3 original.db "PRAGMA wal_checkpoint(RESTART);"` 后再用工具导出。

章节来源
- [server/backup.py:1-120](../../../../server/backup.py#L1-L120)
- [server/backup.py:120-233](../../../../server/backup.py#L120-L233)

### 八、Electron 启动黑屏或缺少 GLB

本仓库提供 desktop/main.cjs、pack 产物和 embed_glb.mjs/tools/embed 脚本，但实际 Electron 打包细节主要在构建产物中。

可能原因
- Electron 主进程渲染环境缺少 GPU/GL 支持，导致 WebGL/GLB 加载失败。
- 打包脚本未将 GLB 嵌入资源，或运行时找不到模型路径。
- Windows 上未安装对应的图形驱动或 SWIFTshader 组件。
- 桌面入口 main.cjs 加载的页面资源路径不正确。

需要查看的位置
- desktop/main.cjs：桌面主入口（当前仓库仅一个主文件）。
- tools/embed_glb.mjs、tools/export_glb.py：GLB 资源嵌入流程。
- dist2 或 pack 产物目录结构。

快速诊断
- 使用 Electron 开发模式启动，观察控制台是否报 GLTF/GLB 解析错误或 WebGL 初始化失败。
- 检查 pack 目录中 edge/rules 等内置资源是否存在。
- 在 Windows 环境确认 Vulkan/OpenGL/SWIFTshader 相关组件是否缺失。

修复步骤
1. 确认 embed_glb.mjs 已将所需 GLB 打入资源包。
2. 检查桌面入口加载的路径与打包目录一致。
3. 在无 GPU 环境使用离屏渲染或降级 UI；本仓库目前视频模块与 3D 场景各自维护状态，必要时禁用 3D 功能。
4. 若仅是测试，跳过 GLB 页面，直接验证 HTTP API 和 WebSocket。

章节来源
- [desktop/main.cjs](../../../../desktop/main.cjs)
- [tools/embed_glb.mjs](../../../../tools/embed_glb.mjs)
- [tools/export_glb.py](../../../../tools/export_glb.py)

### 九、策略在模拟模式正常，real 模式不动作

可能原因
- 后端接收到的遥测中 safeMode 为 true，或 Edge Agent 处于 restart_safe_until 保护期。
- Interlocks 阻止了目标 actuator 的状态变更。
- 指令下发后 Edge Agent 返回安全态拦截回执，但界面未正确反映 ack.error。
- RuleEngine 的 when/hysteresis 条件满足，但设备名称或优先级 order 与实际 driver 不一致。
- 模拟模式只改变 driver 数据，不经过真实 interlock 或安全态逻辑。

需要查看的位置
- edge/agent.py：apply_command、safety_active、safe_state、interlocks、manual_takeover_s。
- rules_engine.py 和 rules.json：条件、点映射、迟滞。
- server/app.py：/api/cmd，返回 ack。

快速诊断
- 调用 `/api/cmd` 观察返回的 ack 是否包含 ok=false 和安全态拦截错误。
- 查看 Edge Agent 输出中是否出现“指令被安全态拦截”。
- 检查 `/api/overview` 中 safeMode 和 stale 列表。
- 在 Edge Agent 中注入故障，确认 rule 触发后可观测。

修复步骤
1. 等待 restart_safe_hold_s 保护的初始阶段结束。
2. 修正 interlocks 依赖，确保 actuator_order 中允许的动作顺序合理。
3. 调整 safe_state，使重启后的默认状态符合业务预期。
4. 核对 rules.json 中的 point 与驱动传感器名称一致。

章节来源
- [edge/agent.py:130-200](../../../../edge/agent.py#L130-L200)
- [server/app.py:360-390](../../../../server/app.py#L360-L390)

## 交叉定位方法

### 1. 使用 /api/overview
- 用途：获取内存中最新的环境遥测、设备状态、最近报警、safeMode、stale、mqtt 状态和 edge 心跳。
- 优点：绕过 SQLite 查询，快速判断是后端是否收到数据，而不是数据库读不出。
- 注意：如果 ingest.latest_env 为空，则回退到 db.latest_telemetry。

章节来源
- [server/app.py:300-340](../../../../server/app.py#L300-L340)

### 2. 使用 /api/audit
- 用途：查看配置导入/导出、鉴权登录等操作审计。
- 典型 action：`config.import`、`config.export`、`auth.login`。
- 可配合 action 参数筛选，例如查看鉴权失败的具体结果。

章节来源
- [server/app.py:470-510](../../../../server/app.py#L470-L510)

### 3. 使用 /api/alarms 和 /api/alarms/unhandled
- 用途：查看历史报警和未投递成功的报警。
- 未投递报警常表示 WeCom webhook 或 deliver marking 失败。

章节来源
- [server/app.py:400-420](../../../../server/app.py#L400-L420)

### 4. 检查 broker 日志
- 用途：确认 Edge Agent、backend IngestService 是否完成 connect/subscribe。
- 重点观察：authentication failure、ACL denied、topic publish/subscribe。

章节来源
- [deploy/mosquitto/mosquitto.conf:8-17](../../../../deploy/mosquitto/mosquitto.conf#L8-L17)

### 5. 检查 edge agent 输出
- 用途：确认是否连接 broker、热加载规则、执行安全态拦截、发布 heartbeats。
- 重点关注：规则数量、fault injection、指令 ack、safety interlock。

章节来源
- [edge/agent.py:1-120](../../../../edge/agent.py#L1-L120)
- [edge/agent.py:120-200](../../../../edge/agent.py#L120-L200)

### 6. 检查 mosquitto 日志
- 用途：确认 anonymous 访问被拒绝、ACL、retain、message queue 溢出。
- 重点参数：max_queued_messages、max_inflight_messages、persistence。

章节来源
- [deploy/mosquitto/mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)

### 7. 使用 video.js 的断流占位信息
- video.js 的 placeholder 会根据状态更新文案：连接中、信号中断、HLS 兜底、播放失败。
- updateSummary 显示 `live/(total)` 路播放，便于演示时快速掌握通道情况。
- 状态变化会在控制台通过 log 积累最近 100 条事件，适合截图证据。

章节来源
- [src/video.js:10-30](../../../../src/video.js#L10-L30)
- [src/video.js:300-358](../../../../src/video.js#L300-L358)

## 依赖关系分析

```mermaid
classDiagram
    class FastAPI_app {
        +load_config()
        +lifespan()
        +overview()
        +websocket_endpoint()
        +video_streams()
    }
    class AuthService {
        +identify(token)
        +authorize(identity, method)
    }
    class IngestService {
        +connected
        +latest_env
        +latest_devices
        +broadcast()
    }
    class AlarmService {
        +evaluate_env()
        +alarm()
        +notify_alarm()
        +check_offline()
    }
    class Database {
        +insert_alarm()
        +mark_alarm_delivered()
        +history()
        +latest_alarms()
    }
    class AuthService
    FastAPI_app --> AuthService : "鉴权"
    FastAPI_app --> IngestService : "读取遥测/设备"
    FastAPI_app --> Database : "读写数据"
    IngestService --> Database : "入库"
    IngestService --> AlarmService : "触发边界监控"
    AlarmService --> Database : "持久化告警"
```

图示来源
- [server/app.py:20-220](../../../../server/app.py#L20-L220)
- [server/auth.py:1-45](../../../../server/auth.py#L1-L45)
- [server/ingest.py:1-160](../../../../server/ingest.py#L1-L160)
- [server/alarms.py:1-120](../../../../server/alarms.py#L1-L120)
- [server/db.py:100-200](../../../../server/db.py#L100-L200)

## 性能调优建议

### 降低 telemetry event size
- Server 端 `TELEMETRY_POINTS` 固定为 temp/hum/lux/co2/moist/solar/hour，不建议随意扩展单个事件；否则会增加 MQTT、WebSocket 传输、SQLite 行体积和 CPU 序列化开销。
- 对高频遥测，后端会合并同频道最新一条，避免队列堆积。

章节来源
- [server/db.py:15-30](../../../../server/db.py#L15-L30)
- [server/ingest.py:30-80](../../../../server/ingest.py#L30-L80)

### 减少规则数量和简化条件
- 过多规则会使 Edge Agent RulesEngine 每次 tick 的执行时间增长，可能放大 publish_interval_s 带来的延迟。
- hysteresis 必须与规则 when 的数量、point 严格对齐，否则会热加载失败。

章节来源
- [edge/agent.py:1-60](../../../../edge/agent.py#L1-L60)
- [edge/agent.py:120-170](../../../../edge/agent.py#L120-L170)

### 调整 reconnection delay
- IngestService 的 reconnect_delay 已经设置为最小 1 秒、最大 5 秒，适合大多数网络恢复场景。
- 不要在稳定局域网环境下人为增大 max_delay，这会延长故障恢复时间。
- 对于移动端弱网，应优先优化网络层；若仍需缓解，可在更上层增加断线 UI 提示，而非无限增大 delay。

章节来源
- [server/ingest.py:120-160](../../../../server/ingest.py#L120-L160)

### 合理划分 site
- site 决定 Edge Agent 与后端期望的主题命名空间和设备范围。
- 一个 site 中混合太多设备会导致 expected_devices 校验更复杂，且报警离线检测更容易受某个设备影响。
- 生产部署建议按大棚或车间划分 site，每个 site 使用独立的 config 和 broker ACL 子集。

章节来源
- [server/ingest.py:160-200](../../../../server/ingest.py#L160-L200)
- [edge/agent.py:120-150](../../../../edge/agent.py#L120-L150)

### 高并发 WebSocket 下的 ClientQueue 背压行为
- Hub.maxsize 默认 8，每个客户端 ClientQueue 都有 event_capacity=8。
- telemetry 类型消息会被“保留最新一条”：put 前删除队列中已有的最后一条 telemetry，避免实时曲线被旧数据冲刷。
- edge 类型消息不计入普通事件容量；当非 telemetry/non-edge 事件数达到 event_capacity，队列会丢弃一条最旧的非 telemetry/non-edge 消息。
- 这意味着在高并发下：
  - 遥测不会积压，但中间丢失；这是为了保最新实时的设计。
  - 控制事件、报警事件可能被丢弃，但重要报警会经 AlarmService 去重并持久化。
  - WebSocket 消费者任务 send_updates 被取消时不会阻塞广播。
  - 线程安全的 Hub.broadcast 使用 call_soon_threadsafe，异常时会卸载死连接。

建议
- 若演示场景中要求“每条遥测都可见”，应将前端改为采样聚合显示，而不是要求全量透传。
- 若报警遗漏严重，应降低 alarm_dedup_s 或检查上游是否产生大量不同 message 的重复报警。
- 不要盲目增大 Hub.maxsize；高吞吐场景应结合 Kafka/MQ 等异步队列重写 fan-out。

```mermaid
flowchart TD
    Start(["Broker 到达消息"]) --> Type{"消息类型"}
    Type -->|telemetry| Telemetry["删除队列中已有 telemetry 并追加"]
    Type -->|edge| Edge["edge 消息加入队列"]
    Type -->|alarm/state/other| Other{"event_count 是否已满"}
    Other -->|否| Append["追加非 telemetry 消息"]
    Other -->|是| Drop["丢弃一条最旧同类消息或不入队"]
    Telemetry --> Enqueue["enqueue"]
    Edge --> Enqueue
    Append --> Enqueue
    Enqueue --> Consumer["send_updates 取出并 push JSON"]
    Consumer --> WebSocket["WebSocket 客户端"]
```

图示来源
- [server/ingest.py:30-80](../../../../server/ingest.py#L30-L80)
- [server/ingest.py:80-120](../../../../server/ingest.py#L80-L120)
- [server/app.py:470-545](../../../../server/app.py#L470-L545)

章节来源
- [server/ingest.py:1-120](../../../../server/ingest.py#L1-L120)
- [server/app.py:470-545](../../../../server/app.py#L470-L545)

## 快速排障清单

| 症状 | 首先看 | 第二层验证 | 常见修复 |
|---|---|---|---|
| MQTT 连不上 | `/api/health.mqtt` | Mosquitto 日志、`MQTT_HOST/PORT` 环境变量 | 修正 host/port/ACL |
| WS 返回 401 | Authorization/header/token 传递方式 | `/api/audit?action=auth.login` | 配置 ADMIN_TOKEN/GUEST_TOKEN |
| 报警重复 | `/api/alarms` | Edge Agent 原始告警 | 统一 message、排查前端重复监听 |
| Edge 显示在线但控不动 | `/api/overview.safeMode/stale` | Edge Agent 日志中的 safety interlock | 修正 interlock/safe_state |
| 视频白屏或 HLS | `/api/video/streams` | 浏览器控制台 video.js 日志 | 配置 public_host/whep/hls |
| PWA 不可安装 | manifest.webmanifest、Lighthouse | serviceWorker 是否注册 | 补齐 PWA 可安装元数据 |
| SQLite restore 失败 | 命令行 restore stderr JSON | archive integrity_check、WAL 文件 | 停止服务、清理 sidecar |
| 规则模拟正常 real 不动 | Edge Agent 日志 + `/api/cmd` ack | rules.json 与 when/hysteresis | 修正 interlock、规则 |

## 结语
本系统的故障面主要分布在四条链路：MQTT broker 连通性、后端 Ingest/Audit/Alarm、Edge Agent 的规则与安全态、前端 WebSocket 和 video.js。排障时优先确定“后端是否收到数据”，再区分“数据处理”和“前端展示”环节。生产环境中应重视 SQLite WAL、报警去重、ClientQueue 背压和 Mosquitto ACL 的组合影响，避免因高并发丢包造成演示或现场不可用。