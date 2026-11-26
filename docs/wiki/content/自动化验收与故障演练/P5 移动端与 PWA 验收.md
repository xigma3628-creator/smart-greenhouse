# P5 移动端与 PWA 验收

<cite>
**本文引用的文件**   
- [p5_check.py](../../../../tools/p5_check.py)
- [p5_browser_check.cjs](../../../../tools/p5_browser_check.cjs)
- [sw.js](../../../../sw.js)
- [manifest.webmanifest](../../../../manifest.webmanifest)
- [index.html](../../../../index.html)
- [styles.css](../../../../styles.css)
- [nginx.conf](../../../../deploy/nginx.conf)
- [server.Dockerfile](../../../../deploy/server.Dockerfile)
- [pwa.js](../../../../src/pwa.js)
- [package.json](../../../../package.json)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细断言说明](#详细断言说明)
6. [浏览器启动与控制流](#浏览器启动与控制流)
7. [依赖与部署关系](#依赖与部署关系)
8. [性能特征](#性能特征)
9. [故障排查指南](#故障排查指南)
10. [结论](#结论)

## 引言
本专项文档聚焦 `tools/p5_check.py`，它是 P5 阶段用于验证“移动端可安装外壳、离线回退、更新提示与多宽度渲染”的自动化验收脚本。该脚本无需启动真实后端：它先在本机构建一个最小静态站点，用 Python `SimpleHTTPRequestServer` 暴露 `Service-Worker-Allowed` 响应头；同时将 `/api/video/streams` 硬编码为四路 `offline= False` 的视频流，其余 `/api` 与 `/ws` 返回 503，从而在无后端环境下完成 PWA 可安装性校验。随后通过 Node 子进程执行 `tools/p5_browser_check.cjs`，由 CDP 驱动 Chrome/Edge 完成安装、离线、更新及三宽度测试，并把结果以 JSON 输出给 Python 脚本判定 PASS/FAIL/SKIP。

## 项目结构
P5 验收相关代码按职责拆分为主控脚本与浏览器辅助脚本：

```mermaid
graph TB
    p5_py["tools/p5_check.py<br/>主验收脚本"] --> site["本地静态站点<br/>python http.server"]
    p5_py --> node_proc["Node 子进程<br/>tools/p5_browser_check.cjs"]
    node_proc --> chrome["Chrome / Edge<br/>Headless + CDP"]
    site --> html["index.html"]
    site --> manifest["manifest.webmanifest"]
    site --> sw["sw.js"]
    site --> css["styles.css"]
    site --> js["app.js"]
    node_proc --> json["阶段包/证据-P5<br/>P5-browser-result.json"]
```

**图示来源**
- [p5_check.py:28-60](../../../../tools/p5_check.py#L28-L60)
- [p5_check.py:85-152](../../../../tools/p5_check.py#L85-L152)
- [p5_browser_check.cjs:1-20](../../../../tools/p5_browser_check.cjs#L1-L20)

**章节来源**
- [p5_check.py:1-60](../../../../tools/p5_check.py#L1-L60)
- [p5_browser_check.cjs:1-20](../../../../tools/p5_browser_check.cjs#L1-L20)
- [package.json:5-11](../../../../package.json#L5-L11)

## 核心组件
| 组件 | 职责 | 关键行为 |
|---|---|---|
| `tools/p5_check.py` | 编排验收流程、启动 HTTP 服务器、调用浏览器脚本、解析并判定结果 | 构建壳资源、检查 manifest/图标/sW/HTML/部署模板、运行 A1–A4、后续可选 A5/A6 |
| `tools/p5_browser_check.cjs` | 启动 Chrome/Edge、连接 CDP、模拟安装/离线/更新/设备尺寸 | 输出 `P5_BROWSER_RESULT` JSON，写入证据目录 |
| `sw.js` | Service Worker 预缓存与应用壳逻辑 | 固定 `p5-v1` 版本、缓存壳、`/api` 旁路、`navigate` 离线 fallback、`SKIP_WAITING` |
| `manifest.webmanifest` | Web App Manifest，定义 `standalone` 应用壳 | `display=standalone`、`start_url=./?source=live`、192/512 图标 |
| `index.html` | 外壳首页、清单链接、离线徽标、更新提示元素 | 引用 `rel="manifest"`、`id="pwa-offline-badge"`、`id="pwa-update-toast"` |
| `src/pwa.js` | 前端 PWA 注册、在线状态、更新提示与刷新流程 | 监听 online/offline、显示 toast、向 waiting SW 发送 `SKIP_WAITING` |
| `deploy/nginx.conf` | Nginx 分发静态站点与 API/WS 代理 | 精确配置 `/sw.js`、`/manifest.webmanifest` 类型与 no-cache |
| `deploy/server.Dockerfile` | Docker 镜像复制 PWA 文件到 web 目标 | 至少两处拷贝 `manifest.webmanifest` 与 `sw.js` |

**章节来源**
- [p5_check.py:61-170](../../../../tools/p5_check.py#L61-L170)
- [p5_browser_check.cjs:200-351](../../../../tools/p5_browser_check.cjs#L200-L351)
- [sw.js:1-60](../../../../sw.js#L1-L60)
- [manifest.webmanifest:1-35](../../../../manifest.webmanifest#L1-L35)
- [index.html:1-30](../../../../index.html#L1-L30)
- [index.html:120-139](../../../../index.html#L120-L139)
- [pwa.js:1-52](../../../../src/pwa.js#L1-L52)
- [nginx.conf:40-72](../../../../deploy/nginx.conf#L40-L72)
- [server.Dockerfile:26-31](../../../../deploy/server.Dockerfile#L26-L31)

## 架构总览
下图展示验收主控脚本如何协调静态站点、浏览器与结果收集：

```mermaid
sequenceDiagram
    participant Py as "p5_check.py"
    participant HTTP as "SimpleHTTP Server"
    participant Node as "p5_browser_check.cjs"
    participant Browser as "Chrome/Edge"
    participant SW as "service worker"

    Py->>Py: "prepare_site() / start_static()"
    Note over Py,HTTP: "提供 shell 资源 + Service-Worker-Allowed"
    Py->>Node: "subprocess.Popen(... tools/p5_browser_check.cjs)"
    Node->>Browser: "spawn headless with --remote-debugging-port"
    Browser->>Node: "CDP WebSocket"
    Node->>HTTP: "GET / ?pwa-test=1"
    HTTP-->>Node: "200 index.html"
    Node->>SW: "注册 ./sw.js"
    SW-->>Node: "controller 就绪"
    Node->>HTTP: "强制离线导航"
    HTTP-->>Node: "503 或离线回退"
    Node->>Node: "截图+JSON 汇总"
    Node-->>Py: "P5_BROWSER_RESULT JSON（标准输出）"
```

**图示来源**
- [p5_check.py:108-170](../../../../tools/p5_check.py#L108-L170)
- [p5_browser_check.cjs:120-170](../../../../tools/p5_browser_check.cjs#L120-L170)
- [p5_browser_check.cjs:200-351](../../../../tools/p5_browser_check.cjs#L200-L351)

**章节来源**
- [p5_check.py:85-170](../../../../tools/p5_check.py#L85-L170)
- [p5_browser_check.cjs:100-170](../../../../tools/p5_browser_check.cjs#L100-L170)

## 详细断言说明

### T1：Manifest 可安装基线
脚本读取根目录 `manifest.webmanifest`，要求：
- `display` 为 `standalone`；
- `start_url` 包含 `source=live`；
- 至少存在名称字段；
- 同时验证图标实际像素尺寸中包含 `192×192` 与 `512×512`。

如果 `manifest.display` 不是 `standalone` 或 `start_url` 不含 `source=live`，T1 直接 FAIL。若缺少任一尺寸，也会归入 FAIL，但 T2 单独报告具体尺寸集。

**章节来源**
- [p5_check.py:134-151](../../../../tools/p5_check.py#L134-L151)
- [manifest.webmanifest:1-35](../../../../manifest.webmanifest#L1-L35)

### T2：图标尺寸断言
断言使用 PIL 打开 `icons.src` 对应的 PNG 文件，提取图像宽高，不只看字符串 `sizes`。只要其中一条尺寸为 `(192, 192)` 且另一条为 `(512, 512)` 即可通过；若有更多图标也会被记录在 detail 中。

**章节来源**
- [p5_check.py:134-151](../../../../tools/p5_check.py#L134-L151)

### T3：Service Worker 预缓存、版本、API 旁路
T3 对根级 `sw.js` 做字符串级检查，必须满足：
- 已声明四个预缓存项：`./index.html`、`./styles.css`、`./app.js`、`./assets/glb_b64.js`；
- 包含 `/api/` 旁路；
- 处理 `request.mode === 'navigate'`；
- 包含 `SKIP_WAITING` 消息处理。

此外还检查版本标记，判断是否包含 `p5-v1`，并把 version、precache、bypass 情况写入 detail。

**章节来源**
- [p5_check.py:152-160](../../../../tools/p5_check.py#L152-L160)
- [sw.js:1-60](../../../../sw.js#L1-L60)

### T3b：壳体积上限
脚本把 `SHELL_FILES` 复制到临时站点后累加文件大小，上限 `SHELL_LIMIT = 6 × 1024 × 1024` 字节，即约 6MB。超过则 FAIL。该集合包含 `app.js`、`glb_b64.js` 等运行时产物与三个 icon。

**章节来源**
- [p5_check.py:28-60](../../../../tools/p5_check.py#L28-L60)
- [p5_check.py:118-133](../../../../tools/p5_check.py#L118-L133)

### T3d：Dockerfile 与 Nginx 模板
脚本分别读取两个部署模板，要求：
- `server.Dockerfile` 中出现 `manifest.webmanifest` 至少两次，出现 `sw.js` 至少两次；
- `nginx.conf` 中存在 `location = /sw.js`；
- `nginx.conf` 存在 `application/manifest+json` MIME；
- `nginx.conf` 使用 `Cache-Control "no-cache"`，保证清单与 SW 不被强缓存。

注意：此处仅统计文本中出现次数，并不等价于确认所有构建路径都正确；但它覆盖 Dockerfile 中 server/web 两个目标以及 Nginx 的两处 location。

**章节来源**
- [p5_check.py:161-170](../../../../tools/p5_check.py#L161-L170)
- [server.Dockerfile:26-31](../../../../deploy/server.Dockerfile#L26-L31)
- [server.Dockerfile:60-65](../../../../deploy/server.Dockerfile#L60-L65)
- [nginx.conf:40-72](../../../../deploy/nginx.conf#L40-L72)

### T4/T5：页面接线
脚本直接读取 `index.html`，断言存在：
- `rel="manifest"`；
- `id="pwa-offline-badge"`；
- `id="pwa-update-toast"`；
- `name="theme-color"`；
- `apple-touch-icon`。

这些是 Shell、离线状态与 PWA 视觉体验的最小 HTML 契约。

**章节来源**
- [p5_check.py:161-168](../../../../tools/p5_check.py#L161-L168)
- [index.html:1-30](../../../../index.html#L1-L30)
- [index.html:120-139](../../../../index.html#L120-L139)

### A1：可安装（浏览器侧）
Python 不再自己调用 Chrome installability API，而是交给 Node 脚本。浏览器侧会调用 CDP 的 `Page.getAppManifest`、`Page.getInstallabilityErrors`、`Page.getAppId`，并结合运行时对象判断：
- 是否存在 installability errors 或 manifest errors；
- `display` 是否为 `standalone`；
- `start_url` 是否含 `source=live`；
- 图标 sizes 是否包含 `192x192` 与 `512x512`；
- `window.__pwaTest.bip` 是否触发了 beforeinstallprompt；
- `navigator.serviceWorker.controller.scriptURL` 是否以 `/sw.js` 结尾；
- `manifestHref` 是否存在。

全部满足才 PASS。

**章节来源**
- [p5_check.py:201-231](../../../../tools/p5_check.py#L201-L231)
- [p5_browser_check.cjs:170-260](../../../../tools/p5_browser_check.cjs#L170-L260)

### A2：离线壳
脚本通过 CDP 设置 `Network.emulateNetworkConditions({ offline: true })` 后再次加载站点，并校验：
- `pwa-offline-badge` 可见；
- `navigator.onLine` 为假；
- 场景 Canvas 存在且有宽度；
- 当前页面有 service worker controller；
- 网络请求 `/api/overview` 失败；
- 缓存名中没有 `/api/` 内容；
- 没有匹配到 `/api/overview`。

这是为了确保离线模式只复用壳资源，不走 API 缓存。

**章节来源**
- [p5_check.py:232-248](../../../../tools/p5_check.py#L232-L248)
- [p5_browser_check.cjs:240-290](../../../../tools/p5_browser_check.cjs#L240-L290)
- [sw.js:35-60](../../../../sw.js#L35-L60)

### A2b：带 source=live 的离线回退
脚本继续访问 `/?source=live&pwa-test=1&offline=1`，并要求离线徽标仍可见且壳场景存在，验证 start_url 携带 live 参数时离线回退仍能渲染基本壳体。

**章节来源**
- [p5_check.py:249-256](../../../../tools/p5_check.py#L249-L256)
- [p5_browser_check.cjs:290-300](../../../../tools/p5_browser_check.cjs#L290-L300)

### A3：新版本提示与刷新
浏览器侧先把 `sw.js` 中的 `p5-v1` 替换为 `p5-v2`，触发 `update()`，等待更新 toast 显示；然后点击更新按钮，等待页面重新 loaded，并且缓存集合中出现 `gh-shell-p5-v2`。脚本最终要求：
- toast visible 且 ready；
- after 包含新缓存名；
- reloaded 控制器地址仍以 `/sw.js` 结尾；
- 刷新后 update toast 隐藏。

**章节来源**
- [p5_check.py:257-278](../../../../tools/p5_check.py#L257-L278)
- [p5_browser_check.cjs:300-340](../../../../tools/p5_browser_check.cjs#L300-L340)
- [sw.js:1-12](../../../../sw.js#L1-L12)
- [pwa.js:12-45](../../../../src/pwa.js#L12-L45)

### A4：三宽度回归
脚本切换三种设备维度：
- 手机：`390×844`；
- 小屏平板：`360×800`；
- 桌面平板：`768×1024`。

对每个布局，评估 DOM 节点，要求：
- 无横向滚动溢出；
- 无过小点击目标；
- 至少两个标签页目标；
- 至少七个开关目标。

视频模式 A4b 在此基础上额外验证视频瓦片数量为 4。

**章节来源**
- [p5_check.py:279-315](../../../../tools/p5_check.py#L279-L315)
- [p5_browser_check.cjs:340-351](../../../../tools/p5_browser_check.cjs#L340-L351)

## 浏览器启动与控制流

### Chrome/Edge 查找逻辑
`chrome_path()` 依次尝试：
1. 环境变量 `CHROME_PATH`；
2. Windows Chrome 默认路径 `C:\Program Files\Google\Chrome\Application\chrome.exe`；
3. Windows Edge 默认路径 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`。

如果找不到任何可执行文件，浏览器入口直接返回 FAIL 并注明“未找到 Chrome/Edge”。

如果找到浏览器，脚本会把实际路径写回 `CHROME_PATH`，并分配随机端口注入 `P5_CDP_PORT`，然后通过 `node tools/p5_browser_check.cjs base evidence site_dir` 启动 Node 子进程。

**章节来源**
- [p5_check.py:44-56](../../../../tools/p5_check.py#L44-L56)
- [p5_check.py:108-145](../../../../tools/p5_check.py#L108-L145)

### CDP 端口分配
Python 使用 socket bind `(127.0.0.1, 0)` 获取可用端口，然后传给 Node。Node 侧通过 `process.env.P5_CDP_PORT` 取得该端口，未设置时才回退到 `9333`。

```mermaid
flowchart TD
    Start(["Python 启动"]) --> FindExe["查找 CHROME_PATH 或默认 chrome/edge"]
    FindExe --> Found{"找到可执行文件？"}
    Found -->|否| FailPy["记录 FAIL<br/>‘未找到 Chrome/Edge’"]
    Found -->|是| BindPort["绑定 127.0.0.1:0 取随机端口"]
    BindPort --> Spawn["subprocess.run node tools/p5_browser_check.cjs"]
    Spawn --> WaitProc["最多等待 180 秒"]
    WaitProc --> Timeout{"超时？"}
    Timeout -->|是| Kill["Windows taskkill -F -T<br/>否则 proc.kill()"]
    Timeout -->|否| Parse["扫描 P5_BROWSER_RESULT 行"]
    Parse --> Done(["交付结果"])
```

**图示来源**
- [p5_check.py:44-56](../../../../tools/p5_check.py#L44-L56)
- [p5_check.py:108-145](../../../../tools/p5_check.py#L108-L145)

### 180 秒超时的 Windows 回收
`run_browser()` 调用 `proc.wait(timeout=180)`。若抛出 `TimeoutExpired`：
- Windows 平台执行 `taskkill /F /T /PID <pid>`，并以 `timeout=15` 再等待；
- 非 Windows 平台调用 `proc.kill()`；
- 最后再调用 `proc.wait(timeout=10)` 清理退出码；
- 退出码为 `None`，Python 认为无法解析结果，因此对应项标记 FAIL。

Node/CJS 端也有独立清理：结束时会根据平台调用 `taskkill /F /T` 或 `SIGKILL`，并删除 CDP profile 目录。这意味着外层 180 秒是主验收入口的安全网，内层 cleanup 是正常与异常退出后的资源释放。

**章节来源**
- [p5_check.py:126-145](../../../../tools/p5_check.py#L126-L145)
- [p5_browser_check.cjs:330-351](../../../../tools/p5_browser_check.cjs#L330-L351)

### Sandbox 与 CDP/Puppeteer 缺失
P5 脚本并没有安装或使用 Puppeteer。它的依赖链是：
- Python：`http.server`、`PIL`、`yaml`；
- Node：原生 `child_process`、`fs`、`http`；
- 浏览器：直接使用操作系统安装的 `chrome.exe` 或 `msedge.exe`。

因此常见的 FAIL 含义包括：
- **Chrome/Edge 不可执行**：路径不存在、权限不足、被杀毒软件拦截；
- **CDP 端口不通**：端口被占用、防火墙阻断、`about:blank` 目标未成功启动；
- **浏览器沙箱限制**：headless 模式不能访问某些扩展能力；
- **Puppeteer 无关**：本项目不使用 Puppeteer，所以“未安装 Puppeteer”本身不是原因；真正原因是外部浏览器或 CDP。

**章节来源**
- [p5_browser_check.cjs:1-12](../../../../tools/p5_browser_check.cjs#L1-L12)
- [p5_browser_check.cjs:120-160](../../../../tools/p5_browser_check.cjs#L120-L160)

## 依赖与部署关系

```mermaid
graph LR
    p5py["p5_check.py"] --> shell["静态站资源列表"]
    shell --> indexhtml["index.html"]
    shell --> stylescss["styles.css"]
    shell --> appjs["app.js"]
    shell --> manifestm["manifest.webmanifest"]
    shell --> swjs["sw.js"]
    shell --> glbjs["assets/glb_b64.js"]
    shell --> icons["icon-192.png<br/>icon-512.png<br/>icon-maskable-512.png"]
    p5py --> p5node["p5_browser_check.cjs"]
    deployimg["server.Dockerfile"] --> nginxconf["nginx.conf"]
    deployimg --> staticdir["Nginx 静态目录"]
```

**图示来源**
- [p5_check.py:28-60](../../../../tools/p5_check.py#L28-L60)
- [server.Dockerfile:26-31](../../../../deploy/server.Dockerfile#L26-L31)
- [nginx.conf:40-72](../../../../deploy/nginx.conf#L40-L72)

**章节来源**
- [p5_check.py:28-60](../../../../tools/p5_check.py#L28-L60)
- [server.Dockerfile:26-31](../../../../deploy/server.Dockerfile#L26-L31)
- [server.Dockerfile:60-65](../../../../deploy/server.Dockerfile#L60-L65)
- [nginx.conf:40-72](../../../../deploy/nginx.conf#L40-L72)

## 性能特征
- **静态站点体积**：壳资源累计不得超过 6MB；`app.js` 和 `assets/glb_b64.js` 往往是体积大头。
- **服务启动开销**：Python 线程开启 HTTP 服务；Node 启动 Chrome；整个过程受限于浏览器启动速度。
- **超时模型**：主进程 180 秒硬截止，浏览器内部也多次使用 `waitFor`，例如 `devtools: 20s`、`document ready: 20s`、video tiles: `15s`。
- **离线检测**：强制关闭网络后再验证缓存命中，避免误把网络成功当成离线成功。
- **截图成本**：每次安装、离线、更新和三宽度/视频布局都会写入 PNG，证据目录会明显变大。

[本节为通用指导，不涉及特定代码行分析]

## 故障排查指南

| 现象 | 可能原因 | 建议排查步骤 |
|---|---|---|
| `未找到 Chrome/Edge` | 环境变量为空或默认路径不存在 | 查看 `chrome_path()` 候选路径；设置 `CHROME_PATH=C:\\...\msedge.exe`；确认路径拼写和小括号；不要使用快捷方式 |
| `浏览器脚本未返回结果` | Node 子进程超时或被杀掉 | 检查 `tools/p5_browser_check.cjs` 日志；确认 CDP 端口未被占用；减少环境负担后再跑；观察 Windows taskkill 日志 |
| A1 FAIL（可安装） | manifest display 不是 standalone、start_url 不含 `source=live`、图标缺 192/512、存在 installabilityErrors、SW 控制器地址不是 `/sw.js` | 对照 T1/T2、检查 manifest、查看 result.installabilityErrors 和 result.manifestErrors |
| A2 FAIL（离线壳） | SW 未控制页面、离线徽标未显示、API 被缓存、scene 为空 | 检查 SW 是否在 scope `./` 下注册；确认 SW fetch 对 `/api/` 返回旁路；确认 `request.mode==='navigate'` 有 offline fallback |
| A3 FAIL（更新提示） | `p5-v1` 未出现在 sw.js、toast 未显示、未点击按钮、缓存名不含 `gh-shell-p5-v2` | 查看 Node 日志中的 sw version token 错误、确认页面刷新后 `waiting` 状态消失 |
| A4/A4b FAIL（宽度或视频） | 存在 overflow、点击目标过少、标签页少于 2、视频瓦片不是 4 | 查看 `widths` 与 `videoWidths` 详情；检查 CSS 媒体查询；缩小视图后确认四路视频瓦片 |
| CDP 连接失败 | Chrome 无头模式无法启动、调试端口不可用 | 手动执行相同命令行；查看端口占用；临时禁用 GPU 和网络背景同步；确认用户数据目录具备写入权限 |
| Service Worker 作用域受限 | 站点未返回 `Service-Worker-Allowed`，或协议非 `http/https` | 确认本地测试使用 `http://127.0.0.1:...`；生产部署 Nginx 返回该头；开发环境中不要用 `file://` 或 `https` 受限来源 |

**章节来源**
- [p5_check.py:44-56](../../../../tools/p5_check.py#L44-L56)
- [p5_check.py:126-145](../../../../tools/p5_check.py#L126-L145)
- [p5_check.py:201-315](../../../../tools/p5_check.py#L201-L315)
- [p5_browser_check.cjs:120-170](../../../../tools/p5_browser_check.cjs#L120-L170)
- [p5_browser_check.cjs:330-351](../../../../tools/p5_browser_check.cjs#L330-L351)
- [pwa.js:28-52](../../../../src/pwa.js#L28-L52)
- [sw.js:25-60](../../../../sw.js#L25-L60)
- [nginx.conf:40-72](../../../../deploy/nginx.conf#L40-L72)

## 结论
`p5_check.py` 通过“无后端静态壳 + Node CDP 浏览器脚本”的方式，把 PWA 验收拆成两层：
1. Python 层只做静态契约校验，确保 manifest、图标、SW、HTML、部署模板满足最低要求；
2. Node 层使用真实浏览器引擎校验可安装、离线回退、版本更新和多宽度渲染。

这种设计的优点是无需启动完整后端，可快速定位 PWA 壳问题；缺点是结果依赖于本机 Chrome/Edge、CDP 通信质量和宿主系统资源。排障时应优先看 Node 日志和 `P5-browser-result.json`，再把 Python 层的 FAIL 代码与浏览器结果互相印证。