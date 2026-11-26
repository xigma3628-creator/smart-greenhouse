# PWA 安装、离线壳与更新提示

<cite>
**本文件引用的文件列表**   
- [manifest.webmanifest](../../../../manifest.webmanifest)
- [sw.js](../../../../sw.js)
- [pwa.js](../../../../src/pwa.js)
- [index.html](../../../../index.html)
- [main.js](../../../../src/main.js)
- [package.json](../../../../package.json)
- [pack_stage.mjs](../../../../tools/pack_stage.mjs)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构概览](#项目结构概览)
3. [PWA 可安装行为：应用清单](#pwa-可安装行为应用清单)
4. [Service Worker 与离线壳](#service-worker-与离线壳)
5. [PWA 初始化、版本检测与更新 UI](#pwa-初始化版本检测与更新-ui)
6. [Electron 打包链与 sw.js 的位置关系](#electron-打包链与-swjs-的位置关系)
7. [关键 API 与事件](#关键-api-与事件)
8. [性能与缓存策略分析](#性能与缓存策略分析)
9. [部署与调试注意事项](#部署与调试注意事项)
10. [常见问题排查](#常见问题排查)
11. [总结](#总结)

## 引言

本项目是一个面向草莓大棚智能温室系统的演示型前端应用，既可在浏览器中以网页运行，也可通过 Electron 打包为桌面安装包。其 PWA 能力由三个层次组成：

- **应用清单层**：`manifest.webmanifest` 定义短名称、启动入口、图标集和 `standalone` 显示模式。
- **壳资源层**：`sw.js` 预缓存 `index.html`、样式、JS 包、Glb 数据和应用图标；网络异常时返回离线壳页面。
- **运行时控制层**：`src/pwa.js` 注册 Service Worker，监听 `beforeinstallprompt` 和 SW 生命周期事件，驱动“离线徽标”与“新版本可用”提示。

本文不逐行展示源码内容，而是聚焦配置如何决定可安装行为、SW 如何接管导航请求、Electron 打包产物中 web 资源的路径约定，以及出现离线白屏或无弹窗安装时的排障思路。

## 项目结构概览

与 PWA 离线能力直接相关的核心路径如下：

```mermaid
graph TB
    A["仓库根目录<br/>智能系统-演示"] --> B["manifest.webmanifest"]
    A --> C["index.html"]
    A --> D["sw.js"]
    A --> E["src/pwa.js"]
    A --> F["src/main.js"]
    A --> G["package.json"]
    A --> H["tools/pack_stage.mjs"]
    I["dist2/win-unpacked/resources/web"] --> J["web 最终运行位置"]
    K["pack/web"] --> L["预打包阶段输出"]
    G -.-> H
    H --> L
    G -.-> I
```

- `manifest.webmanifest`、`index.html`、`sw.js`、`src/pwa.js` 是浏览器端 PWA 的直接入口。
- `src/main.js` 引入 `initPwa`，使 PWA 功能随主界面加载。
- `package.json` 定义 electron-builder 的 `extraResources`，将 `pack/web` 放入安装包对应路径。
- `tools/pack_stage.mjs` 负责从仓库根复制 `sw.js`、`manifest.webmanifest`、`index.html`、`styles.css`、`app.js` 等到 `pack/web`。

**图表来源**

- [package.json:35-54](../../../../package.json#L35-L54)
- [pack_stage.mjs:8-20](../../../../tools/pack_stage.mjs#L8-L20)

**章节来源**

- [package.json:35-54](../../../../package.json#L35-L54)
- [pack_stage.mjs:1-20](../../../../tools/pack_stage.mjs#L1-L20)

## PWA 可安装行为：应用清单

### 短名称与应用名称

清单定义了完整应用名称 `草莓大棚 · 智能温室` 和较短的 `short_name` `草莓大棚`。短名称通常用于手机桌面图标下方显示、应用商店标签和安装对话框提示，避免过长导致无法显示。

### 启动地址与作用域

- `start_url` 为 `./?source=live`。这表示用户从桌面或主屏幕启动应用时，会携带查询参数 `source=live`。
- 运行时会在入口脚本中读取该参数，决定使用模拟引擎还是实时边缘引擎。也就是说，`start_url` 不仅影响应用启动入口，也参与决定默认运行模式。
- `scope` 为 `./`，限定 Service Worker 控制的 URL 范围；只有在该作用域内的请求才会被 SW 拦截。
- `id` 设为 `./`，用于给站点标记独立身份。浏览器在决定是否把不同站点视为相同应用时可能参考它。

### display: standalone

`display: "standalone"` 要求平台尽可能以沉浸式方式打开应用：隐藏浏览器地址栏、工具栏，更像原生应用或桌面快捷方式。这与普通网页 tab 中的浏览体验明显不同，也是“可安装后看起来像应用”的关键配置之一。

### 图标集合

清单中声明了三类图标：

| 用途 | 源路径 | 尺寸 | 用途说明 |
|---|---|---|---|
| 常规图标 192 | `assets/icons/icon-192.png` | 192×192 | 兼容旧平台或较小尺寸场景 |
| 常规图标 512 | `assets/icons/icon-512.png` | 512×512 | 高分辨率显示器、桌面或大尺寸卡片 |
| 可遮罩图标 512 | `assets/icons/icon-maskable-512.png` | 512×512 | `purpose: "maskable"`，允许平台用自身圆形/圆角蒙版裁剪 |

`index.html` 中还显式设置了 `<link rel="icon">` 和 Apple Touch Icon，用于非安装态页面的收藏夹图标、Tab 页签图和 iOS Safari 添加到主屏幕时的图标。

### 主题色与背景色

清单设置了深色背景色与主题色 `#0b1220`，并同步了 HTML 中 `meta[name="theme-color"]`。这对移动端状态栏颜色、新标签页背景和沉浸式体验都有影响。

**章节来源**

- [manifest.webmanifest:1-35](../../../../manifest.webmanifest#L1-L35)
- [index.html:6-14](../../../../index.html#L6-L14)
- [main.js:12-22](../../../../src/main.js#L12-L22)

## Service Worker 与离线壳

### 生命周期阶段

sw.js 明确实现了三个阶段：

| 阶段 | 行为 |
|---|---|
| `install` | 打开命名后的缓存空间，并通过 `cache.addAll` 预缓存 shell 资源列表 |
| `activate` | 清理旧命名前缀的缓存，然后调用 `clients.claim()` 让当前页立即受新的 SW 控制 |
| `fetch` | 根据请求类型、路径和查询字符串决定走在线网络还是本地缓存，并在导航失败时返回离线壳页面 |

版本号变量 `VERSION` 和缓存前缀 `PREFIX` 共同构成缓存键名。每次发布时更新 `VERSION`，激活阶段就能识别出旧缓存并删除，从而释放空间并强制刷新壳资源。

### 预缓存清单

预缓存资源包括：

- `./`
- `./index.html`
- `./styles.css`
- `./app.js`
- `./assets/glb_b64.js`
- `./manifest.webmanifest`
- `./assets/icons/icon-192.png`
- `./assets/icons/icon-512.png`
- `./assets/icons/icon-maskable-512.png`

注意：`sw.js` 预缓存的是相对路径。若实际部署路径发生变化，这些相对路径必须继续指向正确文件，否则 `install` 阶段就会失败，SW 不会成为控制器，也不会提供离线能力。

### fetch 策略

`fetch` 事件的处理逻辑大致如下：

```mermaid
flowchart TD
    Start["收到请求"] --> CheckMethod["是否为 GET"]
    CheckMethod -->|否| Ignore["忽略<br/>交给浏览器处理"]
    CheckMethod -->|是| OriginCheck["是否同源"]
    OriginCheck -->|否| Ignore
    OriginCheck -->|是| ApiCheck["是否匹配 /api/* 或 /ws"]
    ApiCheck -->|是| NetworkOnly["仅使用网络<br/>不清理缓存"]
    ApiCheck -->|否| IsNavigation["是否为页面导航请求"]
    IsNavigation -->|是| NavFetch["优先向网络获取 index.html"]
    NavFetch --> NavFallback{"网络失败？"}
    NavFallback -->|是| CacheShell["返回缓存中的 index.html"]
    NavFallback -->|否| ReturnOnline["返回在线页面"]
    IsNavigation -->|否| HasSearch["是否包含查询字符串"]
    HasSearch -->|是| Ignore
    HasSearch -->|否| IsShell["是否属于预缓存 Shell 路径"]
    IsShell -->|否| Ignore
    IsShell -->|是| CacheFirst["命中缓存即返回<br/>未命中则回退到网络"]
```

**图表来源**

- [sw.js:27-60](../../../../sw.js#L27-L60)

### 导航离线回退

对于 `navigate` 请求，SW 先尝试在线拉取 `index.html`；如果失败，再从缓存中取出之前成功缓存过的 `index.html`。这是防止离线状态下白屏的关键机制。它并不拦截 `/api` 或 `/ws`，因此遥测、告警和控制指令始终是网络直连，不会因缓存而错误返回离线数据。

### 手动跳过等待期

SW 监听 `message` 事件，支持两种消息格式：

- 原始字符串 `"SKIP_WAITING"`
- 对象 `{ type: 'SKIP_WAITING' }`

当客户端发送这类消息时，`self.skipWaiting()` 会立即触发新版本的 SW 生效，不必等待上一个实例关闭。

```mermaid
sequenceDiagram
    participant Client as "前端 pwa.js"
    participant SW as "Service Worker"
    participant Cache as "Caches API"

    Note over Client,SW: 安装阶段
    SW->>Cache: caches.open("gh-shell-版本号")
    SW->>Cache: cache.addAll(预缓存清单)

    Note over Client,SW: 激活阶段
    SW->>Cache: 遍历缓存并删除旧版本
    SW->>SW: clients.claim()

    Note over Client,SW: 更新触发
    Client->>SW: 发送 SKIP_WAITING
    SW-->>Client: skipWaiting() 执行
```

**图表来源**

- [sw.js:14-25](../../../../sw.js#L14-L25)

**章节来源**

- [sw.js:1-60](../../../../sw.js#L1-L60)

## PWA 初始化、版本检测与更新 UI

### 初始化入口

`src/main.js` 导入并依赖 `src/pwa.js`。HTML 底部只加载 `app.js`，因此浏览器实际执行的打包 JS 中会调用 PWA 初始化逻辑；`initPwa` 是所有 PWA 行为的入口函数。

### 离线徽标

`src/pwa.js` 通过 DOM 中 `pwa-offline-badge` 元素切换 `hidden` 类，根据 `navigator.onLine` 控制“离线”徽标的可见性：

- 进入页面时根据当前连接状态设置徽标。
- 监听 `online` 和 `offline` 事件，动态刷新徽章。
- `index.html` 中该元素已存在，但初始带有 `hidden`，配合 CSS 类实现视觉开关。

这意味着：**离线徽标是纯 UI 提示，并不自行创建 Service Worker 或提供离线资源。** 真正能缓存页面并使页面离线的仍然是 `sw.js`。

### Service Worker 注册

PWA 模块执行以下职责：

1. 检查是否支持 Service Worker。
2. 检查当前协议是否为 `http:` 或 `https:`。
3. 调用 `navigator.serviceWorker.register('./sw.js', { scope: './', updateViaCache: 'none' })`。
4. 注册成功后将 `registration` 挂在 `window.__pwa` 上，便于其他地方访问。
5. 监听 `updatefound` 事件；当发现正在安装的 SW 且状态变为 `installed` 且已有控制器时，显示“新版本可用”提示。

### 用户刷新策略

“新版本可用”弹窗带一个刷新按钮。点击后会：

- 如果当前 SW 有一个 `waiting` 实例，则向其发送 `{ type: 'SKIP_WAITING' }`。
- 如果尚无等待实例，则执行页面重定向刷新。
- 同时监听 `controllerchange`，当控制器变更且用户已触发刷新流程时再次刷新，确保切换到新版 SW 控制下的页面。

### beforeinstallprompt 与 Prompt

需要特别注意：当前 `src/pwa.js` 中并没有监听 `beforeinstallprompt` 事件，也没有保存 `event.preventDefault()` 之后的 `PromptEvent`。因此，即使 Manifest 满足条件、浏览器判定应用可安装，**代码本身并未直接调用 `prompt()`**。

可安装提示的最终弹出方式取决于浏览器或打包环境：

- 某些 Chromium 内核环境仍可能基于 Manifest 自动弹出安装条。
- 更多现代浏览器需要先由用户显式手势触发，或由 Electron 侧自定义安装入口。
- 文档中不应假设 `prompt()` 一定会被调用；应明确将“Manifest 可满足条件”和“代码调用了 prompt”区分开。

**章节来源**

- [pwa.js:1-52](../../../../src/pwa.js#L1-L52)
- [index.html:14-34](../../../../index.html#L14-L34)
- [index.html:131-139](../../../../index.html#L131-L139)
- [main.js:1-9](../../../../src/main.js#L1-L9)

## Electron 打包链与 sw.js 的位置关系

### 构建产物路径

`package.json` 中使用 electron-builder，关键配置如下：

- 输出目录为 `dist`。
- 应用名为 `智能温室`。
- `extraResources` 将 `pack/web` 复制到安装目录下的 `web`。
- `nsis` 目标生成 Windows NSIS 安装包。

实际查看到的安装包解压产物位于：

- `智能系统-演示/dist2/win-unpacked/resources/web/`

其中包括 `index.html`、`manifest.webmanifest`、`styles.css`、`sw.js` 及若干子目录。这说明 electron-builder 的 `extraResources` 把静态资源放到了 Electron 资源的 `resources/web` 下。

### pack 与 dist2 的关系

| 阶段 | 输入 | 动作 | 输出 |
|---|---|---|---|
| 预打包阶段 | 仓库根文件的 `index.html`、`styles.css`、`app.js`、`manifest.webmanifest`、`sw.js`、`assets/...` | 复制到 `pack/web` | `smart system-demo/pack/web/**` |
| Electron 打包 | `pack/web` | 作为额外资源注入安装包 | `dist*/win-unpacked/resources/web/**` |
| 运行时访问 | Electron 内嵌 Web 服务器或渲染进程 URL | 按实际 `file://` 或内置 URL 访问 `web` 路径 | `sw.js`、`manifest.webmanifest` 等 |

`tools/pack_stage.mjs` 中拷贝了仓库根下的 `sw.js` 到 `pack/web/sw.js`；随后 electron-builder 再把 `pack/web` 放到安装包 `resources/web` 目录。因此，**仓库中的 `sw.js` 是单一源码，而不是有两个互不相关的版本。**

```mermaid
flowchart LR
    RootSw["仓库 sw.js"] --> Stage["pack_stage.mjs"]
    RootHtml["仓库 index.html"] --> Stage
    RootCss["仓库 styles.css"] --> Stage
    RootManifest["仓库 manifest.webmanifest"] --> Stage
    Stage --> PackWeb["pack/web"]
    PackageJson["package.json<br/>extraResources"] --> Builder["electron-builder"]
    PackWeb --> Builder
    Builder --> Dist["dist*/win-unpacked/resources/web"]
```

**图表来源**

- [package.json:42-54](../../../../package.json#L42-L54)
- [pack_stage.mjs:13-20](../../../../tools/pack_stage.mjs#L13-L20)

### 为什么 sw.js 仍然使用相对路径

因为 SW 是在打包后的 `web` 目录下注册的。`src/pwa.js` 调用 `register('./sw.js', { scope: './' })`，SW 的 fetch 中也主要使用相对路径。只要 Electron 中页面的根路径指向 `resources/web`，那么相对路径就能继续解析到正确的资源。

如果开发者改为将 `sw.js` 放在其他目录，或者修改 `scope`、`register()` 参数，就必须同步调整：

- `sw.js` 中的相对路径
- `manifest.webmanifest` 中 icon 的相对路径
- `index.html` 中 `<link rel="manifest">` 的路径
- 构建脚本的打包输出路径

**章节来源**

- [package.json:42-64](../../../../package.json#L42-L64)
- [pack_stage.mjs:8-20](../../../../tools/pack_stage.mjs#L8-L20)

## 关键 API 与事件

本节整理本项目实际使用的浏览器与 Service Worker API，以及 PWA 语义：

| API / 事件 | 所在位置 | 作用 |
|---|---|---|
| `navigator.serviceWorker.register(url, options)` | `src/pwa.js` | 注册 SW，指定 scope 与缓存更新策略 |
| `beforeinstallprompt` | 未在源码中出现 | 常见安装钩子；当前代码没有监听，不应误以为已实现自定义安装按钮 |
| `ServiceWorkerRegistration.updatefound` | `src/pwa.js` | 发现新的 SW 安装流 |
| `ServiceWorker.installing.statechange` | `src/pwa.js` | 检测到新 SW 已进入 `installed` 状态 |
| `ServiceWorker.controllerchange` | `src/pwa.js` | 控制器变更后决定是否二次刷新 |
| `ServiceWorkerMessageEvent.data` | `sw.js` | 接收 `SKIP_WAITING` |
| `self.skipWaiting()` | `sw.js` | 提前激活等待中的新 SW |
| `Cache.match()` | `sw.js` | 离线回退或资源缓存匹配 |
| `cache.addAll()` | `sw.js` | 预缓存 Shell 资源 |
| `caches.keys()` + `caches.delete()` | `sw.js` | 清理旧缓存 |
| `document.getElementById('pwa-offline-badge')` | `src/pwa.js` | 控制离线徽标显示 |
| `document.getElementById('pwa-update-toast')` | `src/pwa.js` | 控制更新提示浮层 |
| `<link rel="manifest">` | `index.html` | 关联应用清单 |
| `manifest.start_url` | `manifest.webmanifest` | 定义启动入口，附带 `source=live` |
| `manifest.display` | `manifest.webmanifest` | 控制应用显示模式 |
| `manifest.icons` | `manifest.webmanifest` | 定义可安装图标 |

关于“自定义事件如 `updateNeeded`、`newVersionAvailable`”：当前代码没有使用 `CustomEvent` 发射这些名字。PWA 更新提示是通过 DOM 类切换（`classList.remove('hidden')`）完成，而不是向全局派发统一自定义事件。外部业务如果需要统一订阅更新，应在现有基础上扩展，但不要声称仓库已经实现了这些事件。

**章节来源**

- [pwa.js:1-52](../../../../src/pwa.js#L1-L52)
- [sw.js:1-60](../../../../sw.js#L1-L60)
- [index.html:6-14](../../../../index.html#L6-L14)
- [manifest.webmanifest:1-35](../../../../manifest.webmanifest#L1-L35)

## 性能与缓存策略分析

### 缓存分层设计

项目的离线策略采用较清晰的二分法：

1. **导航请求**：始终尝试在线获取 `index.html`；失败才回退到离线缓存。这保证离线时可看到壳页面，而在线时总是最新页面。
2. **静态资源请求**：对无查询字符串且属于预缓存清单的资源，优先命中缓存；不存在则拉取网络并写入缓存。
3. **API 与实时通道**：`/api/*` 和 `/ws` 完全绕过缓存，保持网络实时性。

这种设计的优点是：

- 离线场景下 UI 壳可用。
- 实时数据不会被错误缓存。
- 预缓存文件可以复用缓存，减少重复下载。

### 潜在风险点

- `app.js`、`styles.css`、`glb_b64.js` 等静态资源都没有哈希文件名，只依赖 SW 预缓存机制。若构建系统没有正确更新 `sw.js` 对应的缓存键，可能出现新旧资源混用。
- `index.html` 会被频繁拉取，因为它既是导航入口，又是 Shell 缓存对象。这降低了 HTML 自身的强缓存收益，但也避免了长期 stale。
- 清单中的 `manifest.webmanifest` 也被加入预缓存；这是合理做法，可减少首次安装时清单下载的不确定性。
- SW 的 `VERSION` 是硬编码字符串。每次发版必须修改它，才能触发旧缓存清理和新 install。

**章节来源**

- [sw.js:1-26](../../../../sw.js#L1-L26)
- [sw.js:27-60](../../../../sw.js#L27-L60)

## 部署与调试注意事项

### HTTP 与 HTTPS

`src/pwa.js` 仅允许 `http:` 或 `https:` 协议注册 Service Worker。因此：

- 本机开发可使用本地 http server。
- 如果使用 `file://` 直接双击打开 HTML，PWA 功能不会启用。
- HTTPS 不是必须的，但生产部署通常需要 HTTPS 以保障网络数据和安装安全。

### CORS 与跨域资源

`sw.js` 在 fetch 处理器中对非同源请求直接忽略，所以该 SW 只能控制自身 origin 下的资源。部署时应确保：

- 静态资源与主页面同域。
- 如需跨域加载字体或其他资源，应由后端返回合适的 CORS 响应头，而不是依赖 SW 做代理。
- Electron 打包后资源路径变化不会影响同域规则，前提是渲染进程加载的是 `resources/web` 下的资源。

### Vite 或 esbuild 构建路径

项目当前使用 esbuild 构建主 JS：

- 脚本输出为 `app.js`。
- `index.html` 引用 `app.js`。
- `tools/pack_stage.mjs` 也会将 `app.js` 拷贝到 `pack/web/app.js`。

因此，若未来改用 Vite 或调整输出文件名，需要至少同步更新：

1. `package.json` 构建脚本的输出路径。
2. `index.html` 中对 JS 的引用。
3. `tools/pack_stage.mjs` 要拷贝的文件列表。
4. `sw.js` 预缓存清单中对应的静态资源路径。

### 浏览器调试位置

在 Chrome、Edge 等 Chromium 内核浏览器中，可使用以下调试位置：

- **Application → Manifest**：查看 `name`、`short_name`、`start_url`、`display`、`icons`、`scope` 是否正确解析。
- **Application → Service Workers**：查看 `./sw.js` 是否处于 activated、registered 或 failed 状态。
- **Application → Storage → Cache Storage**：查看 `gh-shell-版本号` 缓存中是否已包含 shell 资源。
- **Network 面板**：观察 `index.html` 是否被 SW 截获，API 和 WS 是否仍走网络。
- **Console 面板**：查看 `Service worker registration failed` 警告及具体的注册错误。

### Electron 调试位置

Electron 应用的 DevTools 同样遵循浏览器机制：打开开发者工具后，在 Application 面板下操作 Manifest 和 Service Workers。需注意 Electron 渲染进程 URL 是否确实映射到 `resources/web`。

### Service Worker 更新时机

默认情况下，SW 更新只在后台比较脚本字节差异；如果 `sw.js` 文件内容变化，浏览器会在下次页面打开时重新安装。项目中通过 `SKIP_WAITING` 主动跳过等待期，可实现用户点击“刷新”后立即换核。

**章节来源**

- [pwa.js:22-52](../../../../src/pwa.js#L22-L52)
- [sw.js:27-60](../../../../sw.js#L27-L60)
- [package.json:10-21](../../../../package.json#L10-L21)

## 常见问题排查

### 问题一：没有安装提示

**现象**

清单看起来完整，但浏览器没有弹出安装选项。

**原因分析**

当前 `src/pwa.js` 中没有监听 `beforeinstallprompt` 并调用 `event.prompt()`。因此不能确认安装行为完全由应用代码控制，可能依赖浏览器默认安装引导或 Electron 自定义安装流程。

**排查步骤**

1. 打开浏览器 Application → Manifest，确认：
   - `short_name` 存在且不超长。
   - `display` 为 `standalone`。
   - `start_url` 解析正常。
   - 至少有一个 `type: image/png` 的图标可加载。
2. 确认 Manifest 通过 `<link rel="manifest">` 被引入，且路径正确。
3. 确认页面不在 `file://` 协议下。
4. 不要在开发模式下屏蔽平台安装提示；部分测试脚本可能会调用 `beforeinstallprompt.preventDefault()`。
5. 若需要自定义按钮触发安装，应在 PWA 模块中添加 `beforeinstallprompt` 监听，保存 `PromptEvent`，并在用户点击按钮时调用 `prompt()`。

**章节来源**

- [manifest.webmanifest:1-35](../../../../manifest.webmanifest#L1-L35)
- [index.html:6-14](../../../../index.html#L6-L14)
- [pwa.js:20-52](../../../../src/pwa.js#L20-L52)

### 问题二：Service Worker 无法注册

**现象**

控制台报错，Application 面板中 SW 为红色或未显示。

**原因分析**

可能的原因是协议不符、Scope 不正确、`sw.js` 返回非 200，或其作用域无法覆盖主页面。

**排查步骤**

1. 检查当前协议是否为 `http:` 或 `https:`。
2. 检查 `src/pwa.js` 中注册路径是否为 `./sw.js`。
3. 检查 `sw.js` 实际可达，并返回 `text/javascript`。
4. 确认 `scope: './'` 与页面 URL 的同源关系。
5. 清除 Application → Service Workers 中的历史状态后重试。
6. 若是 Electron 内部路径，确认渲染 URL 是否指向 `resources/web`。
7. 查看 Console 中的 `Service worker registration failed` 具体错误信息。

**章节来源**

- [pwa.js:22-52](../../../../src/pwa.js#L22-L52)
- [sw.js:1-60](../../../../sw.js#L1-L60)

### 问题三：离线页面白屏

**现象**

断网后页面空白，只显示少量 HTML 骨架，没有图标、样式或 JS。

**原因分析**

可能是：

- SW 未激活，离线后没有可用的缓存页面。
- `sw.js` 预缓存资源不可达，导致 `install` 失败。
- 部署后相对路径变化，使得 `index.html`、`app.js`、`styles.css` 找不到。
- 清单中的图标路径不可达，但这通常不会导致白屏，只会影响图标或安装行为。
- SW 虽然安装了，但没有 `activate` 成功或被上一个实例接管。

**排查步骤**

1. 在线时清空 Service Worker 并 Reload on Navigation，再打开一次页面，确认 SW 进入 activated。
2. 打开 Cache Storage，确认 `gh-shell-版本号` 中存在 `index.html`。
3. 断开网络，手动刷新，看是否能返回缓存的 `index.html`。
4. 如果是 Electron 安装后出现，确认 `resources/web/sw.js` 和 `resources/web/index.html` 都存在。
5. 检查构建产物中 `app.js`、`styles.css`、`assets/icons/*.png` 是否存在。
6. 如果缓存为空，检查 `sw.js` 相对路径是否与实际部署路径一致。

**章节来源**

- [sw.js:12-20](../../../../sw.js#L12-L20)
- [sw.js:43-60](../../../../sw.js#L43-L60)

### 问题四：更新不生效

**现象**

改动了 `sw.js`，但 SW 没有更新，页面仍使用旧壳。

**原因分析**

Chrome/Edge 更新 SW 的前提是 `sw.js` 文件本身的内容发生变化。如果只改 JS bundle 但没改 `sw.js`，浏览器可能认为服务 worker 没有变更。另外，如果等待中的 SW 未被 `skipWaiting()`，旧实例会继续持有控制权。

**排查步骤**

1. 临时修改 `sw.js` 中注释或版本号，使文件字节变化。
2. 在 Application → Service Workers 中点击 Update，或重新打开页面。
3. 如果看到 waiting 状态的 SW，在前端触发 `SKIP_WAITING`。
4. 确认 `src/pwa.js` 中 “新版本可用” 提示可以出现。
5. 用户点击刷新后检查页面是否重新拉起新控制器。

**章节来源**

- [pwa.js:11-52](../../../../src/pwa.js#L11-L52)
- [sw.js:20-24](../../../../sw.js#L20-L24)

### 问题五：Electron 打包后 sw.js 路径错误

**现象**

浏览器直接访问正常，但安装或部署后 SW 报 404、注册失败，或离线壳缺失。

**原因分析**

最常见的原因是构建路径或 electron-builder 的 extraResources 配置不一致：

- `pack_stage.mjs` 把仓库根文件的 `sw.js`、`index.html` 等拷贝到 `pack/web`。
- `package.json` 再把 `pack/web` 打入安装包 `web` 目录。
- 如果某一步改了相对路径、文件名或目录结构，就容易出现运行时路径错乱。

**排查步骤**

1. 确认 `dist*/win-unpacked/resources/web/sw.js` 存在。
2. 确认 `dist*/win-unpacked/resources/web/index.html`、`styles.css`、`app.js` 存在。
3. 检查 electron-builder 的 `extraResources` 是否仍在 `package.json` 中配置。
4. 检查 `tools/pack_stage.mjs` 是否还在复制 `sw.js` 和其他所需文件。
5. 打开 Electron DevTools 的 Application → Service Workers，查看注册 URL 是否与预期路径一致。
6. 如路径需要迁移，务必同步修改：
   - `src/pwa.js` 中的 register URL
   - `sw.js` 中的相对路径
   - `manifest.webmanifest` 中的资源路径
   - `index.html` 中的 manifest 和静态资源引用
   - `tools/pack_stage.mjs` 的拷贝清单

**章节来源**

- [package.json:42-54](../../../../package.json#L42-L54)
- [pack_stage.mjs:13-20](../../../../tools/pack_stage.mjs#L13-L20)
- [pwa.js:22-52](../../../../src/pwa.js#L22-L52)

## 总结

本项目的 PWA 能力可以概括为：

- **清单**决定“能不能安装”“怎么显示”“用什么图标”。`standalone`、`start_url=./?source=live` 和三档图标共同支持沉浸式体验和桌面图标展示。
- **Service Worker** 提供预缓存、导航离线回退和静默更新能力。其 fetch 策略刻意把实时数据排除在缓存之外，避免把在线接口误当成离线资源。
- **PWA 运行时模块** 负责离线徽标、SW 注册、版本检测和“新版本可用” UI；但它目前没有直接拦截 `beforeinstallprompt`，也不抛出所谓 `updateNeeded`、`newVersionAvailable` 自定义事件。
- **Electron 打包链** 将仓库根的前端资源通过打包脚本复制到 `pack/web`，再由 electron-builder 放进安装包 `resources/web`。`sw.js` 只有一个源码位置，后续产物都是它的副本。

后续改进建议可按优先级分为三类：

1. **高优先级**：若需要自定义安装入口，应补充 `beforeinstallprompt` 与 `prompt()` 调用；统一更新事件模型时，也应对外暴露稳定的事件契约。
2. **中优先级**：把 `VERSION` 改为自动生成，并在 SW 更新时增加更明确的用户反馈。
3. **低优先级**：为静态资源加入内容哈希文件名，结合缓存淘汰策略降低 stale 风险。