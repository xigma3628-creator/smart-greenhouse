# PyInstaller 二进制打包与 bin 资源

<cite>
**本文引用的文件**   
- [pack_edge.py](../../../../tools/pack_edge.py)
- [pack_server.py](../../../../tools/pack_server.py)
- [edge.spec](../../../../build/pyi/edge.spec)
- [server.spec](../../../../build/pyi/server.spec)
- [agent.py](../../../../edge/agent.py)
- [app.py](../../../../server/app.py)
- [db.py](../../../../server/db.py)
- [mediamtx.yml](../../../../tools/bin/mediamtx.yml)
- [mediamtx.runtime.yml](../../../../tools/bin/mediamtx.runtime.yml)
- [checksums-v1.15.6.sha256](../../../../tools/bin/checksums-v1.15.6.sha256)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [打包入口脚本分析](#打包入口脚本分析)
4. [PyInstaller 规范文件分析](#pyinstaller-规范文件分析)
5. [二进制输出结构与依赖收集](#二进制输出结构与依赖收集)
6. [MediaMTX 配置与运行时替换](#mediamtx-配置与运行时替换)
7. [重建二进制的标准流程](#重建二进制的标准流程)
8. [跨平台差异说明](#跨平台差异说明)
9. [常见问题排查](#常见问题排查)
10. [结论](#结论)

## 引言

本项目的 Python 后端由两部分组成：

- **边缘节点**：`edge/agent.py`，负责本地遥测采集、规则判断、MQTT 指令处理和离线缓冲。它被打包为 `edge.exe`（或对应平台的 `edge`），用于在温室现场运行。
- **服务后端**：基于 FastAPI 的 Web API，启动入口是 `tools/pack_server.py`，最终调用 `uvicorn.run(app, host="127.0.0.1", port=port)`。

这两个可执行文件都通过 PyInstaller 进行单文件或压缩包形式打包，构建逻辑集中在两个位置：

| 组件 | 打包入口 | PyInstaller 规范文件 | 主要产物 |
|---|---|---|---|
| 边缘节点 | `tools/pack_edge.py` | `build/pyi/edge.spec` | `dist/win-unpacked/edge.exe` 或 Linux 上的 `dist/edge` |
| 服务后端 | `tools/pack_server.py` | `build/pyi/server.spec` | `dist/win-unpacked/server.exe` 或 Linux 上的 `dist/server` |

本项目还包含 MediaMTX 视频流服务的配置文件和校验文件，但这些不属于 Python 二进制本身；它们通常由部署层或外部工具放在运行目录下。

**节来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)

## 项目结构定位

以下目录与打包任务直接相关：

```mermaid
graph TB
    root["仓库根目录"] --> tools["tools/"]
    build_dir["build/pyi/"] --> edge_spec["edge.spec"]
    build_dir --> server_spec["server.spec"]
    tools --> pack_edge["pack_edge.py"]
    tools --> pack_server["pack_server.py"]
    tools --> bin_dir["bin/"]
    edge_dir["edge/"] --> agent_py["agent.py"]
    server_dir["server/"] --> app_py["app.py"]
    dist_dir["dist/win-unpacked/resources/"]
    dist_dir --> media_dir["media/"]
    media_dir --> mediamtx_yml["mediamtx.yml"]
```

| 路径 | 作用 |
|---|---|
| `tools/pack_edge.py` | 边缘节点的单行入口，仅导入并调用 `edge.agent.main` |
| `tools/pack_server.py` | 后端 FastAPI 服务入口，使用环境变量设置端口并启动 Uvicorn |
| `build/pyi/edge.spec` | PyInstaller 规范：以 `pack_edge.py` 为入口，搜索路径含 `.` 和 `edge` |
| `build/pyi/server.spec` | PyInstaller 规范：显式收集 `uvicorn`、`fastapi`、`paho` 等子模块 |
| `edge/agent.py` | 边缘节点的完整业务逻辑和参数解析 |
| `server/app.py` | FastAPI 应用、生命周期、配置加载、API 路由 |
| `tools/bin` | MediaMTX 默认配置、运行时配置与版本校验清单 |
| `deploy/mediamtx.yml` | 部署示例中的 MediaMTX 配置模板 |
| `dist/win-unpacked/resources/media/mediamtx.yml` | Electron 构建产物中已包含的媒体配置 |

**图表来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [edge.spec:1-38](../../../../build/pyi/edge.spec#L1-L38)
- [server.spec:1-44](../../../../build/pyi/server.spec#L1-L44)

**节来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [edge.spec:1-38](../../../../build/pyi/edge.spec#L1-L38)
- [server.spec:1-44](../../../../build/pyi/server.spec#L1-L44)
- [agent.py:1-25](../../../../edge/agent.py#L1-L25)
- [app.py:1-15](../../../../server/app.py#L1-L15)

## 打包入口脚本分析

### 边缘节点入口 `pack_edge.py`

该文件非常简单，只做了两件事：

1. 在顶层导入 `agent`。
2. 作为 Python 主程序时，调用 `edge.agent.main()`。

PyInstaller 在打包时从该文件出发，按 `Analysis.pathex=['.', 'edge']` 查找模块。这意味着 `edge/agent.py` 可以直接以 `import agent` 的方式被导入，而不是要求 `from edge import agent`。这也是为什么 Edge 包需要在构建上下文中使用 `--paths edge`，或让 spec 把 `edge` 加入搜索路径。

关键语义如下：

| 项 | 说明 |
|---|---|
| 入口文件 | `tools/pack_edge.py` |
| 业务入口 | `edge/agent.py::main()` |
| 重要依赖 | `yaml`、`paho-mqtt`、`agents/drivers/sim_driver`、`mqtt_link`、`rules_engine`、`store` |
| 运行时参数 | 桌面壳传入 `--config`，指向用户目录下的 `edge-config.yaml` |
| 资源路径基础 | `os.path.dirname(os.path.abspath(__file__))` |

**节来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [agent.py:291-299](../../../../edge/agent.py#L291-L299)

### 服务后端入口 `pack_server.py`

该脚本的职责不是创建复杂的 CLI，而是让 `uvicorn` 启动 FastAPI 应用：

| 步骤 | 行为 |
|---|---|
| 导入 | `os`、`uvicorn`、`server.app.app` |
| 获取端口 | 从环境变量 `GH_SERVER_PORT` 读取，默认 `18880` |
| 绑定地址 | `127.0.0.1` |
| 日志级别 | `info` |
| 启动方式 | `uvicorn.run(app, ...)` |

服务本身的配置加载则交给 `server/app.py`。它会读取 `P2_CONFIG`、`P2_DB_PATH`、`P2_RULES_PATH`、`P2_PROJECT_ROOT` 以及多个 MQTT/Video/认证相关的的环境变量，因此“后端环境配置”主要不是由打包过程决定，而是由运行时的环境变量决定。

**节来源**
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [app.py:41-139](../../../../server/app.py#L41-L139)
- [db.py:14-19](../../../../server/db.py#L14-L19)

### 打包入口与服务入口的关系图

```mermaid
sequenceDiagram
    participant Spec as "PyInstaller"
    participant Executable as "打包后的可执行文件"
    participant Entrypoint as "pack_edge.py / pack_server.py"
    participant Business as "edge.agent / server.app"
    participant Runtime as "文件系统、MQTT、数据库"

    Spec->>Executable: "生成 EXE 与 PYZ"
    Executable->>Entrypoint: "启动主模块"
    Entrypoint->>Business: "导入并调用 main()"
    Business->>Runtime: "加载配置、连接依赖"
    Runtime-->>Business: "返回配置、连接结果"
    Business-->>Executable: "进入主循环或 Web 服务器"
```

**图表来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [agent.py:291-299](../../../../edge/agent.py#L291-L299)
- [app.py:249-287](../../../../server/app.py#L249-L287)

## PyInstaller 规范文件分析

### `edge.spec`

`edge.spec` 的核心配置如下：

| 字段 | 值 | 影响 |
|---|---|---|
| `Analysis.sources` | `['../../tools/pack_edge.py']` | 从仓库根目录指向打包入口 |
| `pathex` | `['.', 'edge']` | 允许以 `import agent` 引入 `edge/agent.py` |
| `binaries` | `[]` | 不额外注入任何二进制文件到包内 |
| `datas` | `[]` | 不通过 PyInstaller 注入静态数据文件 |
| `hiddenimports` | `[]` | 不追加隐藏导入 |
| `optimize` | `0` | 未启用优化字节码 |
| `EXE.name` | `'edge'` | 生成的可执行文件名 |
| `EXE.upx` | `True` | 使用 UPX 压缩 |
| `EXE.console` | `True` | 保留控制台输出 |

需要特别注意：**当前 spec 没有显式添加 `datas` 或 `binaries`**。这意味着 pyinstaller 不会自动把 `edge/config.yaml`、`edge/rules/default_rules.json`、`drivers/` 下的驱动等放进包中。实际运行依赖的是“相对当前可执行文件的目录结构”，或者运行时覆盖后的工作目录。

**节来源**
- [edge.spec:1-38](../../../../build/pyi/edge.spec#L1-L38)

### `server.spec`

`server.spec` 比 `edge.spec` 多了一个关键的隐式依赖收集步骤：

```python
hiddenimports += collect_submodules('uvicorn')
hiddenimports += collect_submodules('fastapi')
hiddenimports += collect_submodules('paho')
```

这些框架会动态扫描其内部子模块。如果不告诉 PyInstaller 要收集它们，可能出现类似“找不到 uvicorn.cli、fastapi.routing、paho.mqtt.client”之类的错误。

其余结构与 `edge.spec` 类似：

| 字段 | 值 | 含义 |
|---|---|---|
| `sources` | `['../../tools/pack_server.py']` | 以服务打包入口为根 |
| `pathex` | `['.']` | 相对于项目根目录查找模块 |
| `hiddenimports` | 收集后的一组动态模块列表 | 解决运行时动态导入问题 |
| `binaries` | `[]` | 不注入 native binary |
| `datas` | `[]` | 不直接注入数据文件 |
| `EXE.name` | `'server'` | 生成的可执行文件名 |

**节来源**
- [server.spec:1-44](../../../../build/pyi/server.spec#L1-L44)

### `localpycs` 编译缓存的作用

在 `build/pyi/edge/localpycs/` 与 `build/pyi/server/localpycs/` 中，PyInstaller 会保存 `.pyc` 哈希缓存。该缓存能加速重复构建：当某个纯 Python 源文件没变化时，PyInstaller 可以跳过重新解释编译这个模块，提高增量构建速度。

但它不是二进制产物的一部分，而是构建阶段的中间状态。重建二进制时可以删除整个 `build/pyi`，从而强制重新分析所有依赖。

**节来源**
- [build/pyi/edge/spec 产物布局](../../../../build/pyi/edge.spec)
- [build/pyi/server/spec 产物布局](../../../../build/pyi/server.spec)

## 二进制输出结构与依赖收集

### 当前 spec 的输出模式

由于两个 spec 都声明 `UPX=True` 且 `noarchive=False`，PyInstaller 会生成一个带有嵌入式包的引导型可执行文件。在未指定其他选项时，常见的输出是：

| 平台 | 典型产物 |
|---|---|
| Windows | `dist/edge.exe`、`dist/server.exe` |
| Linux | `dist/edge`、`dist/server` |
| Electron 上层产物 | `dist/win-unpacked/...` |

在本仓库中可以看到 Electron 解包目录 `dist/win-unpacked/resources/media/`，但 MediaMTX YAML 是媒体资源；Python 后端二进制并不是通过 Python `__file__` 直接加载该目录中的 YAML，而是通过 `server/db.py` 定义的 `PROJECT_ROOT` 和环境变量解析路径。

### 依赖层次关系

```mermaid
graph LR
    entry["打包入口"] --> spec["PyInstaller 规范"]
    spec --> edge_entry["pack_edge.py"]
    spec --> server_entry["pack_server.py"]
    edge_entry --> edge_agent["edge.agent"]
    server_entry --> fastapi_app["server.app"]
    edge_agent --> mqtt["paho-mqtt"]
    edge_agent --> yaml_lib["PyYAML"]
    fastapi_app --> uvicorn["Uvicorn"]
    fastapi_app --> fastapi_core["FastAPI"]
    fastapi_app --> pydantic["Pydantic"]
```

**图表来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [agent.py:12-20](../../../../edge/agent.py#L12-L20)
- [app.py:15-28](../../../../server/app.py#L15-L28)
- [server.spec:1-15](../../../../build/pyi/server.spec#L1-L15)

### 资源文件注入策略

目前 Python 后端并没有使用 PyInstaller 典型的资源封装机制（例如 `get_binascii` 或 `sys._MEIPASS`）。相反：

- 边缘节点用 `os.path.dirname(os.path.abspath(__file__))` 找到自身所在目录，然后组合 `config.yaml`。
- 服务后端用 `Path(__file__).resolve().parent` 拿到 `server/` 目录，再通过 `PROJECT_ROOT` 推导项目根目录。
- 这更接近“将 Python 代码和相关配置一起放置在一个稳定目录树中”的模式，而不是完全自解压式的单文件模式。

如果将来希望所有资源全部打包进单个 EXE，则需要修改 spec 的 `datas`，并在应用代码中加入针对 PyInstaller 运行时包目录的路径回退逻辑。

**节来源**
- [agent.py:291-299](../../../../edge/agent.py#L291-L299)
- [app.py:41-45](../../../../server/app.py#L41-L45)
- [db.py:17-18](../../../../server/db.py#L17-L18)

## MediaMTX 配置与运行时替换

### `tools/bin/mediamtx.yml`

这是 MediaMTX 的通用配置文件模板，包含全局设置、日志级别、日志目标、HTTP API、认证方式、Metrics、pprof、协议监听等大量可配置项。它是默认的“配置基线”，适用于需要从头开始配置 MediaMTX 的场景。

关键点：

| 键 | 含义 |
|---|---|
| `logLevel` | 日志级别，如 `error`、`warn`、`info`、`debug` |
| `logDestinations` | 日志输出目标，支持 stdout、file、syslog |
| `authMethod` | 认证方法，当前示例包含内部认证 |
| `api` | 是否启用控制 API |
| `metrics` | 是否启用 Prometheus 指标 |
| `webrtcAllowOrigins` | 允许访问 WebRTC 的前端域名 |

**节来源**
- [mediamtx.yml:1-70](../../../../tools/bin/mediamtx.yml#L1-L70)

### `tools/bin/mediamtx.runtime.yml`

运行时配置是一个面向当前开发或演示环境的配置片段。它比通用配置更短，重点覆盖以下部分：

| 字段 | 值与作用 |
|---|---|
| `api` | 开启控制 API |
| `apiAddress` | `127.0.0.1:9997` |
| `rtsp` | 开启 RTSP |
| `rtspAddress` | `:8554` |
| `hls` | 开启 HLS |
| `hlsAddress` | `:8888` |
| `webrtc` | 开启 WebRTC |
| `webrtcAddress` | `:8889` |
| `webrtcAdditionalHosts` | 示例中添加局域网 IP |
| `paths.cam1..cam4` | 每个通道使用 ffmpeg 生成测试视频源 |
| `logFile` | 写入 Windows 路径下的日志文件 |

运行时配置的用途是**在不改动默认配置文件的情况下，通过命令行参数覆盖某些运行选项**。也就是说，部署脚本应把 MediaMTX 的 `--config` 指向这个运行时文件，或在运行时合并到默认配置上。

需要注意的是：当前 runtime 文件里的路径包括本地绝对路径，例如 ComfyUI 和 F 盘安装位置。这不是跨机器复用的安全配置；迁移到其他机器的部署时，必须更新为对应路径。

**节来源**
- [mediamtx.runtime.yml:1-68](../../../../tools/bin/mediamtx.runtime.yml#L1-L68)

### `checksums-v1.15.6.sha256`

该文件是 MediaMTX v1.15.6 各平台包名的 SHA-256 校验和清单，包含：

| 平台 | 文件名 |
|---|---|
| macOS AMD64 | `mediamtx_v1.15.6_darwin_amd64.tar.gz` |
| macOS ARM64 | `mediamtx_v1.15.6_darwin_arm64.tar.gz` |
| Linux AMD64 | `mediamtx_v1.15.6_linux_amd64.tar.gz` |
| Linux ARM64 | `mediamtx_v1.15.6_linux_arm64.tar.gz` |
| Linux ARMv6 | `mediamtx_v1.15.6_linux_armv6.tar.gz` |
| Linux ARMv7 | `mediamtx_v1.15.6_linux_armv7.tar.gz` |
| Windows AMD64 | `mediamtx_v1.15.6_windows_amd64.zip` |

部署脚本可以用它验证下载的 MediaMTX 二进制完整性。如果校验失败，应检查网络下载、代理、磁盘损坏或镜像不一致等问题。

**节来源**
- [checksums-v1.15.6.sha256:1-7](../../../../tools/bin/checksums-v1.15.6.sha256#L1-L7)

### 运行时配置替代流程图

```mermaid
flowchart TD
    Start(["启动"]) --> ReadDefault["读取默认 MediaMTX 配置"]
    ReadDefault --> HasRuntime{"是否存在 runtime 配置？"}
    HasRuntime -->|否| UseDefault["使用默认配置运行"]
    HasRuntime -->|是| MergeConfig["将 runtime 配置应用到默认配置"]
    MergeConfig --> OverridePaths["覆盖 API、RTSP、HLS、WebRTC 等端口"]
    OverridePaths --> PathsCam["初始化摄像头通道"]
    PathsCam --> RunMTX["启动 MediaMTX"]
    UseDefault --> RunMTX
```

**图表来源**
- [mediamtx.yml:1-120](../../../../tools/bin/mediamtx.yml#L1-L120)
- [mediamtx.runtime.yml:1-68](../../../../tools/bin/mediamtx.runtime.yml#L1-L68)

## 重建二进制的标准流程

### 前置条件

1. 在项目根目录执行命令，确保相对路径正确。
2. 使用与目标平台匹配的 Python 环境：
   - 在 Windows 上用 Windows Python 构建 Windows 二进制。
   - 在 Linux 上用 Linux Python 构建 Linux 二进制。
3. 确认 `paho-mqtt`、`PyYAML`、`fastapi`、`uvicorn`、`pydantic` 等依赖已经安装在当前环境中。
4. 如需使用 MediaMTX，确保对应平台的 MediaMTX 包与 checksum 匹配。

### 重建边缘节点二进制

推荐命令：

```bash
cd 智能系统-演示
pyinstaller --clean --noconfirm build/pyi/edge.spec
```

清理并重新构建的关键点：

| 参数 | 说明 |
|---|---|
| `--clean` | 删除旧的 `build/pyi/edge` 与缓存，避免旧 `localpycs` 污染 |
| `--noconfirm` | 自动确认交互提示 |
| `build/pyi/edge.spec` | 使用预定义规范，而不是命令行拼接所有选项 |

预期产物位置：

| 平台 | 路径 |
|---|---|
| Windows | `dist/edge.exe` |
| Linux | `dist/edge` |

### 重建服务后端二进制

推荐命令：

```bash
cd 智能系统-演示
pyinstaller --clean --noconfirm build/pyi/server.spec
```

预期产物位置：

| 平台 | 路径 |
|---|---|
| Windows | `dist/server.exe` |
| Linux | `dist/server` |

### 输出目录结构概览

```mermaid
graph TB
    dist["dist/"] --> edge_exe["edge.exe / edge"]
    dist --> server_exe["server.exe / server"]
    win_unpack["dist/win-unpacked/"]
    win_unpack --> res["resources/"]
    res --> web_res["web/"]
    res --> media_res["media/"]
    media_res --> mediamtx_yaml["mediamtx.yml"]
    win_resources["dist2/win-unpacked/resources/"]
    win_resources --> edge_pkg["edge/"]
    edge_pkg --> edge_conf["edge-config.yaml"]
    edge_pkg --> rules["default_rules.json"]
    win_resources --> server_pkg["server/"]
    server_pkg --> server_conf["server-config.yaml"]
```

**图表来源**
- [pack_edge.py:1-8](../../../../tools/pack_edge.py#L1-L8)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [edge.spec:14-38](../../../../build/pyi/edge.spec#L14-L38)
- [server.spec:18-44](../../../../build/pyi/server.spec#L18-L44)

### 验证方式

#### 边缘节点

1. 启动后可看到控制台输出，因为 spec 设置了 `console=True`。
2. 检查是否能加载 `edge/config.yaml`。若报错找不到配置文件，说明目录结构或相对路径不正确。
3. 检查本地 MQTT Broker 是否可用。
4. 检查规则是否成功加载。

#### 服务后端

1. 查看端口：默认由 `GH_SERVER_PORT` 提供，默认值为 `18880`。
2. 访问 `/api/health`，确认 FastAPI 健康检查返回 `ok`、`db`、`mqtt` 状态。
3. 确认数据库文件位于预期的 `P2_DB_PATH`。
4. 如果使用了视频功能，确认 MediaMTX API 地址、HLS 与 WebRTC 端口与 `server.yaml` 或环境变量一致。

**节来源**
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [agent.py:291-299](../../../../edge/agent.py#L291-L299)
- [app.py:110-139](../../../../server/app.py#L110-L139)
- [app.py:230-248](../../../../server/app.py#L230-L248)

## 跨平台差异说明

### Windows

- Python 可执行文件后缀为 `.exe`。
- `PACK_EDGE` 和 `PACK_SERVER` 的 spec 会生成 `edge.exe` 和 `server.exe`。
- `mediamtx.runtime.yml` 中使用 Windows 风格路径（例如 `F:\草莓大棚\...`），不适合直接复制到非 Windows 环境。
- Windows 下杀毒软件更容易对自包含可执行文件做启发式检查，可能产生误报。

### Linux

- 默认产物为不带扩展名的可执行文件。
- Linux 上可能缺少 C/C++ 依赖库或 glibc 版本不符合 MediaMTX 需求。
- Python 动态依赖（例如 `paho-mqtt` 使用的底层库）也必须满足目标发行版的运行时环境。
- 若使用 systemd 或其他进程管理器，应以对应服务格式注册服务，并明确设置 `P2_PROJECT_ROOT`、`P2_CONFIG` 等环境变量。

### 构建一致性建议

- 不要把在某一平台上生成的 `build/pyi` 或 `dist/` 直接复制到另一平台继续构建。
- 每个平台都应使用该平台的 Python 环境单独执行 `pyinstaller --clean`。
- 如果部署脚本需要根据平台选择不同 MediaMTX 包，则应从 `checksums-v1.15.6.sha256` 中选择对应的目标包名。

**节来源**
- [edge.spec:28-38](../../../../build/pyi/edge.spec#L28-L38)
- [server.spec:32-44](../../../../build/pyi/server.spec#L32-L44)
- [mediamtx.runtime.yml:1-68](../../../../tools/bin/mediamtx.runtime.yml#L1-L68)
- [checksums-v1.15.6.sha256:1-7](../../../../tools/bin/checksums-v1.15.6.sha256#L1-L7)

## 常见问题排查

### paho-mqtt 在包中缺失

**现象**

运行时抛出无法导入 `paho.mqtt.client` 或其子模块的错误。

**原因**

`paho-mqtt` 的部分实现通过动态导入加载。`edge.spec` 当前没有显式添加 `hiddenimports`，也没有添加 `collect_submodules('paho')`。相比之下，`server.spec` 已经显式收集了 `paho` 的子模块，而 Edge 打包入口也依赖 `paho-mqtt`。

**处理建议**

1. 在 `build/pyi/edge.spec` 中加入与 `server.spec` 类似的隐藏导入：

   ```python
   hiddenimports = []
   hiddenimports += collect_submodules('paho')
   ```

2. 清理旧构建缓存并重试：

   ```bash
   pyinstaller --clean --noconfirm build/pyi/edge.spec
   ```

3. 在隔离环境下验证该 Python 环境确实安装了 `paho-mqtt`。

**参考来源**
- [edge.spec:1-15](../../../../build/pyi/edge.spec#L1-L15)
- [server.spec:1-15](../../../../build/pyi/server.spec#L1-L15)
- [agent.py:12-20](../../../../edge/agent.py#L12-L20)

### PyYAML 缺失

**现象**

边缘或服务端启动时报告无法导入 `yaml`。

**原因**

Edge 和服务端都使用 `PyYAML`：

- 边缘节点在 `edge/agent.py` 中 `import yaml`。
- 后端在 `server/app.py` 中 `from fastapi import ...; import yaml`。

PyInstaller 一般能发现常规导入，但在某些隔离虚拟环境、冻结环境或特殊依赖布局下也可能漏检。

**处理建议**

1. 在当前打包环境中确认 `python -c "import yaml"` 正常。
2. 如果仍有问题，可在对应 spec 中添加：

   ```python
   hiddenimports += collect_submodules('yaml')
   ```

3. 删除旧的 `build/pyi` 后重新构建。

**参考来源**
- [agent.py:12-17](../../../../edge/agent.py#L12-L17)
- [app.py:15-28](../../../../server/app.py#L15-L28)

### FastAPI 或 Uvicorn 模块缺失

**现象**

服务后端启动失败，提示找不到 `uvicorn.server`、`fastapi.routing`、`fastapi.middleware.cors` 等动态模块。

**原因**

FastAPI 和 Uvicorn 都大量使用反射和动态模块加载。当前 `server.spec` 已经通过 `collect_submodules` 显式收集：

- `uvicorn`
- `fastapi`
- `paho`

**处理建议**

1. 不要随意注释或删除 spec 中的这三行 `hiddenimports`。
2. 检查是否使用了与 Python 版本不兼容的二进制发布包。
3. 在 Windows 上使用 PowerShell 或 cmd 重新运行构建命令，避免 shell 编码问题干扰 pip 解析包名。

**参考来源**
- [server.spec:1-15](../../../../build/pyi/server.spec#L1-L15)
- [pack_server.py:1-12](../../../../tools/pack_server.py#L1-L12)
- [app.py:15-28](../../../../server/app.py#L15-L28)

### 相对数据路径找不到

**现象**

边缘节点找不到 `edge-config.yaml`，或后端找不到 `server/data/p2.db`、`server/config.yaml`。

**常见原因**

1. 可执行文件不在预期的 `edge/` 或 `server/` 同目录结构中运行。
2. 打包时没有把必要配置放入可执行文件同级的稳定目录。
3. Windows 杀毒软件或云盘同步把相关文件删除或移动到别处。
4. 服务被 systemd/服务管理程序以非预期工作目录启动。

**排查建议**

1. 使用 `os.path.dirname(os.path.abspath(__file__))` 或 `Path(__file__).resolve().parent` 打印实际路径，确认二进制所在位置。
2. 检查 `PROJECT_ROOT` 是否为期望的项目根目录。
3. 对于服务后端，明确设置 `P2_PROJECT_ROOT` 或确保服务的工作目录就是仓库根。
4. 如果使用 Electron 上层产物，注意 `dist/win-unpacked/resources/` 下已有 `media/mediamtx.yml`，但 Python 后端不一定直接读那里。

**参考来源**
- [agent.py:291-299](../../../../edge/agent.py#L291-L299)
- [app.py:41-45](../../../../server/app.py#L41-L45)
- [db.py:17-19](../../../../server/db.py#L17-L19)

### Windows 杀毒软件误报

**现象**

Windows Defender 或其他杀毒软件立即删除或隔离 `edge.exe`、`server.exe`。

**原因**

PyInstaller + UPX 生成的单文件可执行程序常被安全软件标记为高风险行为；尤其是二进制体积较大、带控制台、调用外部子进程。

**建议**

1. 在可信构建服务器上重新生成二进制，不要重复复制他人发布的二进制文件。
2. 向组织的安全团队提交样本和构建脚本，申请白名单。
3. 必要时暂时关闭启发式扫描后再构建，但构建完成后恢复防护。
4. 不要把生产构建产物直接复制到易被第三方改写的共享目录。

**参考来源**
- [edge.spec:28-38](../../../../build/pyi/edge.spec#L28-L38)
- [server.spec:32-44](../../../../build/pyi/server.spec#L32-L44)

### MediaMTX 二进制缺失或校验失败

**现象**

部署脚本报告找不到 MediaMTX 可执行文件，或 SHA-256 校验失败。

**原因**

1. MediaMTX 并非 Python 包的一部分，应由部署逻辑下载或复制。
2. 下载链接可能被代理改写，导致内容变化。
3. 平台选择不正确，例如在 Linux 上拉取了 Windows zip。
4. 使用了不完整的压缩包或中断的下载。

**排查建议**

1. 先确认目标平台和架构，再从 `checksums-v1.15.6.sha256` 中找到对应的 tar.gz 或 zip 文件名。
2. 对下载完成的压缩包计算 SHA-256，与校验清单比较。
3. 若失败，删除残留文件后重新下载。
4. 不要信任无校验和的外部二进制。
5. 如果部署逻辑只是根据版本号推断包名，应统一维护一份版本与文件名映射表。

**参考来源**
- [checksums-v1.15.6.sha256:1-7](../../../../tools/bin/checksums-v1.15.6.sha256#L1-L7)

### Linux 上缺少运行库

**现象**

启动 `edge` 或 `server` 时报类似“缺少 libstdc++.so.6、libm.so、ldd 找不到库”的错误，或 MediaMTX 二进制无法运行。

**原因**

- Python 扩展或系统依赖需要特定版本的动态库。
- glibc 版本低于目标二进制要求。
- MediaMTX 原生二进制依赖操作系统提供的音视频栈或系统库。

**建议**

1. 使用 `ldd ./dist/server` 或 `ldd ./dist/edge` 查看缺失动态库。
2. 安装最小化的发行版支持包（例如 Ubuntu 上的 `libc6`、`gcc-10-base`、`libstdc++6` 等）。
3. 尽量在接近生产环境的 Docker 镜像中构建和测试 Linux 二进制。
4. 对 MediaMTX 单独验证：先用官方提供的相同平台 tar.gz 确认系统库可用，再判断是否是本项目打包引入的问题。

### 运行时 MediaMTX 配置覆盖异常

**现象**

API、RTSP、HLS、WebRTC 端口未按预期生效，或摄像头通道没有视频流。

**原因**

`mediamtx.runtime.yml` 是当前环境的定制片段，其中包含：

- 特定 API 地址：`127.0.0.1:9997`
- 特定日志路径：Windows 绝对路径
- 特定 ffmpeg 测试源路径：ComfyUI 和 F 盘绝对路径

部署时如果直接使用此文件而不调整路径，会导致其他机器或容器里启动失败。

**建议**

1. 为部署目标新建一个 runtime 配置副本，并修改：
   - `logFile`
   - `webrtcAdditionalHosts`
   - `runOnDemand` 中的 ffmpeg 路径
2. 通过环境变量暴露 API 地址，确保 `server/app.py` 的 video 配置和 MediaMTX API 端口一致。
3. 在 CI 或预发环境加一步配置校验：检查端口占用、日志目录可写、ffmpeg 存在。

**参考来源**
- [mediamtx.yml:1-120](../../../../tools/bin/mediamtx.yml#L1-L120)
- [mediamtx.runtime.yml:1-68](../../../../tools/bin/mediamtx.runtime.yml#L1-L68)
- [app.py:289-319](../../../../server/app.py#L289-L319)

## 结论

本项目的二进制打包围绕两个入口脚本和两个 PyInstaller 规范展开：

- `pack_edge.py` 与 `build/pyi/edge.spec` 构建边缘节点；
- `pack_server.py` 与 `build/pyi/server.spec` 构建 FastAPI 后端；
- 两者都使用 UPX，保持 console 模式以便调试；
- `server.spec` 已经显式处理了 FastAPI/Uvicorn/paho 的动态导入风险；
- `edge.spec` 当前缺乏同样的显式依赖声明，建议在未来补充 `collect_submodules('paho')`；
- MediaMTX 是独立于 Python 包的原生服务，其默认配置和运行时配置分别保存在 `tools/bin/mediamtx.yml` 和 `mediamtx.runtime.yml`，校验和清单则放在 `checksums-v1.15.6.sha256`；
- 当前的 Python 后端更依赖稳定的目录结构和环境变量，而不是完全自包含的资源包；
- 重建二进制时推荐使用 `--clean` 清除 `localpycs` 与缓存，避免历史构建污染结果。