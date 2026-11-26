# 草莓大棚 · 智能温室系统（Smart Greenhouse）

72 × 56 m 连栋薄膜温室的**数字孪生大屏 + 边缘控制 + 后端 + 移动端 + Windows 安装包**全栈演示系统。
前端三维场景按现场设备逐台建模（高架槽/风机/湿帘/开窗/遮阳/补光/孢子捕捉仪/虫情测报灯/气象站/控制柜），
控制链路按「边缘本地闭环 → MQTT → 后端 → 大屏」组织，脱离云端也能安全运行。

> 在线演示（demo 模式，模拟数据）：**https://xigma3628-creator.github.io/smart-greenhouse/**
> 项目知识库：`docs/wiki/` ｜ 阶段交付：`阶段包/`
> live 真实链路需要本地启动 broker + server + edge（见「快速开始」）。

![演示模式](阶段包/证据-P6/已安装-demo.png)
![真实链路](阶段包/证据-P6/已安装-live.png)
![Pages 在线演示](阶段包/证据-P6/Pages在线演示.png)

## 功能

- **三维孪生**：真实模型 GLB + 11 个设备热区；开窗转动 / 风机叶轮旋转 / 遮阳展开 / 补光发光，跟随控制状态
- **双数据源**：缺省 `索引页` 为模拟引擎（×120 加速，可离线演示）；`?source=live` 接真实链路（WebSocket + REST）
- **闭环策略**：7 条规则（高温/高湿/低温/弱光/缺水/湿帘/遮阳），带滞回与优先级仲裁；手动接管窗口 60s
- **边缘安全**：数据过期安全降级（开窗+风机+关补光）、执行器超时保护、互锁（湿帘→风机）、断网 SQLite 缓存补发、重启 15s 安全窗
- **后端**：FastAPI + SQLite（WAL）+ MQTT 接入 + WebSocket 推送 + 7 天日报 + 告警（企业微信 webhook）+ 令牌权限（admin/guest）
- **移动端**：PWA（可安装/离线壳/更新提示），三宽度适配
- **视频**：MediaMTX（RTSP → WebRTC/HLS）接入，随安装包分发
- **安装包**：NSIS 安装程序，内置 broker/server/edge，一键启动真实链路

## 架构

```
现场层                    接入层                 服务层                        展示层
传感器/执行器 ──RS485──▶ M1 边缘机(edge) ──MQTT──▶ broker(aedes) ──▶ FastAPI(server)
                        本地规则闭环/看门狗/缓存             ├─ SQLite（历史/日报）
                                                            ├─ 告警→企业微信
                                                            └─ REST + WS ──▶ 大屏 / 3D / PWA / Electron
```

端口（本机回环）：MQTT `18830` ｜ Web/API/WS `18880` ｜ 视频 RTSP `8554`、HLS `8888`、WebRTC `8889`、MediaMTX API `9997`。

## 快速开始

### 纯演示（无需后端）

```bash
# 浏览器直接打开（demo 模式）
start index.html
# 或安装包：双击 交付\智能温室-安装包-v1.0.0.exe
```

### 真实链路（开发态）

```bash
npm install                        # 首次
npm run build                      # 生成 app.js（内嵌 GLB）
node tools/dev_broker.mjs          # 终端1：MQTT broker（127.0.0.1:1883；打包版为 18830）
python edge/agent.py --config edge/config.yaml        # 终端2：边缘（模拟驱动）
python -m pip install -r server/requirements.txt
python -m uvicorn server.app:app --host 127.0.0.1 --port 8080   # 终端3：后端
# 浏览器：http://127.0.0.1:8080/?source=live&token=<admin令牌>
```

`server/config.example.yaml` 为去密钥模板；复制为 `server/config.yaml` 后：
- `auth.enabled: true` 并设置令牌（或用 `ADMIN_TOKEN` / `GUEST_TOKEN` 环境变量）
- `wecom_webhook` 填企业微信群机器人地址（不填则告警只入库/WS）
- Web Push 需自行安装 `pywebpush` 并生成 VAPID 密钥

### 桌面版 / 安装包

```bash
npm run desktop        # 开发态 Electron（需先 npm run pack:stage）
npm run dist           # 资源暂存 + PyInstaller + NSIS 安装包 → dist/
```

## 目录

| 路径 | 说明 |
|---|---|
| `src/` | 前端源码（engine.js 模拟引擎 / live.js 实时适配 / scene3d.js 三维 / charts.js） |
| `server/` | FastAPI 后端（app/db/ingest/alarms/reports/rules_store） |
| `edge/` | 边缘 agent（agent/rules_engine/drivers/mqtt_link/store） |
| `desktop/` | Electron 壳（演示窗口 + 一键真实链路） |
| `deploy/` | docker-compose / mosquitto / nginx / MediaMTX / 树莓派部署 |
| `阶段包/` | P1–P6 阶段任务包、交付说明、验收复核、证据截图 |
| `docs/wiki/` | 项目知识库（RepoWiki，中文） |

## 阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 | 边缘接入（MQTT/规则/安全降级/断网缓存） | 8/8 |
| P2 | 后端 + live 大屏 | 12/12（含浏览器实测） |
| P3 | 可靠性/权限/部署 + 24h 长稳 | 10/10 + 9/9；长稳 WS/HTTP 零错误 |
| P4 | 视频接入（MediaMTX，延迟上界 697ms） | PASS |
| P5 | PWA + 推送骨架 | 15/2/0 |
| P6 | Windows 安装程序（全栈） | 安装/运行 PASS |

## 说明与边界

- 现场设备仍为**模拟驱动**（`driver: sim`）；真实 Modbus/继电器驱动为后续 P1.5
- 仓库中的令牌均为演示值（`gh-demo-admin` / `gh-demo-guest`），**不含真实密钥**；`server/config.yaml` 被 `.gitignore` 排除，请用 `config.example.yaml`
- 安装包未做代码签名（SmartScreen 首启提示）；视频/企微真实通道需现场配置后才可用
- 三维模型项目在同级 `温室模型/`（Blender 参数化），不在本仓库

## License

MIT