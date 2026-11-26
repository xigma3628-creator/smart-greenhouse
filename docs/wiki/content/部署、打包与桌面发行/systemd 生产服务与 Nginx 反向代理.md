# systemd 生产服务与 Nginx 反向代理

<cite>
**本文引用的文件**   
- [gh-edge.service](../../../../deploy/gh-edge.service)
- [gh-mediamtx.service](../../../../deploy/gh-mediamtx.service)
- [nginx.conf](../../../../deploy/nginx.conf)
- [env.example](../../../../deploy/env.example)
- [config.yaml（Server）](../../../../server/config.yaml)
- [config.yaml（Edge）](../../../../edge/config.yaml)
- [app.py](../../../../server/app.py)
- [agent.py](../../../../edge/agent.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心服务组件](#核心服务组件)
4. [体系结构总览](#体系结构总览)
5. [systemd 单元详细分析](#systemd-单元详细分析)
6. [环境变量与配置文件关系](#环境变量与配置文件关系)
7. [Nginx 反向代理配置](#nginx-反向代理配置)
8. [从零部署的端到端流程](#从零部署的端到端流程)
9. [依赖关系分析](#依赖关系分析)
10. [性能与安全特性](#性能与安全特性)
11. [故障排查指南](#故障排查指南)
12. [结论](#结论)

## 引言

本指南面向 Linux 和 WSL 生产环境，说明如何使用 systemd 以独立进程管理以下三个关键服务：

- **边缘 Edge Agent**：负责传感器、执行器、MQTT 通信和本地规则。
- **FastAPI Server**：提供 REST API、WebSocket、告警、规则管理、推送等功能。
- **MediaMTX**：视频流服务器，输出 WHEP 和 HLS 供浏览器播放。
- **Nginx**：作为公网入口，将静态页面、WebSocket、REST API 和视频路径转发到内部服务。

文档重点解释 systemd service 文件的字段含义、`server/config.yaml` 与 `edge/config.yaml` 的配置边界，以及 Nginx 如何将外部域名请求正确转发到后端。

## 项目结构

仓库中与部署相关的代码集中在 `智能系统-演示` 下：

| 模块 | 职责 | 关键路径 |
|---|---|---|
| 边缘 Agent | 遥测采集、规则闭环、MQTT 控制 | `edge/agent.py`、`edge/config.yaml` |
| FastAPI Server | Web API、WebSocket、鉴权、视频 URL 生成 | `server/app.py`、`server/config.yaml` |
| 媒体服务器 | 处理摄像头 RTSP 等流，提供 WHEP/HLS | `deploy/gh-mediamtx.service` |
| 反向代理 | 对外暴露端口、TLS、路径转发 | `deploy/nginx.conf` |
| systemd 单元 | 以普通用户长期运行后台进程 | `deploy/gh-edge.service` |
| 环境变量示例 | Compose / 脚本使用的通用环境变量 | `deploy/env.example` |

```mermaid
graph TB
    Browser["浏览器"] --> Nginx["Nginx 反向代理"]
    Nginx -->|HTTP| FastAPI["FastAPI 服务"]
    Nginx -->|WS| FastAPI
    Nginx -->|WHEP/HLS| MediaMTX["MediaMTX 视频服务"]
    FastAPI -->|读取配置| ServerConfig["server/config.yaml"]
    FastAPI -->|通过环境变量| VideoEnv["MTX_API_URL<br/>MTX_PUBLIC_HOST<br/>MTX_WHEP_PORT"]
    EdgeAgent["边缘 Edge Agent"] -->|MQTT| Mosquitto["Mosquitto"]
    EdgeAgent -->|读取配置| EdgeConfig["edge/config.yaml"]
    FastAPI -->|发布/订阅| Mosquitto
```

本节为概念性概览；未直接分析具体源码行，因此不附“章节来源”。

## 核心服务组件

### 边缘 Edge Agent

Edge Agent 是项目的起点之一，负责：

- 读取设备驱动、阈值、联锁、安全状态和规则。
- 连接 MQTT Broker，订阅命令并回发设备状态。
- 执行规则引擎，对传感器数据做滞后比较，最终驱动模拟或真实设备。
- 支持远程规则重载和安全态保护。

其命令行入口是：

```text
python edge/agent.py --config edge/config.yaml
```

systemd 使用这个命令启动进程，并以独立 systemd service 管理生命周期。

**章节来源**
- [agent.py:1-20](../../../../edge/agent.py#L1-L20)
- [agent.py:25-40](../../../../edge/agent.py#L25-L40)
- [agent.py:55-120](../../../../edge/agent.py#L55-L120)

### FastAPI Server

FastAPI 服务入口在 `server/app.py`，默认通过 uvicorn 暴露 `/api` 和 `/ws` 接口。它：

- 加载 `server/config.yaml`。
- 根据环境变量覆盖 MQTT、数据库路径、站点名、权限 token、视频服务等配置。
- 初始化数据库、告警、规则存储、推送服务和消息通道。
- 把运行时对象挂到应用状态中。

**章节来源**
- [app.py:1-15](../../../../server/app.py#L1-L15)
- [app.py:42-110](../../../../server/app.py#L42-L110)
- [app.py:112-140](../../../../server/app.py#L112-L140)

### MediaMTX

MediaMTX 是独立的 C/C++ 程序，由 systemd 通过二进制路径直接启动。它负责：

- 接收摄像头的 RTSP 或其他输入源。
- 提供 WHEP 和 HLS 输出。
- 暴露内部 API，供 FastAPI Server 获取流信息。

systemd 单元中，它的可执行程序位于 `/opt/strawberry-greenhouse/tools/bin/mediamtx`，配置文件位于 `/etc/strawberry-greenhouse/mediamtx.yml`。

### Nginx

Nginx 承担三项主要职责：

1. 提供前端静态资源和 PWA 相关文件。
2. 将 WebSocket `/ws` 转发给 FastAPI。
3. 将 REST API `/api/*` 转发给 FastAPI。
4. 将 WHEP/HLS 视频路径代理给 MediaMTX 或其上游。

当前 `nginx.conf` 已包含 `/healthz`、`/ws`、`/api/`、`/sw.js`、`/manifest.webmanifest`、`/assets/` 和根路径转发的典型布局。

**章节来源**
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

## 体系结构总览

下面的架构图描述从浏览器到各后端服务的请求路径，以及与 systemd、systemd 文件和配置文件的关系。

```mermaid
sequenceDiagram
    participant Client as "浏览器"
    participant Proxy as "Nginx"
    participant Server as "FastAPI"
    participant Video as "MediaMTX"
    participant Edge as "Edge Agent"
    participant Systemd as "systemd"
    participant File as "服务单元文件"
    
    Client->>Proxy: "访问域名"
    Proxy->>Server: "转发 /api、/ws"
    Proxy->>Video: "转发 WHEP/HLS 路径"
    Edge-->>Systemd: "独立进程"
    Video-->>Systemd: "独立进程"
    Systemd->>File: "读取 WorkDirectory、ExecStart、Restart 等"
    File-->>Systemd: "gh-edge.service / gh-mediamtx.service"
    Systemd->>Edge: "启动 Edge Agent"
    Systemd->>Video: "启动 MediaMTX"
```

**图示来源**
- [gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)
- [gh-mediamtx.service:1-22](../../../../deploy/gh-mediamtx.service#L1-L22)
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

## systemd 单元详细分析

### Edge Agent 服务：`deploy/gh-edge.service`

该服务以独立 systemd unit 运行 Python Edge Agent。它不是通过 nginx 启动，也不是 shell 脚本守护，而是交给 systemd 负责崩溃重启、日志记录和权限控制。

#### 关键字段语义

| 字段 | 含义 | 影响 |
|---|---|---|
| `Description` | 服务描述，用于 `systemctl status` | 管理员快速识别服务 |
| `Wants=network-online.target mosquitto.service` | 建议依赖 | 在网络可用和 MQTT broker 存在后再尝试启动 |
| `After=...` | 启动顺序 | 保证在目标之后才启动本服务 |
| `StartLimitIntervalSec=60 StartLimitBurst=5` | 防抖限制 | 频繁崩溃时会触发 start-limit 阻止立即无限循环 |
| `Type=simple` | 进程模型 | `ExecStart` 指定的主进程即服务进程 |
| `User=gh Group=gh` | 运行身份 | 不以 root 运行，降低风险 |
| `WorkingDirectory=/opt/strawberry-greenhouse` | 工作目录 | 相对路径、Python 包、配置文件都基于此路径解析 |
| `EnvironmentFile=/etc/strawberry-greenhouse/edge.env` | 进程环境变量 | 可为 Edge Agent 注入密钥、MQTT 信息等 |
| `ExecStart=... python edge/agent.py --config edge/config.yaml` | 启动命令 | 使用虚拟环境的 Python 启动边缘代理 |
| `Restart=always` | 崩溃行为 | 退出后自动重启 |
| `RestartSec=3` | 重启间隔 | 避免连续崩溃导致资源耗尽 |
| `TimeoutStopSec=20` | 优雅停止超时 | 超过时间会被强制终止 |
| `UMask=0027` | 新建文件权限掩码 | 新建的文件通常所有者 rwx，组读，其它无 |
| `StateDirectory=strawberry-greenhouse` | 数据目录映射 | 写入位置映射到 `/var/lib/strawberry-greenhouse` |
| `ReadWritePaths=/var/lib/strawberry-greenhouse` | 白名单写路径 | 与严格保护一起允许必要的数据目录写入 |
| `StandardOutput=journal` / `StandardError=journal` | 日志去向 | 通过 `journalctl -u gh-edge` 查看 |
| `SyslogIdentifier=gh-edge` | 日志标识 | 便于区分多个服务的输出 |
| `NoNewPrivileges=true PrivateTmp=true ...` | 安全增强 | 限制提权和沙箱能力 |
| `ProtectSystem=strict ProtectHome=true` | 文件系统保护 | 禁止随意修改系统和用户家目录 |

#### 与其他组件的关系

- `ExecStart` 中的 `edge/agent.py` 依赖于 `WorkingDirectory=/opt/strawberry-greenhouse`，因此必须确保该目录下确实存在 `edge/agent.py` 和 `edge/config.yaml`。
- `EnvironmentFile` 指向 `/etc/strawberry-greenhouse/edge.env`；若该文件不存在，systemd 默认会拒绝启动服务。
- `gh-edge.service` 依赖 `mosquitto.service`，说明设计期望 Edge Agent 启动时 MQTT 可用；若部署中使用 Compose 的 Docker 容器名称 `mosquitto`，则需要注意 systemd 是否知道该 hostname。

**章节来源**
- [gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)
- [agent.py:25-120](../../../../edge/agent.py#L25-L120)
- [config.yaml（Edge）:1-41](../../../../edge/config.yaml#L1-L41)

### MediaMTX 服务：`deploy/gh-mediamtx.service`

MediaMTX 是原生二进制服务，不需要 Python 虚拟环境。它只需要：

- 正确的可执行程序路径：`/opt/strawberry-greenhouse/tools/bin/mediamtx`。
- 有效的配置文件：`/etc/strawberry-greenhouse/mediamtx.yml`。
- 可写入的数据目录：由 `ReadWritePaths=/var/lib/strawberry-greenhouse` 指定。

#### 关键字段语义

| 字段 | 含义 | 影响 |
|---|---|---|
| `User=gh Group=gh` | 非 root 运行 | 降低系统权限风险 |
| `WorkingDirectory=/opt/strawberry-greenhouse` | 服务基路径 | 相对路径引用从此处解析 |
| `ExecStart=... /etc/strawberry-greenhouse/mediamtx.yml` | 指定 MediaMTX 配置文件绝对路径 | 配置文件不在本仓库，需运维准备 |
| `Restart=always` | 崩溃自动恢复 | 保持视频服务可用性 |
| `RestartSec=3` | 重启延迟 | 防止频繁重启耗尽资源 |
| `ReadOnlyPaths` / `ProtectSystem=strict` | 只读保护 | 配合 `ReadWritePaths` 仅开放 `/var/lib/strawberry-greenhouse` |

注意：与 Edge Agent 不同，MediaMTX 单元中没有 `EnvironmentFile`。如果 MediaMTX 需要环境变量，应在单元文件中显式添加 `Environment=` 或通过系统级配置方式注入。

**章节来源**
- [gh-mediamtx.service:1-22](../../../../deploy/gh-mediamtx.service#L1-L22)

### systemd 常用命令

| 场景 | 命令 | 说明 |
|---|---|---|
| 重新加载单元定义 | `sudo systemctl daemon-reload` | 编辑 service 文件后必须执行 |
| 启用开机自启 | `sudo systemctl enable gh-edge.service` | 创建 symlink 使其随 multi-user.target 启动 |
| 启用 MediaMTX | `sudo systemctl enable gh-mediamtx.service` | 同上 |
| 启动服务 | `sudo systemctl start gh-edge.service` | 立即启动一次 |
| 查看服务状态 | `sudo systemctl status gh-edge.service` | 显示 PID、活跃状态、最近日志摘要 |
| 实时查看日志 | `sudo journalctl -u gh-edge.service -f` | 类似 tail，跟随新日志输出 |
| 按错误级别过滤 | `sudo journalctl -u gh-edge.service -p err -f` | 只显示 error 及以上级别 |
| 查看最近一段日志 | `sudo journalctl -u gh-edge.service --since="1 hour ago"` | 限定时间范围 |
| 停止服务 | `sudo systemctl stop gh-edge.service` | 停止进程 |
| 禁用开机自启 | `sudo systemctl disable gh-edge.service` | 删除启动链接 |

这些命令适用于所有 systemd-managed 服务，例如 `gh-edge.service`、`gh-mediamtx.service`、`nginx.service`。

[本节提供通用操作说明，无需特定源码引用]

## 环境变量与配置文件关系

### 三层配置来源

项目中实际运行配置可以来自三个层次：

1. **源码默认值**：定义在 `server/app.py` 的 `DEFAULT_CONFIG` 中。
2. **配置文件**：默认为 `server/config.yaml`，也可通过环境变量 `P2_CONFIG` 覆盖。
3. **环境变量**：优先覆盖 YAML 中对应字段。

#### Server 端重要覆盖关系

| 环境变量 | 覆盖的目标字段 | 用途 |
|---|---|---|
| `SITE` | `site` | 站点标识 |
| `MQTT_HOST` | `broker.host` | MQTT Broker 主机 |
| `MQTT_PORT` | `broker.port` | MQTT Broker 端口 |
| `MQTT_USERNAME` | `broker.username` | MQTT 用户名 |
| `MQTT_PASSWORD` | `broker.password` | MQTT 密码 |
| `P2_DB_PATH` | `db_path` | SQLite 数据库路径 |
| `P2_CONFIG` | 配置文件路径 | 指向自定义 server config |
| `P2_RULES_PATH` | rules.json 路径 | 自定义规则文件位置 |
| `WECOM_WEBHOOK` | `wecom_webhook` | 企业微信通知钩子 |
| `ADMIN_TOKEN` | `auth.tokens.admin` | 管理员令牌 |
| `GUEST_TOKEN` | `auth.tokens.guest` | 访客令牌 |
| `MTX_API_URL` | `video.api_url` | MediaMTX 内部 API 地址 |
| `MTX_PUBLIC_HOST` | `video.public_host` | 浏览器可访问的视频域名或 IP |
| `MTX_PUBLIC_SCHEME` | `video.scheme` | 视频协议 `http` 或 `https` |
| `MTX_WHEP_PORT` | `video.whep_port` | WHEP 公开端口 |
| `MTX_HLS_PORT` | `video.hls_port` | HLS 公开端口 |

#### 为什么需要设置 `MTX_PUBLIC_HOST` 等视频环境变量？

`server/config.yaml` 中默认的 `video.api_url` 是 `http://127.0.0.1:9997`，表示 FastAPI 调用 MediaMTX 时使用回环地址。而 `video.public_host` 为空，意味着如果没有用环境变量覆盖，视频播放 URL 可能不会带上浏览器能访问到的域名。

当部署完成后，浏览器通过域名访问网页，但视频真正从 `MTX_PUBLIC_HOST:whep_port` 或 `hls_port` 拉流。若此处配置不正确，API 可能返回正常，但视频无法播放。

#### Edge Agent 的环境变量

`gh-edge.service` 通过 `EnvironmentFile=/etc/strawberry-greenhouse/edge.env` 为 Edge Agent 注入环境。`env.example` 更适合 Compose 部署，但同样可作为 systemd 环境文件的参考模板。

**章节来源**
- [app.py:42-140](../../../../server/app.py#L42-L140)
- [config.yaml（Server）:1-41](../../../../server/config.yaml#L1-L41)
- [config.yaml（Edge）:1-41](../../../../edge/config.yaml#L1-L41)
- [env.example:1-22](../../../../deploy/env.example#L1-L22)

## Nginx 反向代理配置

### 总体转发规则

`nginx.conf` 定义了单个 `server` 块，监听 `80`，并通过 `server_name _` 接受任意域名。实际生产应替换为真实域名并使用 HTTPS 证书。

| URL 模式 | 行为 | 目标 |
|---|---|---|
| `/healthz` | 直接返回 200 文本 | 健康检查或负载均衡探活 |
| `/ws` | WebSocket 代理 | FastAPI 的 WebSocket 接口 |
| `/api/` | HTTP 反向代理 | FastAPI 的 REST 路由 |
| `/sw.js` | 本地 PWA 文件 | 前端 Service Worker |
| `/manifest.webmanifest` | 本地 manifest | PWA 清单 |
| `/assets/` | 静态资源缓存 1 小时 | 前端构建产物 |
| `/` | SPA fallback | 回退到 `index.html` |
| `/.` 隐藏路径 | 拒绝访问 | 安全加固 |

### WebSocket 段

`/ws` 路径使用了升级协商头：

- `proxy_http_version 1.1`：WebSocket 需要 HTTP/1.1。
- `Upgrade` 和 `Connection`：根据 `$http_upgrade` 决定是否建立长连接。
- `Host`、`X-Real-IP`、`X-Forwarded-For`、`X-Forwarded-Proto`：保留客户端真实来源信息。
- `proxy_read_timeout 3600s` 与 `proxy_send_timeout 3600s`：长时间保持连接不超时。
- `proxy_buffering off`：减少缓冲延迟，适合实时数据。

### API 段

`/api/` 保留相同的 Header 传递策略，并将连接超时设为 5 秒，读写超时设为 30 秒。这比 WebSocket 短很多，因为普通 REST 请求通常在数毫秒内完成。

### 视频路径的处理

当前 `nginx.conf` 中并没有看到固定的 WHEP 或 HLS 路径段。对于生产，应根据 MediaMTX 的实际 URL 规则追加如下类型的 location：

- WHEP：例如 `/whep/xxx` 转发到 `http://127.0.0.1:9997` 或 MediaMTX 的内部地址。
- HLS：例如 `/hls/xxx` 转发到 MediaMTX 的 HLS 端口（如 8888）。
- 如果 Nginx 同时担任 TLS 终止层，那么浏览器侧视频 URL 通常是 `https://域名/whep/...` 或 `/hls/...`，由 FastAPI 返回。

如果 `MTX_PUBLIC_HOST` 设置为空或者与域名不一致，浏览器虽然能打开网页，但视频播放器拿到的地址不可达，出现 404 或连接被拒。

**章节来源**
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)
- [config.yaml（Server）:28-41](../../../../server/config.yaml#L28-L41)
- [app.py:112-140](../../../../server/app.py#L112-L140)

## 从零部署的端到端流程

### 第一步：准备系统与用户

1. 确认系统是 Ubuntu、Debian、CentOS/RHEL 系列或 WSL 中的 Linux 发行版。
2. 安装 Nginx 和 systemd（Linux 上一般自带）。
3. 创建专用用户 `gh`：

```bash
sudo useradd -r -m -s /usr/sbin/nologin gh
```

这里 `-r` 表示系统用户，`-m` 创建家目录，`-s /usr/sbin/nologin` 禁止该用户登录 shell，从而提升安全性。

### 第二步：准备 Python 环境与项目

1. 在项目根目录 `/opt/strawberry-greenhouse` 下部署完整代码树。
2. 创建 Python 虚拟环境：

```bash
cd /opt/strawberry-greenhouse
python3 -m venv venv
source venv/bin/activate
pip install -r server/requirements.txt
```

3. 确保以下路径存在：

| 路径 | 说明 |
|---|---|
| `/opt/strawberry-greenhouse/edge/agent.py` | Edge Agent 入口 |
| `/opt/strawberry-greenhouse/edge/config.yaml` | Edge 配置 |
| `/opt/strawberry-greenhouse/server/app.py` | FastAPI 入口 |
| `/opt/strawberry-greenhouse/server/config.yaml` | Server 配置 |

### 第三步：准备 MediaMTX 二进制

MediaMTX 单元期望：

```text
/opt/strawberry-greenhouse/tools/bin/mediamtx
```

请从 MediaMTX 官方发布页下载对应 Linux 架构的二进制文件，并赋予执行权限：

```bash
chmod +x /opt/strawberry-greenhouse/tools/bin/mediamtx
```

### 第四步：创建服务目录和数据目录

```bash
sudo mkdir -p /etc/strawberry-greenhouse
sudo mkdir -p /var/lib/strawberry-greenhouse
sudo chown gh:gh /var/lib/strawberry-greenhouse
```

### 第五步：复制 systemd 单元文件

```bash
sudo cp 智能系统-演示/deploy/gh-edge.service /etc/systemd/system/
sudo cp 智能系统-演示/deploy/gh-mediamtx.service /etc/systemd/system/
```

### 第六步：准备环境变量

Edge Agent 的环境文件：

```text
/etc/strawberry-greenhouse/edge.env
```

内容至少包括 Edge Agent 所需的 MQTT、站点等信息。可以基于 `deploy/env.example` 改写，但要明确：`env.example` 更偏向 Compose 环境变量，systemd 的 `EnvironmentFile` 应按 systemd 的键值格式书写。

Server 端的配置通常通过 `P2_CONFIG`、`MQTT_*`、`ADMIN_TOKEN`、`MTX_*` 等环境变量注入；如果使用 systemd 管理 FastAPI，也应在对应的 service 中添加 `EnvironmentFile=` 或 `Environment=` 指令。

### 第七步：重载并启用服务

```bash
sudo systemctl daemon-reload
sudo systemctl enable gh-edge.service
sudo systemctl enable gh-mediamtx.service
```

### 第八步：启动服务并检查状态

```bash
sudo systemctl start gh-edge.service
sudo systemctl start gh-mediamtx.service
sudo systemctl status gh-edge.service
sudo systemctl status gh-mediamtx.service
```

### 第九步：配置 Nginx

将 `deploy/nginx.conf` 放入 Nginx 的 site configuration 目录，例如：

```bash
sudo cp 智能系统-演示/deploy/nginx.conf /etc/nginx/conf.d/strawberry.conf
```

然后测试并重载：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

### 第十步：开放防火墙端口

如果是 Ubuntu UFW：

```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
```

如果需要直接暴露视频端口以便调试 MediaMTX：

```bash
sudo ufw allow 8888/tcp   # HLS
sudo ufw allow 8889/tcp   # WHEP
sudo ufw allow 9997/tcp   # MediaMTX API（不建议暴露在公网）
```

生产环境建议只开放 80 和 443，视频流量走 Nginx 或仅对内网开放。

### 第十一步：配置域名和 SSL

1. 将域名 A 记录解析到服务器公网 IP。
2. 使用 Let's Encrypt 生成证书：

```bash
sudo certbot certonly --webroot -w /usr/share/nginx/html -d example.com --email admin@example.com --agree-tos
```

3. 在 Nginx 配置中将 `listen 80` 改为 `listen 443 ssl`，并填写证书路径。
4. 为 HTTP 到 HTTPS 增加跳转。

### 第十二步：验证后端

| 验证项 | 方法 |
|---|---|
| Health check | 访问 `http://域名/healthz`，期望返回 `ok` |
| API | 访问 `http://域名/api/...`，结合后端路由文档测试 |
| WebSocket | 使用前端或 WebSocket 客户端连接 `ws://域名/ws` |
| 视频 WHEP | 播放 `http://MTX_PUBLIC_HOST:whep_port/whep/?name=xxx` |
| 视频 HLS | 播放 `http://MTX_PUBLIC_HOST:hls_port/hls/xxx.m3u8` |
| Nginx 日志 | 查看 `/var/log/nginx/error.log` 和 `access.log` |
| Edge 日志 | `journalctl -u gh-edge.service -f` |
| MediaMTX 日志 | `journalctl -u gh-mediamtx.service -f` |

[本节提供部署步骤和通用命令，未直接分析具体源码行，因此不附“章节来源”]

## 依赖关系分析

```mermaid
flowchart TD
    Systemd["systemd"] --> EdgeUnit["gh-edge.service"]
    Systemd --> MtxUnit["gh-mediamtx.service"]
    Systemd --> Nginx["Nginx"]
    EdgeUnit --> EdgeProcess["Edge Agent"]
    MtxUnit --> MtxProcess["MediaMTX"]
    Nginx --> FastAPI["FastAPI / WS"]
    Nginx --> VideoPath["WHEP / HLS"]
    EdgeUnit -->|依赖| Mosquitto["Mosquitto"]
    EdgeUnit -->|使用| EnvFile["edge.env"]
    EdgeProcess -->|读取| EdgeConfig["edge/config.yaml"]
```

**图示来源**
- [gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)
- [gh-mediamtx.service:1-22](../../../../deploy/gh-mediamtx.service#L1-L22)
- [nginx.conf:1-78](../../../../deploy/nginx.conf#L1-L78)

**章节来源**
- [gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)
- [gh-mediamtx.service:1-22](../../../../deploy/gh-mediamtx.service#L1-L22)

## 性能与安全特性

### systemd 安全特性

Edge Agent 服务启用了较多安全选项：

- `NoNewPrivileges=true`：进程不能获取新的权限。
- `PrivateTmp=true`：每个服务拥有独立临时目录。
- `ProtectSystem=strict`：系统路径只读。
- `ProtectHome=true`：禁止访问用户家目录。
- `ProtectKernelTunables=true`：禁止修改内核可调参数。
- `ProtectKernelModules=true`：禁止加载内核模块。
- `ProtectControlGroups=true`：保护 cgroup。
- `RestrictSUIDSGID=true`：阻止 SUID/SGID 二进制。
- `UMask=0027`：新文件默认不对其他用户开放。
- `StateDirectory=strawberry-greenhouse ReadWritePaths=/var/lib/strawberry-greenhouse`：将数据写入限定目录。

这意味着，如果 Edge Agent 希望在自己的业务目录下写文件，必须以绝对路径写入，或使用 systemd 提供的 `ReadWritePaths` 白名单。

### Restart 行为

两个单元都设置了：

- `Restart=always`：任何退出码都会重启。
- `RestartSec=3`：短暂延迟后重启，避免雪崩。
- `StartLimitBurst=5`：短时间内最多允许 5 次重启；超过后可能被 systemd 冻结，直到冷却周期结束。

这对生产非常重要：一个反复崩溃的服务不会因为 bug 每秒重启几十次而导致 CPU 和资源抖动。

[本节为通用分析，不直接分析源码片段]

## 故障排查指南

### 1. systemd 启动后立即退出

**现象：** `systemctl status gh-edge.service` 显示 `exited` 或 `failed`，日志中出现 Python 报错。

**可能原因：**

- `EnvironmentFile` 路径不存在：`/etc/strawberry-greenhouse/edge.env` 未被创建。
- Python 路径不存在：`/opt/strawberry-greenhouse/venv/bin/python` 缺失。
- 工作目录错误：`WorkingDirectory` 指定的 `/opt/strawberry-greenhouse` 没有 `edge/agent.py`。
- 依赖未就绪：`mosquitto.service` 尚未启动。
- 权限不足：Edge Agent 尝试写入没有授权的目录。

**诊断命令：**

```bash
sudo systemctl status gh-edge.service
sudo journalctl -u gh-edge.service -n 100
ls -l /opt/strawberry-greenhouse/edge/agent.py
ls -l /opt/strawberry-greenhouse/venv/bin/python
test -f /etc/strawberry-greenhouse/edge.env && echo 存在 || echo 缺失
```

**解决建议：**

- 确认 environment file 存在且可读。
- 确认 virtual environment 已激活安装依赖。
- 确认项目树结构与 `gh-edge.service` 一致。
- 如果是开发部署，可将 `Wants=mosquitto.service` 注释后自行决定启动顺序。

**章节来源**
- [gh-edge.service:1-38](../../../../deploy/gh-edge.service#L1-L38)

### 2. 服务以 root 运行

**现象：** `systemctl status` 中 `user=root`，或进程所属用户为 root。

**可能原因：**

- 手动使用 `sudo` 启动，而不是让 systemd 管理。
- service 文件误改为 `User=root`。
- 服务以普通用户运行，但后续子进程又提权。

**诊断命令：**

```bash
ps -eo pid,user,comm | grep -E "(python|edge)"
id
grep "^User=" /etc/systemd/system/gh-edge.service
```

**解决建议：**

- 不要绕过 systemd 使用 root 启动生产服务。
- 检查 service 文件中是否为 `User=gh`。
- 若子进程需要特权，优先考虑通过最小化特权扩展解决。

**章节来源**
- [gh-edge.service:12-24](../../../../deploy/gh-edge.service#L12-L24)
- [gh-mediamtx.service:11-17](../../../../deploy/gh-mediamtx.service#L11-L17)

### 3. Permission denied

**现象：** 进程退出并提示 `Permission denied`。

**可能原因：**

- `/var/lib/strawberry-greenhouse` 所属用户不是 `gh`。
- 某个配置文件或数据库文件由 root 创建，普通用户无法写入。
- 程序试图写入被 `ProtectSystem=strict` 保护的目录。
- MediaMTX 无法写入状态文件。

**诊断命令：**

```bash
ls -la /var/lib/strawberry-greenhouse
ls -la /opt/strawberry-greenhouse/server/data
ls -la /opt/strawberry-greenhouse/edge_buffer.db 2>/dev/null
grep "Permission denied" /var/log/nginx/error.log
journalctl -u gh-edge.service -p err
```

**解决建议：**

```bash
sudo chown -R gh:gh /var/lib/strawberry-greenhouse
sudo chown -R gh:gh /opt/strawberry-greenhouse/server/data
sudo chown gh:gh /opt/strawberry-greenhouse/edge_buffer.db
```

**章节来源**
- [gh-edge.service:26-31](../../../../deploy/gh-edge.service#L26-L31)
- [gh-mediamtx.service:13-20](../../../../deploy/gh-mediamtx.service#L13-L20)

### 4. Nginx upstream connect refused

**现象：** Nginx 日志报 `connect() failed (111: Connection refused)`，浏览器收到 502 Bad Gateway。

**可能原因：**

- FastAPI 未启动或未监听 `0.0.0.0:8080`。
- Nginx 的 `proxy_pass http://server:8080` 指向 Docker 网络上的 `server` host，而不是本机。
- MediaMTX 未启动或端口号不一致。
- 防火墙阻止了本地端口。

**诊断命令：**

```bash
sudo ss -tlnp | grep -E "(8080|8888|8889|9997)"
curl -sv http://localhost:8080/api/health 2>&1
sudo nginx -t
tail -n 20 /var/log/nginx/error.log
```

**解决建议：**

- 若在本机部署，将 Nginx 的 `proxy_pass` 改为 `http://127.0.0.1:8080`。
- 若使用 Docker Compose，并确保 Nginx 在同一 network 中并能解析 `server`。
- 确认 FastAPI 进程存活且正在监听预期端口。

[本节不直接引用源码行，而是给出常见部署问题定位方法]

### 5. SSL 证书配置失败

**现象：** Nginx 启动时报证书不存在、格式错误或路径无效。

**常见错误：**

- 证书路径指向旧路径或 certbot 未生成新证书。
- 使用了带通配符或过期证书。
- 用户没有读取证书文件的权限。

**诊断命令：**

```bash
sudo nginx -t
ls -l /etc/letsencrypt/live/example.com/fullchain.pem
ls -l /etc/letsencrypt/live/example.com/privkey.pem
sudo certbot certificates
```

**解决建议：**

- 使用 `certbot renew` 刷新证书。
- 确保 Nginx 配置中 `ssl_certificate` 和 `ssl_certificate_key` 路径正确。
- 确保 nginx 进程对用户有读取证书的权限。

[本节为通用运维知识，不附加源码引用]

### 6. `PMI_API_URL` 或 Public Host 导致视频 URL 不正确

**说明：** 仓库中 FastAPI 代码实际使用的前缀是 `MTX_API_URL` 和 `MTX_PUBLIC_HOST`，而不是 `PMI_API_URL`。若你看到 “视频 URL 不正确”，最可能的原因是：

- `MTX_API_URL` 未配置或指向了不可达地址。
- `MTX_PUBLIC_HOST` 为空，导致返回的公开 URL 不带有效域名。
- `MTX_WHEP_PORT` 或 `MTX_HLS_PORT` 未配置，浏览器访问到的端口错误。
- 视频 URL 使用 `http`，但浏览器通过 `https` 访问网页，出现混合内容或被拦截。

**诊断命令：**

```bash
echo $MTX_API_URL
echo $MTX_PUBLIC_HOST
echo $MTX_WHEP_PORT
echo $MTX_HLS_PORT
```

**解决建议：**

- 设置 `MTX_PUBLIC_HOST=你的域名`。
- 设置 `MTX_API_URL=http://127.0.0.1:9997`，让 FastAPI 从本机调用 MediaMTX。
- 如需 https 视频播放，统一设置 `MTX_PUBLIC_SCHEME=https`，并确保 Nginx 或 MediaMTX 可提供 TLS。
- 确保 Nginx 将 WHEP/HLS 路径正确转发到 MediaMTX。

**章节来源**
- [app.py:112-140](../../../../server/app.py#L112-L140)
- [config.yaml（Server）:28-41](../../../../server/config.yaml#L28-L41)

### 7. 日志查询速查

| 目的 | 命令 |
|---|---|
| 查看 Edge Agent 实时日志 | `journalctl -u gh-edge.service -f` |
| 查看 MediaMTX 实时日志 | `journalctl -u gh-mediamtx.service -f` |
| 只看错误日志 | `journalctl -u gh-edge.service -p err -f` |
| 查看一小时内的日志 | `journalctl -u gh-edge.service --since="1 hour ago"` |
| 查看 Nginx 错误日志 | `tail -f /var/log/nginx/error.log` |
| 查看 Nginx 访问日志 | `tail -f /var/log/nginx/access.log` |
| 查看 systemd 整体调度问题 | `journalctl -k -b` 或 `dmesg` |

**章节来源**
- [gh-edge.service:32-36](../../../../deploy/gh-edge.service#L32-L36)
- [nginx.conf:10-14](../../../../deploy/nginx.conf#L10-L14)

## 结论

在 Linux/WSL 生产环境中，systemd 是管理边缘 Edge Agent、MediaMTX 等服务的最可靠选择。通过本文的步骤，你可以：

- 使用 `gh-edge.service` 以普通用户 `gh` 长期运行 Edge Agent。
- 使用 `gh-mediamtx.service` 托管 MediaMTX 二进制。
- 使用环境变量覆盖 `server/config.yaml` 中的敏感和运行期配置。
- 使用 Nginx 暴露统一的 Web 入口，并正确处理 WebSocket 和未来的视频路径。
- 借助 systemd 日志和 Nginx 日志进行排查。
- 在生产环境中启用最小权限、自动重启和健康检查相关配置。

最关键的是始终遵循“配置分离”原则：项目仓库放置默认配置，运维环境通过 systemd `EnvironmentFile`、`Server` 的 `P2_CONFIG` 和媒体服务的外部 yml 文件管理生产差异。这样既保持代码可移植，又符合生产部署的安全规范。