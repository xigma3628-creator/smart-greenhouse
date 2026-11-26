# Docker Compose 编排部署

<cite>
**本文引用的文件**   
- [docker-compose.yml](../../../../deploy/docker-compose.yml)
- [env.example](../../../../deploy/env.example)
- [mosquitto.conf](../../../../deploy/mosquitto/mosquitto.conf)
- [server.Dockerfile](../../../../deploy/server.Dockerfile)
- [mediamtx.yml](../../../../deploy/mediamtx.yml)
- [nginx.conf](../../../../deploy/nginx.conf)
- [config.yaml](../../../../server/config.yaml)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构与角色总览](#项目结构与角色总览)
3. [容器服务与依赖关系](#容器服务与依赖关系)
4. [网络拓扑与端口映射](#网络拓扑与端口映射)
5. [环境变量与默认配置覆盖](#环境变量与默认配置覆盖)
6. [Mosquitto 配置要点](#mosquitto-配置要点)
7. [视频服务 MediaMTX 集成](#视频服务-mediamtx-集成)
8. [从零开始：完整部署命令](#从零开始完整部署命令)
9. [数据持久化与重启行为](#数据持久化与重启行为)
10. [健康检查与启动流程](#健康检查与启动流程)
11. [常见故障排查](#常见故障排查)
12. [结论与最佳实践](#结论与最佳实践)

## 简介

本部署文档基于 `deploy/docker-compose.yml`，面向在单台机器或容器集群中快速拉起“温室监控与控制”系统的运维人员。该系统使用四个主要服务完成职责划分：

- **mosquitto**：MQTT 消息代理，负责设备与后端之间发布/订阅通信。
- **mqtt-init**：一次性初始化任务，生成 Mosquitto 的用户密码文件和访问控制列表。
- **server**：FastAPI 后端服务，暴露 `/api`、`/ws` 以及健康检查接口；通过 MQTT、数据库和 MediaMTX 管理业务。
- **web**：基于 Nginx 的静态 Web 前端，反向代理 API 和 WebSocket，并通过浏览器连接 MediaMTX 的视频流。

本文重点说明：

- 各服务的角色、依赖顺序、网络和端口。
- `.env` 中关键变量的含义及 Docker 环境下的覆盖机制。
- Mosquitto 的监听地址、匿名关闭、认证与权限设置。
- MediaMTX 测试源与真实相机接入方式。
- 完整的镜像构建、容器启动、日志查看和验证步骤。
- 持久卷位置、时区、权限问题和故障定位方法。

该项目是本地演示部署，因此默认不直接对外暴露 FastAPI 端口；对外入口由 `web` 容器的 8080 端口承载。

**章节来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)

## 项目结构与角色总览

从部署视角看，`deploy` 目录集中了所有运行所需配置，包括：

| 文件 / 目录 | 作用 |
|---|---|
| `docker-compose.yml` | 定义服务、依赖、环境变量、端口、持久卷和重启策略 |
| `env.example` | 环境变量示例；部署时复制为 `.env` 并填写敏感值 |
| `mosquitto/mosquitto.conf` | Mosquitto Broker 配置文件 |
| `mosquitto/acl` | ACL 模板目录（由 `mqtt-init` 处理） |
| `mediamtx.yml` | MediaMTX 视频通道与测试源配置 |
| `server.Dockerfile` | 构建后端 Python 服务和静态 Web 镜像 |
| `nginx.conf` | 前端 Nginx 反代规则 |
| `server/config.yaml` | FastAPI 后端默认配置文件，Docker 环境下通常被环境变量覆盖 |

```mermaid
graph TB
    Browser["用户浏览器"] --> Web["web 前端<br/>Nginx"]
    Web --> API["server 后端<br/>FastAPI 8080"]
    Web --> WS["WebSocket /ws<br/>转发到 server"]
    API --> MQTT["mosquitto MQTT 1883"]
    API --> Data["服务器持久卷<br/>/data、/config"]
    subgraph "视频层"
        MTX["MediaMTX"]
    end
```

**图表来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

**章节来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)
- [server.Dockerfile:1-65](../../../../deploy/server.Dockerfile#L1-L65)
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

## 容器服务与依赖关系

### mqtt-init：一次性初始化任务

`mqtt-init` 不是持续运行的服务，而是一个一次性任务：

- 使用后端镜像中的初始化脚本创建 `passwod` 和 `acl` 文件。
- 把环境变量中的用户名替换进 ACL 模板。
- 以 root 用户运行，确保能写入受保护的 `/mqtt-auth/passwd`。
- 通过健康检查判断初始化的密码文件是否已生成。
- `restart` 为 `no`，不会随容器重建自动重复执行。
- 将生成的认证数据挂载到命名卷 `mosquitto-auth`。

这个设计让 Mosquitto 的密码和权限与 `.env` 中的变量解耦：每次构建或重新初始化可以刷新凭证。

### mosquitto：MQTT Broker

- 镜像为固定版本，减少依赖变化。
- 依赖 `mqtt-init` 成功完成后再启动。
- 挂载 Mosquitto 配置、只读的认证卷和可变的数据卷。
- 监听 `0.0.0.0` 的 1883 端口，可被同 compose 网络中的服务访问。
- 健康检查会尝试向 broker 发送带认证的测试消息。

### server：FastAPI 后端

- 基于 Python 生产运行时启动 Uvicorn，监听 `0.0.0.0:8080`。
- 依赖 `mosquitto` 健康检查通过后才启动。
- 通过内部服务名 `mosquitto` 访问 MQTTO，不需要绑定宿主端口。
- 暴露内部端口 8080，但不直接映射到宿主机。
- 使用两个命名卷存放数据和配置。
- 健康检查会调用后端的 `/api/health`，并要求数据库中状态正常、MQTT 正常。

### web：前端与反向代理

- 使用独立的 `web` 目标构建静态站点。
- 将宿主机 `WEB_PORT` 映射到容器 80。
- 通过 Nginx 把 `/api/*` 和 `/ws` 转发给 `server` 容器。
- 健康检查访问 `/healthz`。

```mermaid
flowchart TD
    InitStart["启动 docker compose"] --> MqttInit["mqtt-init 初始化凭证"]
    MqttInit --> MosqCheck{"凭证文件存在？"}
    MosqCheck -->|否| Retry["重试健康检查直至成功"]
    MosqCheck -->|是| Mosquitto["启动 mosquitto"]
    Mosquitto --> Health["broker 健康检查"]
    Health --> ServerReady{"MQTT 可用？"}
    ServerReady -->|否| WaitServer["等待 broker 恢复"]
    ServerReady -->|是| ServerStart["启动 FastAPI server"]
    ServerStart --> ApiHealth{"/api/health OK？"}
    ApiHealth -->|否| WaitApi["等待后端初始化"]
    ApiHealth -->|是| WebStart["启动 web 前端"]
    WebStart --> Ready["外部可访问 WEB_PORT"]
```

**图表来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)
- [server.Dockerfile:1-65](../../../../deploy/server.Dockerfile#L1-L65)

**章节来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)

## 网络拓扑与端口映射

容器间网络由 Docker Compose 自动管理，无需手动创建网络。核心规则如下：

| 服务 | 对外端口 | 内部端口 | 用途 | 是否必须外网暴露 |
|---|---:|---:|---|---|
| `web` | `${WEB_PORT:-8080}` | 80 | Nginx 前端入口，提供页面、API 反代和 WebSocket 反代 | 通常需要 |
| `server` | 无 | 8080 | FastAPI 后端、HTTP API、WebSocket 原始端点 | 仅容器内访问 |
| `mosquitto` | `${MQTT_PORT:-1883}` | 1883 | MQTT Broker | 可选；Edge 设备和调试工具可能需要 |
| MediaMTX | 未显式挂载 | 8554、8888、8889 | RTSP/HLS/WebRTC | 视实际部署方式而定；默认部署未绑定宿主机端口 |

需要注意几点：

1. 如果宿主机已经占用 8080，需要通过 `WEB_PORT` 修改前端端口。
2. 如果宿主机已经占用 1883，需要通过 `MQTT_PORT` 修改 Broker 端口。
3. `server` 容器的 8080 没有映射到宿主机，只能通过 `web` 的反代访问，这是推荐的安全做法。
4. MediaMTX 在默认 compose 配置中没有作为独立容器参与编排；其默认配置仍在 `deploy/mediamtx.yml` 中，若要集成到容器中，需要额外添加 compose service 或挂载配置执行。

```mermaid
graph LR
    Host["宿主机"] -- ":8080" --> Web["web:80"]
    Web -- 反代 /api → :8080 --> Server["server:8080"]
    Web -- 反代 /ws → :8080 --> Server
    Server -- MQTT 1883 --> Mosq["mosquitto:1883"]
```

**图表来源**
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

**章节来源**
- [docker-compose.yml:27-71](../../../../deploy/docker-compose.yml#L27-L71)
- [nginx.conf:9-56](../../../../deploy/nginx.conf#L9-L56)
- [mediamtx.yml:1-69](../../../../deploy/mediamtx.yml#L1-L69)

## 环境变量与默认配置覆盖

### .env 必填项

建议先在 `deploy/.env` 中声明以下内容：

| 变量 | 必需性 | 默认值 | 作用 |
|---|---:|---|---|
| `SITE` | 可选 | `gh01` | 站点标识，用于 MQTT 主题区分不同站点 |
| `TZ` | 可选 | `Asia/Shanghai` | 容器时区 |
| `MQTT_USERNAME` | 必需 | 无 | MQTT 认证用户名，不能包含换行、空格、`+`、`#` |
| `MQTT_PASSWORD` | 必需 | 无 | MQTT 认证密码 |
| `ADMIN_TOKEN` | 必需 | 无 | 管理员令牌，用于访问管理接口 |
| `GUEST_TOKEN` | 可选 | 无 | 访客令牌，用于限制低权限访问 |
| `MQTT_HOST` | 可选 | `mosquitto` | 容器内的 MQTT 主机名 |
| `MQTT_PORT` | 可选 | `1883` | 容器内的 MQTT 端口 |
| `WEB_PORT` | 可选 | `8080` | 前端对外端口 |
| `WECOM_WEBHOOK` | 可选 | 空 | 企业微信推送地址 |
| `LOG_MAX_MB` | 示例中列出但未被 compose 直接使用 | 5 | 可作为本地脚本参数传入 |

`MQTT_HOST` 在容器环境中应始终指向 `mosquitto`，因为 Compose 会自动建立服务名到容器 IP 的 DNS 解析。宿主机上直接连接时应改为容器映射的实际 IP，例如 `http://宿主机IP:WEB_PORT/api/...`。

### 与 config.yaml 的关系

`server/config.yaml` 中包含一组默认值，例如：

- `site`
- `broker.host`
- `broker.port`
- `db_path`
- `webhook`
- `video.api_url`
- `video.public_host`
- `video.whep_port`
- `video.hls_port`

但在 `docker-compose.yml` 中，`server` 服务明确设置了以下环境变量，这些变量会从上层覆盖 `config.yaml` 的相关字段：

| 环境变量 | 对应作用 |
|---|---|
| `MQTT_HOST` | 覆盖 `broker.host` |
| `MQTT_PORT` | 覆盖 `broker.port` |
| `P2_CONFIG` | 指定运行时配置路径 |
| `P2_DB_PATH` | 覆盖数据库路径 |
| `P2_RULES_PATH` | 覆盖规则文件路径 |
| `ADMIN_TOKEN` | 覆盖鉴权中的管理员 token |
| `GUEST_TOKEN` | 覆盖鉴权中的访客 token |
| `WECOM_WEBHOOK` | 覆盖企业微信 webhook |
| `TZ` | 影响日志和时间输出 |

因此，在生产容器中不应依赖 `server/config.yaml` 中的硬编码值，而应在 `.env` 或 `docker-compose.yml` 的环境中配置。

**章节来源**
- [env.example:1-22](../../../../deploy/env.example#L1-L22)
- [docker-compose.yml:32-71](../../../../deploy/docker-compose.yml#L32-L71)
- [server.Dockerfile:46-65](../../../../deploy/server.Dockerfile#L46-L65)
- [config.yaml:1-41](../../../../server/config.yaml#L1-L41)

## Mosquitto 配置要点

### 监听地址与安全策略

`mosquitto.conf` 定义了：

- 监听地址为 `0.0.0.0`，表示接受来自所有网络接口的连接。
- 协议为 MQTT。
- 禁止匿名用户登录。
- 密码文件位于 `/mosquitto/auth/passwd`。
- ACL 文件位于 `/mosquitto/auth/acl`。
- 启用持久化。
- 持久化数据保存在 `/mosquitto/data/`。
- 日志输出到标准输出，类型包含全部日志级别。

这意味着：

1. Mosquitto 必须在 `mqtt-init` 完成后才能读取密码和 ACL。
2. 匿名连接会被拒绝。
3. 密码和 ACL 必须由 `mqtt-init` 创建，且权限必须满足 Mosquitto 内部用户的要求。
4. Broker 可通过同一 Docker Compose 网络直接连通，也可通过宿主机的 `MQTT_PORT` 从本机或其他设备访问。

### 认证与令牌访问

当前部署中，Broker 使用的是明文用户名和密码认证。若应用使用 token 访问 MQTT，需要在更高层的业务逻辑中把 token 映射到具体的 MQTT 用户名，或者扩展 ACL 允许 token 形式的访问。仅凭当前的 `mosquitto.conf`，无法直接把任意随机 token 作为 MQTT 账号；token 与 MQTT 的关系更多体现在后端 HTTP 认证和主题路由中。

此外，`mosquitto.conf` 中的 `allow_anonymous false` 是重要安全约束：所有 CONNECT 请求都必须携带有效的用户名和密码。

**章节来源**
- [mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)
- [docker-compose.yml:12-26](../../../../deploy/docker-compose.yml#L12-L26)
- [server.Dockerfile:27-45](../../../../deploy/server.Dockerfile#L27-L45)

## 视频服务 MediaMTX 集成

`deploy/mediamtx.yml` 是当前可用的 MediaMTX 配置原型。它启用了：

- API 于 `127.0.0.1:9997`。
- RTSP 于端口 `8554`。
- HLS 于端口 `8888`。
- WebRTC 于端口 `8889`。
- CORS 放宽来源。
- 多个测试摄像头通道 `cam1` 到 `cam4`，通过 FFmpeg 模拟实时测试视频。

在当前 compose 文件中，并没有单独的 `mediaserver` 容器。因此：

- 如果要沿用现有 compose，需要单独部署 MediaMTX，并把 `server` 和前端使用的媒体 URL 指给它。
- 如果希望 MediaMTX 跑在独立宿主机，应将 `P3` 后端中 Video 模块的 `api_url`、`public_host`、`whep_port` 和 `hls_port` 指向真实的 MediaMTX 地址。
- 注意浏览器 WHEP/WebRTC 通常需要把 `webrtcAdditionalHosts` 设置为局域网 IP，使客户端能找到 STUN/ICE 或外网可达地址。

```mermaid
flowchart TD
    Cam["虚拟或真实摄像头"] --> MTX["MediaMTX"]
    MTX --> RTSP["RTSP 8554"]
    MTX --> HLS["HLS 8888"]
    MTX --> WebRTC["WebRTC/WHEP 8889"]
    Server["FastAPI server"] --> MTX_API["MediaMTX API"]
    Client["浏览器或播放器"] --> Web["web 前端"]
    Web --> MTX_MEDIA["通过 /live?source=camX 获取视频流"]
```

**图表来源**
- [mediamtx.yml:1-69](../../../../deploy/mediamtx.yml#L1-L69)
- [config.yaml:28-41](../../../../server/config.yaml#L28-L41)

要切换到真实相机，需在 `mediamtx.yml` 中取消注释真实相机段，并按说明把每个相机的 RTSP 地址、用户名、密码填入。同时确认相机编码为 H.264，因为浏览器 WHEP 不原生支持 H.265。

**章节来源**
- [mediamtx.yml:1-69](../../../../deploy/mediamtx.yml#L1-L69)
- [config.yaml:28-41](../../../../server/config.yaml#L28-L41)

## 从零开始：完整部署命令

以下命令假设你在 `智能系统-演示/deploy` 目录操作，并且已经完成 `.env` 配置。

### 1. 准备 .env 文件

```bash
cd 智能系统-演示/deploy
cp env.example .env
```

然后编辑 `.env`，至少替换：

- `SITE=gh01`：站点标识。
- `MQTT_USERNAME=gh_app`：MQTT 用户名。
- `MQTT_PASSWORD=CHANGE_ME_mqtt_password`：更换为强密码。
- `ADMIN_TOKEN=CHANGE_ME_admin_token_at_least_32_chars`：长度至少 32 位的管理员令牌。
- `GUEST_TOKEN=CHANGE_ME_guest_token_at_least_32_chars`：长度至少 32 位的访客令牌。
- `WEB_PORT=8080`：如需与其他服务冲突则修改。
- `TZ=Asia/Shanghai`：保持与中国时区一致。
- 其他可选变量如 `WECOM_WEBHOOK`、`MQTT_HOST`、`MQTT_PORT`。

### 2. 构建镜像

```bash
docker compose build
```

这会根据 `server.Dockerfile` 分别构建：

- `greenhouse-server:local`：Python FastAPI 后端与开发辅助工具。
- `greenhouse-web:local`：基于 Nginx 的静态前端。

构建过程会安装 Python 依赖、Node 工具、MQTT 客户端工具，并准备 `/data`、`/config` 目录与运行用户。

### 3. 启动容器

```bash
docker compose up -d
```

Composed 启动顺序：

1. `mqtt-init` 生成 MQTT 凭证。
2. `mosquitto` 启动 Broker。
3. `server` 连接 Broker 并加载数据库与规则。
4. `web` 启动 Nginx 前端。

### 4. 查看日志

```bash
docker compose logs -f mqtt-init
docker compose logs -f mosquitto
docker compose logs -f server
docker compose logs -f web
```

如需查看特定时间点后的日志：

```bash
docker compose logs -f --since=5m
```

### 5. 检查后端健康

```bash
curl -i http://localhost:8080/api/health \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

返回中应该显示数据库状态正常，并且 MQTT 已连接。

### 6. 检查 Overview 页面

访问：

```
http://localhost:8080/api/overview
```

该接口可由前端调用或由命令行验证；若需认证，请带上合适的 bearer token。

### 7. 浏览器验证实时视频

打开：

```
http://localhost:8080/?source=live
```

如果使用了自定义端口：

```
http://host_ip:WEB_PORT/?source=live
```

页面会通过 WebSocket 向后端发起长连接，并从 MediaMTX 拉取视频。由于当前 compose 中未直接挂载 MediaMTX 端口到宿主机，需要确保：

- MediaMTX 已在同一机器的某个端口运行，或通过 `config.yaml` 的 video 相关字段指向正确的 API、公开 host 和端口。
- 浏览器可访问 MediaMTX 的 WHEP/WebRTC/HLS 地址。

**章节来源**
- [env.example:1-22](../../../../deploy/env.example#L1-L22)
- [docker-compose.yml:1-118](../../../../deploy/docker-compose.yml#L1-L118)
- [nginx.conf:40-78](../../../../deploy/nginx.conf#L40-L78)
- [server.Dockerfile:1-65](../../../../deploy/server.Dockerfile#L1-L65)

## 数据持久化与重启行为

### 持久卷

compose 定义了四个命名卷：

| 卷名 | 用途 | 关键位置 |
|---|---|---|
| `mosquitto-auth` | Mosquitto 密码和 ACL 文件 | `./mosquitto/acl` 挂载到容器中做模板；生成的 `passwd`、`acl` 存入卷 |
| `mosquitto-data` | Mosquitto 持久化数据 | `/mosquitto/data` |
| `server-data` | FastAPI 数据库和规则文件 | `/data/p3.db`、`/data/rules.json` |
| `server-config` | FastAPI 配置文件 | `/config/server.yaml` |

这意味着：

- 删除 `mosquitto-auth` 会重置 MQTT 用户名和 ACL。
- 删除 `mosquitto-data` 会清除 Mosquitto 的持久化消息和会话。
- 删除 `server-data` 会丢失数据库和规则。
- 删除 `server-config` 会使用 Dockerfile 中复制的默认配置文件。

如果想彻底重置并重新开始：

```bash
docker compose down
docker compose down -v
```

加 `-v` 才会删除命名卷。

### 日志

- Mosquitto、server、web 都使用 `json-file` 日志驱动，单文件最大 10MB，最多保留 3 个历史日志文件。
- MediaMTX 的 `mediamtx.yml` 中默认日志路径指向部署目录下的 `deploy/logs/mediamtx.log`。如果 MediaMTX 以容器方式运行，需要注意根目录映射是否符合实际期望。

### 重启策略

- `mqtt-init`：`restart=no`，一次成功后不再启动。
- `mosquitto`、`server`、`web`：`restart=unless-stopped`。
  - 容器崩溃会自动重启。
  - 手动停止后不会自动重启。
- 依赖条件使用 compose 的 `depends_on` 与 `condition` 控制：
  - `mosquitto` 等 `mqtt-init` 成功退出。
  - `server` 等 `mosquitto` 健康检查通过。
  - `web` 等 `server` 健康检查通过。

**章节来源**
- [docker-compose.yml:1-26](../../../../deploy/docker-compose.yml#L1-L26)
- [docker-compose.yml:28-48](../../../../deploy/docker-compose.yml#L28-L48)
- [docker-compose.yml:50-71](../../../../deploy/docker-compose.yml#L50-L71)
- [docker-compose.yml:73-118](../../../../deploy/docker-compose.yml#L73-L118)
- [mediamtx.yml:13-22](../../../../deploy/mediamtx.yml#L13-L22)

## 健康检查与启动流程

### healthcheck 概览

| 服务 | 健康检查逻辑 |
|---|---|
| `mqtt-init` | 检测 `/mqtt-auth/passwd` 和 `/mqtt-auth/acl` 是否存在且非空 |
| `mosquitto` | 使用内置 `mosquitto_pub` 向本地 1883 发送带认证的测试消息 |
| `server` | 用 `urllib` 访问 `/api/health`，要求返回 JSON 中 `ok=true`、`db='ok'`、`mqtt='up'` |
| `web` | 使用 `wget` 访问 `/healthz` |

```mermaid
stateDiagram-v2
    [*] --> Starting
    Starting --> Initializing : "mqtt-init 执行"
    Initializing --> RunningBroker : "凭证有效"
    RunningBroker --> WaitingServer : "等待 MQTT 健康检查"
    WaitingServer --> RunningApi : "MQTT 健康"
    RunningApi --> RunningFrontend : "后端健康"
    RunningFrontend --> Ready["可访问 WEB_PORT"]
    Ready --> Error["错误"]
    Error --> Recovering["重启或修复配置"]
    Recovering --> Initializing
```

**图表来源**
- [docker-compose.yml:12-24](../../../../deploy/docker-compose.yml#L12-L24)
- [docker-compose.yml:34-47](../../../../deploy/docker-compose.yml#L34-L47)
- [docker-compose.yml:60-69](../../../../deploy/docker-compose.yml#L60-L69)

### 为什么看不到端口

- 如果你只能访问 `http://localhost:8080/?source=live`，却连接不上 `1883`，是因为 `mosquitto` 的 1883 端口默认没有在 `ports` 中映射到宿主机，除非在 `.env` 里设置 `MQTT_PORT` 并在 compose 中生效。
- `server` 的 8080 也只在容器内部暴露，不被宿主直接绑定。

**章节来源**
- [docker-compose.yml:12-24](../../../../deploy/docker-compose.yml#L12-L24)
- [docker-compose.yml:28-48](../../../../deploy/docker-compose.yml#L28-L48)
- [docker-compose.yml:57-71](../../../../deploy/docker-compose.yml#L57-L71)
- [docker-compose.yml:73-86](../../../../deploy/docker-compose.yml#L73-L86)

## 常见故障排查

### 1. 容器互相不可达

**症状：**

- `server` 无法连接到 `mosquitto`。
- 日志中出现 MQTT 连接失败或服务名称解析失败。

**原因：**

- `MQTT_HOST` 不为 `mosquitto`，或 Mosquitto 尚未健康。
- Compose 网络不可用或防火墙阻止容器间通信。

**排查：**

```bash
docker compose logs -f server --tail=100
docker compose logs -f mosquitto --tail=100
```

检查 `MQTT_HOST` 是否为 `mosquitto`，并确保 `mosquitto` 先通过健康检查。

**章节来源**
- [docker-compose.yml:32-48](../../../../deploy/docker-compose.yml#L32-L48)

### 2. 端口冲突

**症状：**

- 启动时报端口已被占用。
- 浏览器或 MQTT 客户端连不到预期服务。

**原因：**

- 宿主机已有 Nginx、Apache、其他 Web 服务占用 `WEB_PORT`。
- 已有 Mosquitto、Home Assistant、OpenMQTT 等占用 `MQTT_PORT`。
- 其他容器占用了相同端口。

**处理：**

- 修改 `WEB_PORT`，例如改为 8081 或 8888。
- 修改 `MQTT_PORT`，例如改为 1884。
- 重新启动服务：

```bash
docker compose down
docker compose up -d
```

**章节来源**
- [env.example:19-22](../../../../deploy/env.example#L19-L22)
- [docker-compose.yml:31-33](../../../../deploy/docker-compose.yml#L31-L33)
- [docker-compose.yml:83-85](../../../../deploy/docker-compose.yml#L83-L85)

### 3. Token 401

**症状：**

- 访问 `/api/overview` 或其他管理接口返回 401。
- 浏览器能打开前端页面，但后端数据加载失败。

**原因：**

- 缺少或错误填写 `ADMIN_TOKEN`。
- 请求头未正确设置 `Authorization: Bearer <token>`。
- 前后端跨域或代理路径不正确。

**处理：**

- 确认 `.env` 中 `ADMIN_TOKEN` 至少 32 字符。
- 使用 curl 测试：

```bash
curl -i http://localhost:8080/api/health \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

- 如果是浏览器场景，确认已通过 `/api/` 前缀访问后端接口，而不是直接绕过 Nginx 访问 `server`。

**章节来源**
- [env.example:1-14](../../../../deploy/env.example#L1-L14)
- [docker-compose.yml:57-69](../../../../deploy/docker-compose.yml#L57-L69)
- [nginx.conf:40-56](../../../../deploy/nginx.conf#L40-L56)

### 4. MQTT CONNECT 被拒绝

**症状：**

- MQTT 客户端连接报错认证失败。
- Mosquitto 日志中出现 ACL 或密码拒绝。
- `mqtt-init` 后仍无法认证。

**可能原因：**

1. `MQTT_USERNAME` 或 `MQTT_PASSWORD` 为空或不符合校验规则。
2. `mosquitto.conf` 中不允许匿名登录。
3. ACL 模板中的用户名没有被正确注入。
4. 密码文件或 ACL 权限不属于 Mosquitto 内部用户。
5. 容器中的用户名与实际客户端连接用户名不一致。

**处理：**

1. 检查 `.env` 中是否设置了用户名和密码。
2. 重新初始化凭证：

```bash
docker compose restart mqtt-init
```

3. 进入 mosquitto 容器查看日志：

```bash
docker compose logs -f mosquitto
```

4. 如果需要重新生成凭证，可在删除对应的 `mosquitto-auth` 卷后重建。

**章节来源**
- [mosquitto.conf:1-17](../../../../deploy/mosquitto/mosquitto.conf#L1-L17)
- [server.Dockerfile:27-45](../../../../deploy/server.Dockerfile#L27-L45)
- [docker-compose.yml:12-47](../../../../deploy/docker-compose.yml#L12-L47)

### 5. MediaMTX 无信号

**症状：**

- 前端页面空白或无法播放视频。
- WebSocket 连接成功，但没有画面。
- 浏览器控制台出现视频解码失败或连接超时。

**可能原因：**

- 没有运行 MediaMTX。
- MediaMTX 的直播源为模拟测试源，未配置真实相机。
- WebRTC 的额外主机地址不是当前浏览器可达的局域网 IP。
- 相机使用 H.265，浏览器不支持。
- 防火墙阻止了 8554、8888、8889 或 API 9997。

**处理：**

1. 先使用浏览器访问：

```
http://localhost:8080/?source=live
```

2. 如果使用的是默认的虚拟摄像头通道，请确认 MediaMTX 正在运行并能访问对应端口。
3. 检查 `mediamtx.yml` 中的 `webrtcAdditionalHosts` 是否与当前主机局域网 IP 匹配。
4. 切换真实相机时，按配置文件注释说明替换 RTSP 地址。
5. 确认相机编码为 H.264。

**章节来源**
- [mediamtx.yml:1-69](../../../../deploy/mediamtx.yml#L1-L69)

### 6. 时区问题

**症状：**

- 日志时间戳与本地时间不符。
- 屏幕上的时间戳看起来偏移了一整天或八小时。

**处理：**

在 `.env` 或 docker-compose 环境中设置：

```
TZ=Asia/Shanghai
```

该变量会传递给 `server` 容器，从而统一日志和运行时时间。

**章节来源**
- [env.example:2-3](../../../../deploy/env.example#L2-L3)
- [env.example:21-22](../../../../deploy/env.example#L21-L22)
- [docker-compose.yml:57-65](../../../../deploy/docker-compose.yml#L57-L65)

### 7. 文件权限问题

**症状：**

- Mosquitto 无法读取 password 或 acl 文件。
- 初始化脚本报告无法写入文件。
- 后端无法读写 `/data` 或 `/config`。

**原因：**

- 宿主机目录未映射到容器卷，而使用了默认匿名卷。
- 手动创建的文件夹属主与容器内部用户不一致。
- `mosquitto.conf` 中要求密码文件权限严格控制。

**处理：**

- 优先使用 compose 管理的命名卷，不要自行把宿主机路径挂载到 `/mosquitto/auth`。
- 不要对 `mosquitto-auth`、`server-data`、`server-config` 随意 chmod。
- 若确实需要挂载宿主机路径，请以 root 身份或兼容 UID 创建目录，并保证应用内部可写。

**章节来源**
- [docker-compose.yml:93-118](../../../../deploy/docker-compose.yml#L93-L118)
- [server.Dockerfile:34-45](../../../../deploy/server.Dockerfile#L34-L45)

### 8. 如何定位具体容器日志

| 目标 | 命令 |
|---|---|
| 查看全部服务最新日志 | `docker compose logs -f` |
| 只看 MQTT 初始化阶段 | `docker compose logs -f mqtt-init` |
| 只看 Broker | `docker compose logs -f mosquitto` |
| 只看后端 | `docker compose logs -f server` |
| 只看前端 | `docker compose logs -f web` |
| 最近五分钟日志 | `docker compose logs -f --since=5m` |
| 查看某一服务容器 ID 和运行状态 | `docker compose ps` |

**章节来源**
- [docker-compose.yml:48-118](../../../../deploy/docker-compose.yml#L48-L118)

## 结论与最佳实践

这套编排适合快速验证和单机演示。它的优点在于：

- 依赖清晰：前端 → 后端 → Broker → 数据。
- 安全边界明确：Broker 拒绝匿名访问，后端要求 token。
- 配置分层合理：`.env` 覆盖敏感值，`config.yaml` 保留默认结构，`server.Dockerfile` 打包运行时代码。
- 健康检查和重启策略让系统具备一定自愈能力。

部署时的最佳实践是：

1. 永远不要在提交物中泄露 `.env`。
2. 始终使用长且唯一的 `ADMIN_TOKEN` 和 `GUEST_TOKEN`。
3. 使用 `MQTT_HOST=mosquitto`，避免把容器名绑死到宿主机 IP。
4. 不在宿主机直接绑定 server 的 8080 端口，而是通过 web 的反代访问。
5. MediaMTX 若不在同一个 compose 中，务必同步更新后端的 `video.api_url`、`public_host`、端口和 WebRTC 主机地址。
6. 变更 `MQTT_USERNAME`、`MQTT_PASSWORD` 后重新初始化凭证。
7. 清理问题时优先确认持久卷，再决定是否加 `-v` 删除卷。

通过以上步骤，你可以稳定地在本机或单节点环境中拉起完整温室监控系统，并逐步扩展到多设备、多站点和多摄像头的真实场景。