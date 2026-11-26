# Electron 桌面版打包与 NSIS 安装器

<cite>

**本文引用的文件**   
- [desktop/main.cjs](../../../../desktop/main.cjs)
- [package.json](../../../../package.json)
- [src/main.js](../../../../src/main.js)
- [src/scene3d.js](../../../../src/scene3d.js)
- [tools/embed_glb.mjs](../../../../tools/embed_glb.mjs)
- [智能系统-演示/pack/web/index.html](../../../../pack/web/index.html)
- [智能系统-演示/pack/edge/edge-config.yaml](../../../../pack/edge/edge-config.yaml)
- [智能系统-演示/pack/server/server-config.yaml](../../../../pack/server/server-config.yaml)
- [智能系统-演示/pack/media/mediamtx.yml](../../../../pack/media/mediamtx.yml)
- [dist2/win-unpacked/resources/bin/](../../../../dist2/win-unpacked/resources/bin/)
- [dist2/win-unpacked/resources/edge/edge-config.yaml](../../../../dist2/win-unpacked/resources/edge/edge-config.yaml)
- [dist2/win-unpacked/resources/server/server-config.yaml](../../../../dist2/win-unpacked/resources/server/server-config.yaml)
- [dist2/win-unpacked/resources/media/mediamtx.yml](../../../../dist2/win-unpacked/resources/media/mediamtx.yml)
- [dist2/win-unpacked/resources/web/index.html](../../../../dist2/win-unpacked/resources/web/index.html)

</cite>

## 目录

1. [简介](#简介)
2. [项目结构与双阶段构建](#项目结构与双阶段构建)
3. [主进程职责：desktopmaincjs](#主进程职责desktopmaincjs)
4. [安装包内部资源结构](#安装包内部资源结构)
5. [前端构建与 GLB 嵌入约束](#前端构建与-glb-嵌入约束)
6. [版本产物、调试产物与安装路径](#版本产物调试产物与安装路径)
7. [启动命令与运行流程](#启动命令与运行流程)
8. [依赖关系与扩展点](#依赖关系与扩展点)
9. [常见问题与排障](#常见问题与排障)
10. [部署最佳实践](#部署最佳实践)
11. [结论](#结论)

## 简介

`strawberry-smart-greenhouse` 的 Electron 桌面版由两个关键部分组成：

- **主进程 `desktop/main.cjs`**：负责创建窗口、加载预构建的 Web 界面、拉起后端服务、边缘程序和媒体服务，并管理这些子进程的生命周期。
- **electron-builder 配置 `package.json`**：定义如何把 `pack/web`、`pack/edge`、`pack/server`、`pack/media`、`pack/bin` 等资源打包进 Windows NSIS 安装包，并控制安装行为。

本项目的目标是在 Windows 上提供一个可安装的一体化桌面应用：既可以打开纯演示界面，也可以启动真实链路，包括 MQTT Broker、Web 后端、边缘服务和视频流媒体程序。

## 项目结构与双阶段构建

本项目在本地开发、发布前检查和最终安装包生成之间存在明确的阶段划分：

| 阶段 | 主要命令或动作 | 输入 | 输出或影响 |
|---|---|---|---|
| GLB 资源预处理 | `npm run build:glb` | `assets/greenhouse.glb` | `assets/glb_b64.js` |
| 前端 JS 构建 | `npm run build:js` 或 `npm run build` | `src/main.js` | `app.js`（由 esbuild 打包） |
| Python 二进制品阶段化 | `npm run pack:py` | edge、server 源码 | `pack/bin/edge.exe`、`pack/bin/server.exe` |
| 打包前准备 | `npm run pack:stage` | 构建后的界面和资源 | `pack/web`、`pack/edge`、`pack/server`、`pack/media` 等 |
| 桌面发布 | `npm run dist` | 所有构建产物 | `dist/智能温室-安装包-v${version}.exe` |
| 开发运行 | `npm run desktop` | 源码与 `pack` 目录 | 使用 Electron 直接加载源码 |

其中脚本 `dist` 是最终发布入口：它先执行 `pack:stage` 和 `pack:py`，再调用 `electron-builder --win nsis`。也就是说，发布流程包含 **工具链阶段**（GLB、esbuild、PyInstaller、打包整理）和 **安装包阶段**（electron-builder）。

```mermaid
flowchart TD
    A["源码与 pack 目录"] --> B["GLB 内嵌为 base64"]
    B --> C["esbuild 构建前端"]
    C --> D["Python 二进制品打包"]
    D --> E["pack_stage 整理资源"]
    E --> F["electron-builder 创建 NSIS 安装包"]
    F --> G["dist 目录下安装包"]
```

图表来源  
- [package.json:9-21](../../../../package.json#L9-L21)  
- [tools/embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)

章节来源  
- [package.json:9-21](../../../../package.json#L9-L21)  
- [package.json:48-64](../../../../package.json#L48-L64)

## 主进程职责：desktop/main.cjs

### 核心职责

`desktop/main.cjs` 是 Electron 主进程的入口，主要承担以下职责：

1. **选择资源根路径**：根据 `app.isPackaged` 判断当前是否处于打包后环境。打包后使用 `process.resourcesPath`，未打包时回退到 `__dirname/..` 的 `pack` 目录。
2. **加载 Web 界面**：默认创建演示窗口，并从 `RES/web/index.html` 加载 UI。
3. **处理生命周期**：在应用准备好时创建菜单和初始窗口；在所有窗口关闭后停止已启动的后端进程并退出应用。
4. **访问额外资源**：通过 `extraResources` 注入的 `bin`、`edge`、`server`、`media` 目录启动对应程序。
5. **维护用户数据**：将默认配置文件和规则复制到用户数据目录，避免在安装目录下写文件。
6. **启动并监控真实链路**：启动内建 Broker、后端服务、边缘程序和视频媒体服务，并通过健康接口等待后端就绪。
7. **提供菜单和烟雾测试**：暴露演示模式、真实链路、数据目录、退出以及自动化截图检测能力。

### 运行时资源解析逻辑

主进程定义了如下关键常量与路径策略：

| 名称 | 含义 | 打包后行为 |
|---|---|---|
| `RES` | 外部资源根目录 | 打包后等于 `process.resourcesPath` |
| `WEB` | Web 界面根目录 | `RES/web` |
| `BIN` | 二进制品目录 | `RES/bin` |
| `EDGE_EXE` | 边缘程序 | `RES/bin/edge.exe` |
| `MEDIA_EXE` | 视频媒体服务 | `RES/media/mediamtx.exe` |

这里有一个重要语义：`pack/web` 虽然通过 `extraResources` 映射到 `web` 目录，但 `RES` 本身并不是 Electron 标准 `resources` 顶层。由于 `RES = process.resourcesPath`，实际 Web 界面从 `RES/web/index.html` 加载，因此 electron-builder 配置的 `extraResources.web` 必须指向打包后的 `resources/web/index.html`。

### 用户数据初始化

应用首次启动时会确保用户数据目录存在，并把默认配置文件从内置资源拷贝到用户目录：

| 用户目录文件 | 来源资源 | 用途 |
|---|---|---|
| `server-config.yaml` | `pack/server/server-config.yaml` | 后端配置 |
| `edge-config.yaml` | `pack/edge/edge-config.yaml` | 边缘程序配置 |
| `rules/default_rules.json` | `pack/edge/rules/default_rules.json` | 边缘规则集 |
| `mediamtx.yml` | `pack/media/mediamtx.yml` | 视频媒体服务配置 |

这样做有两个目的：

1. 允许运行期修改用户目录中的配置和数据库，而不污染安装目录。
2. 保证二次启动时不会反复覆盖已有文件。

### 服务启动与健康检查

`startStack` 按以下顺序工作：

1. 初始化用户数据。
2. 启动内建 MQTT Broker。
3. 如果 `BIN/server.exe` 存在，则以后端环境变量方式启动它。
4. 如果 `edge.exe` 存在，则以命令行参数传入用户目录中的边缘配置。
5. 如果 `mediamtx.exe` 存在，则传入用户目录中的 `mediamtx.yml`。
6. 轮询 `/api/health` 接口，最多等待约 25 秒。
7. 成功后打开真实链路页面。

后端启动时使用的环境变量包括：

| 环境变量 | 值或含义 |
|---|---|
| `P2_PROJECT_ROOT` | 预构建 Web 界面目录 |
| `P2_CONFIG` | 用户目录中的服务器配置路径 |
| `P2_DB_PATH` | 用户数据目录下的 SQLite 数据库路径 |
| `P2_RULES_PATH` | 用户数据目录中的规则路径 |
| `GH_SERVER_PORT` | 后端监听端口 |
| `ADMIN_TOKEN`、`GUEST_TOKEN` | 访问令牌 |

### 进程管理与退出行为

主进程用 `procs` 数组跟踪子进程，并提供统一清理逻辑：

- 子进程异常退出时从进程列表中移除。
- 停止链路会终止所有子进程。
- Broker 服务器和实例分别关闭。
- 真实链路窗口关闭后释放引用。
- 应用退出事件中也触发链路清理。

```mermaid
sequenceDiagram
    participant U as "用户"
    participant M as "主进程"
    participant W as "浏览器窗口"
    participant S as "后端服务"
    participant E as "边缘程序"
    participant X as "媒体服务"

    U->>M: "启动真实链路"
    M->>M: "初始化用户数据"
    M->>M: "启动内建 Broker"
    M->>X: "启动 mediamtx"
    M->>E: "启动 edge"
    M->>S: "启动 server"
    M->>S: "轮询健康接口"
    S-->>M: "服务就绪"
    M->>W: "打开实时窗口"
```

图表来源  
- [desktop/main.cjs:1-37](../../../../desktop/main.cjs#L1-L37)  
- [desktop/main.cjs:115-152](../../../../desktop/main.cjs#L115-L152)  
- [desktop/main.cjs:154-184](../../../../desktop/main.cjs#L154-L184)  
- [desktop/main.cjs:195-271](../../../../desktop/main.cjs#L195-L271)

章节来源  
- [desktop/main.cjs:1-37](../../../../desktop/main.cjs#L1-L37)  
- [desktop/main.cjs:38-91](../../../../desktop/main.cjs#L38-L91)  
- [desktop/main.cjs:115-184](../../../../desktop/main.cjs#L115-L184)  
- [desktop/main.cjs:186-271](../../../../desktop/main.cjs#L186-L271)

## 安装包内部资源结构

electron-builder 的 `files` 字段只包含 `desktop/**` 和 `package.json`。其他功能所需的资源全部通过 `extraResources` 复制。这意味着：

- `desktop/main.cjs` 是 Electron 可识别的主入口。
- `package.json` 提供 electron-builder 配置和版本号。
- `pack/web`、`pack/bin`、`pack/edge`、`pack/server`、`pack/media` 不会按常规 npm 模块方式被安装，而是作为“额外资源”进入安装包。

### extraResources 映射表

| 源目录 | 安装包目标目录 | 内容说明 |
|---|---|---|
| `pack/web` | `web` | 预构建的前端界面 |
| `pack/bin` | `bin` | PyInstaller 产物，如 `server.exe`、`edge.exe` |
| `pack/edge` | `edge` | 边缘程序配置和默认规则 |
| `pack/server` | `server` | 后端服务的配置文件 |
| `pack/media` | `media` | mediamtx 的 YAML 配置文件 |

注意：`pack/bin` 目前为空目录，但 electron-builder 仍会保留该位置。真正的 `server.exe` 和 `edge.exe` 需要由 `npm run pack:py` 生成后放到 `pack/bin`。

### dist2/win-unpacked 的实际目录

调试产物中可以看到实际解压后的资源布局：

```
win-unpacked/resources/
├── bin/
├── edge/
│   ├── rules/
│   │   └── default_rules.json
│   └── edge-config.yaml
├── media/
│   └── mediamtx.yml
├── server/
│   └── server-config.yaml
└── web/
    ├── assets/icons/
    ├── edge/rules/
    │   └── default_rules.json
    ├── index.html
    ├── manifest.webmanifest
    ├── styles.css
    └── sw.js
```

这表明 `extraResources` 的每个条目都变成了 `resources/` 下的同名子目录，而主进程通过 `process.resourcesPath` + `web` 子目录读取界面。

```mermaid
graph TB
    R["process.resourcesPath"]
    RW["resources/web<br/>index.html"]
    RB["resources/bin<br/>edge.exe / server.exe"]
    RE["resources/edge<br/>edge-config.yaml"]
    RS["resources/server<br/>server-config.yaml"]
    RM["resources/media<br/>mediamtx.yml"]

    R --> RW
    R --> RB
    R --> RE
    R --> RS
    R --> RM
```

图表来源  
- [package.json:37-46](../../../../package.json#L37-L46)  
- [desktop/main.cjs:5-18](../../../../desktop/main.cjs#L5-L18)  
- [dist2/win-unpacked/resources/web/index.html](../../../../dist2/win-unpacked/resources/web/index.html)

章节来源  
- [package.json:32-46](../../../../package.json#L32-L46)  
- [package.json:57-64](../../../../package.json#L57-L64)

## 前端构建与 GLB 嵌入约束

### GLB 的嵌入机制

三维场景模型 `assets/greenhouse.glb` 由 `tools/embed_glb.mjs` 转换为 base64 字符串，并写入 `assets/glb_b64.js`，形式为全局变量 `window.__GLB_B64`。

随后 `src/scene3d.js` 的加载逻辑优先使用这个全局变量：

1. 如果存在 `window.__GLB_B64`，则将其转换为二进制缓冲区并直接解析 glTF。
2. 否则 fallback 到 `fetch('assets/greenhouse.glb')`，从同域资源请求 GLB 文件。

这个设计是为了支持双击 `file://` 打开网页时也能加载三维场景，因为某些浏览器对 `file://` 下跨文件或安全策略的限制较严格。

### 打包前后差异

| 场景 | GLB 加载方式 | 约束 |
|---|---|---|
| 开发构建后 | `window.__GLB_B64` 存在 | 不依赖独立 GLB 文件 |
| 发布前手动构建 | 同上 | 必须运行 `build:glb` |
| 发布后 Electron 界面 | 同上 | Web 资源已在安装包内 |
| 原始 HTML 无构建步骤 | 回退到 `assets/greenhouse.glb` 请求 | 需要保持 GLB 与原 HTML 在同一作用域 |
| GLB base64 过大 | JavaScript 文件非常大 | 可能拖慢加载、增加内存占用 |

因此，“打包前后加载方式差异”不是主进程改变了 URL，而是 **构建步骤决定 GLB 是否以 base64 变量形式存在**。

```mermaid
flowchart TD
    A["场景初始化"] --> B{"window.__GLB_B64 是否存在"}
    B -->|是| C["base64 转二进制"]
    C --> D["GLTFLoader.parse"]
    B -->|否| E["fetch assets/greenhouse.glb"]
    E --> F["arrayBuffer 解析"]
    D --> G["渲染温室模型"]
    F --> G
```

图表来源  
- [tools/embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)  
- [src/scene3d.js:128-189](../../../../src/scene3d.js#L128-L189)

章节来源  
- [tools/embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)  
- [src/main.js:1-15](../../../../src/main.js#L1-L15)  
- [src/scene3d.js:128-189](../../../../src/scene3d.js#L128-L189)

## 版本产物、调试产物与安装路径

### 安装版本

`package.json` 中定义的包名为 `strawberry-smart-greenhouse`，产品名和版本号分别为：

| 配置项 | 值 |
|---|---|
| `name` | `strawberry-smart-greenhouse` |
| `version` | `1.0.0` |
| `productName` | `智能温室` |
| `appId` | `com.gh.smartgreenhouse` |

NSIS 安装包的输出文件名模板是 `智能温室-安装包-v${version}.${ext}`，例如 `v1.0.0` 的产物通常位于 `dist` 目录。

### 调试产物

`dist2` 是由调试构建产生的产物，用于观察安装包解压后的文件系统结构。其中的 `win-unpacked/resources` 就是发布后应用在资源根目录中可见的内容。

### 安装路径与启动

electron-builder 的 `nsis` 配置表明：

- 不是单点击装。
- 不按机器级安装。
- 允许用户选择安装目录。
- 创建桌面快捷方式和开始菜单快捷方式。
- 卸载时不删除应用数据。

快捷方式名称为 `智能温室`。由于没有设置自定义安装目录前缀或其他安装路径相关选项，NSIS 默认会将程序安装在用户选择的安装目录，而不是固定锁定系统目录。

卸载策略很重要：`deleteAppDataOnUninstall: false` 表示卸载不会删除 `userData` 中的数据库、规则和日志。这有利于保留用户数据，但也意味着残留数据可能需要手动清理。

章节来源  
- [package.json:24-30](../../../../package.json#L24-L30)  
- [package.json:51-64](../../../../package.json#L51-L64)

## 启动命令与运行流程

### 开发阶段

| 命令 | 行为 |
|---|---|
| `npm run desktop` | 使用 Electron 启动当前目录，主入口为 `desktop/main.cjs` |
| `npm run smoke` | 开发环境冒烟测试，等价于直接运行 `electron .` |
| `npm run build` | 先嵌入 GLB，再使用 esbuild 构建前端 |
| `npm run build:glb` | 单独执行 GLB 转换 |
| `npm run pack:stage` | 执行打包前准备阶段 |
| `npm run pack:py` | 使用 PyInstaller 生成 edge 与 server 的二进制品 |
| `npm run dist` | 完整发布流程 |

### 运行时的两种入口

主进程在 `app.whenReady` 中根据环境变量切换行为：

| 条件 | 行为 |
|---|---|
| `GH_SMOKE=1` | 执行自动化烟雾测试，截取截图并输出结果 |
| 未设置环境变量 | 创建演示窗口 |

演示模式和真实链路的区别：

- 演示模式直接加载本地 Web 界面。
- 真实链路会启动后端，然后在 `http://127.0.0.1:${SERVER_PORT}/?source=live&token=...` 下打开另一个窗口。

章节来源  
- [package.json:9-21](../../../../package.json#L9-L21)  
- [desktop/main.cjs:255-271](../../../../desktop/main.cjs#L255-L271)  
- [desktop/main.cjs:154-184](../../../../desktop/main.cjs#L154-L184)

## 依赖关系与扩展点

### npm 依赖

| 分组 | 依赖 | 作用 |
|---|---|---|
| 运行时 | `three` | 三维场景渲染 |
| 运行时 | `aedes` | 内建 MQTT Broker |
| 开发时 | `electron` | Electron 运行时 |
| 开发时 | `electron-builder` | NSIS 安装包制作 |
| 开发时 | `esbuild` | 前端 JS 构建 |

### 外部可执行依赖

| 组件 | 位置 | 说明 |
|---|---|---|
| 后端 | `pack/bin/server.exe` | PyInstaller 生成的 FastAPI/Uvicorn 后端 |
| 边缘程序 | `pack/bin/edge.exe` | PyInstaller 生成的边缘代理 |
| 视频服务 | `pack/media/mediamtx.yml` | mediamtx YAML 配置 |
| video.exe | 主进程期望 `mediamtx.exe` | 由 `pack/media` 资源驱动 |

注意：主进程代码中读取的是 `PATH.join(RES, 'media', 'mediamtx.exe')`，即期望 `resources/media/mediamtx.exe` 存在。这与 `pack/media` 目录目前仅提供 YAML 配置形成潜在不一致——如果要真正视频流转，还需要把实际 `mediamtx.exe` 放入打包产物。

```mermaid
graph LR
    EMain["Electron 主进程<br/>desktop/main.cjs"] --> Web["Web 界面<br/>pack/web"]
    EMain --> Server["后端<br/>pack/bin/server.exe"]
    EMain --> Edge["边缘程序<br/>pack/bin/edge.exe"]
    EMain --> MediaConf["视频配置<br/>pack/media/mediamtx.yml"]
    Server --> UserData["用户数据<br/>data / rules"]
    Edge --> Rules["默认规则<br/>edge/rules/default_rules.json"]
```

图表来源  
- [desktop/main.cjs:1-37](../../../../desktop/main.cjs#L1-L37)  
- [desktop/main.cjs:115-152](../../../../desktop/main.cjs#L115-L152)

章节来源  
- [package.json:23-30](../../../../package.json#L23-L30)  
- [desktop/main.cjs:115-152](../../../../desktop/main.cjs#L115-L152)

## 常见问题与排障

### ESLint 或 esbuild 构建失败

**现象：** `npm run build` 或 `npm run build:js` 报错。

**排查步骤：**

1. 确认 Node.js 与 npm 环境可用。
2. 删除 `node_modules` 后重新执行 `npm install`。
3. 检查 `src/main.js` 的语法是否符合当前 Node/Electron/esbuild 组合。
4. 如果引入第三方模块缺失，确认该模块是否在 `dependencies` 或项目中可用。
5. GLB 构建失败时检查 `assets/greenhouse.glb` 是否存在且可读。

**常见原因：**

- 未安装开发依赖。
- Node.js 版本过高或过低导致 esbuild 不兼容。
- GLB 文件缺失或路径错误。
- 构建输出的 `app.js` 未正确放置。

### electron-builder 缺少依赖

**现象：** `npm run dist` 报 electron-builder 相关错误或无法定位 Electron。

**排查步骤：**

1. 安装依赖时确保 Node.js 网络连接正常。
2. 如网络受限，可使用镜像或离线包方式安装。
3. 验证 `package.json` 中 `devDependencies.electron` 与 `electronDist` 配置一致。
4. 若启用 npm 重建导致原生模块编译失败，当前配置已设置 `npmRebuild: false`，应避免再次启用重建。

**关键配置：**

- `directories.output` 为 `dist`。
- `directories.buildResources` 为 `build`。
- `windows.icon` 需要有效的 `build/icon.ico`。

章节来源  
- [package.json:24-46](../../../../package.json#L24-L46)

### NSIS 打包失败

**现象：** electron-builder 成功下载资源，但 NSIS 创建安装包时报错。

**常见原因：**

- NSIS 工具链未正确缓存。
- 图标路径 `build/icon.ico` 不存在。
- 临时目录权限不足。
- 磁盘空间不足。
- Windows 安全软件阻止了 installer 创建过程。

**解决建议：**

1. 以管理员身份运行终端或包管理器。
2. 清理构建缓存后重试。
3. 确认 `build/icon.ico` 存在。
4. 临时关闭杀毒软件后再打包。
5. 检查 `dist` 所在磁盘是否有足够空间。

章节来源  
- [package.json:51-64](../../../../package.json#L51-L64)

### 桌面端无法读取相对路径的 YAML

**现象：** 后端或边缘程序在打包后找不到 `server-config.yaml`、`edge-config.yaml` 或 `mediamtx.yml`。

**分析：**

主进程会把默认 YAML 文件和规则文件复制到用户数据目录，并使用用户目录路径传递给后端和边缘程序。这意味着程序应使用主进程提供的绝对路径读取配置，而不是依赖 `process.cwd()` 或相对路径。

| 问题 | 解决方案 |
|---|---|
| 后端使用相对路径读取服务器配置 | 改为使用 `P2_CONFIG` 传入的绝对路径 |
| 边缘程序读取当前目录下的配置文件 | 使用命令行参数或环境变量指定的路径 |
| mediamtx 无法读取配置 | 确保传递的是用户目录中的 `mediamtx.yml` |
| 用户目录不存在 | 主进程已通过 `ensureUserFiles` 递归创建目录 |

章节来源  
- [desktop/main.cjs:38-63](../../../../desktop/main.cjs#L38-L63)  
- [desktop/main.cjs:115-152](../../../../desktop/main.cjs#L115-L152)

### GLB base64 过大或缺失

**现象：** 三维场景加载缓慢、内存占用大，或者 GLB 缺失。

**原因分类：**

| 情况 | 原因 | 修复方案 |
|---|---|---|
| 控制台提示 GLB 很大 | base64 会使体积膨胀约三分之一 | 考虑拆分模型、减少面数或纹理大小 |
| `window.__GLB_B64` 不存在 | 未运行 `npm run build:glb` | 重新执行 GLB 构建 |
| GLB 文件本身缺失 | 构建脚本找不到模型文件 | 恢复 `assets/greenhouse.glb` |
| 发布后可见回退 fetch | 全局变量未注入 | 检查发布产物是否包含构建后的界面 |
| file:// 模式下 fetch 被拒绝 | 浏览器限制文件协议加载 | 使用 electron 主进程或构建后的资源 |

章节来源  
- [tools/embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)  
- [src/scene3d.js:128-189](../../../../src/scene3d.js#L128-L189)

### Windows 安全软件拦截

**现象：** 安装时提示不安全，或安装包被阻止运行。

**建议：**

1. 查看 Windows Defender 或企业安全软件的拦截记录。
2. 对安装包进行信任操作。
3. 如果是内部分发，可考虑签名安装包。
4. 在 CI 环境中排除特定目录的安全扫描。
5. 不要关闭整体安全策略仅为了运行一个临时包；优先排查构建环境和签名流程。

章节来源  
- [package.json:2-5](../../../../package.json#L2-L5)

## 部署最佳实践

1. **区分开发和发布资源。** `pack/web` 应保存构建后的界面静态资源，不应在发布时直接携带源码。
2. **每次发布前运行完整构建。** `npm run build` 和 `npm run pack:py` 是发布前的必要步骤。
3. **验证 dist2 结构。** 使用调试产物核对 `resources/web`、`resources/bin`、`resources/edge`、`resources/server`、`resources/media` 是否齐全。
4. **不要假设相对路径能跨平台稳定工作。** 应始终使用主进程提供的绝对路径或用户数据目录路径。
5. **保护敏感配置。** `ADMIN_TOKEN`、`GUEST_TOKEN`、后端端口和数据库路径在生产环境中应按需调整。
6. **保留用户数据。** 卸载时不清除应用数据的策略适合演示和轻量生产部署，但升级前应评估旧版 SQLite 数据兼容性。
7. **视频服务要配套 exe。** `pack/media` 当前只提供 YAML，如果业务依赖真实推流/拉流，需将 `mediamtx.exe` 加入打包流程。

## 结论

本项目采用清晰的阶段化构建流程：先由工具链生成 GLB 内联资源、ESBuild 前端和 PyInstaller 二进制品，再由 electron-builder 生成 Windows NSIS 安装包。`desktop/main.cjs` 是桌面的核心协调者，它根据运行环境选择资源路径、复制默认配置、管理子进程并保障用户体验。

理解该文档的关键在于区分三个视角：

- **源码视角**：`src`、`pack`、`tools`。
- **构建视角**：GLB、esbuild、PyInstaller、pack_stage。
- **发布视角**：electron-builder、extraResources、NSIS。

只要确保这三个视角的资源路径、文件和产物保持一致，就能稳定产出可用的桌面安装包，并在打包后正常加载 Web UI、后端、边缘程序与媒体服务。