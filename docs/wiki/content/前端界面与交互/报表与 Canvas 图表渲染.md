# 报表与 Canvas 图表渲染

<cite>

**本文引用的文件**   
- [src/charts.js](../../../../src/charts.js)
- [src/main.js](../../../../src/main.js)
- [src/engine.js](../../../../src/engine.js)
- [src/live.js](../../../../src/live.js)
- [server/reports.py](../../../../server/reports.py)
- [server/app.py](../../../../server/app.py)

</cite>

## 目录

1. [引言](#引言)
2. [项目结构与数据来源](#项目结构与数据来源)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [前后端数据契约](#前后端数据契约)
7. [依赖关系分析](#依赖关系分析)
8. [性能与重绘特性](#性能与重绘特性)
9. [API 参考](#api-参考)
10. [常见问题与诊断](#常见问题与诊断)
11. [结论](#结论)

## 引言

本仓库的报表可视化由一个轻量级、无第三方依赖的前端模块实现。它直接操作 HTML Canvas，用于绘制三类元素：

- **迷你折线 sparkline**：温度、湿度、光照、二氧化碳、基质含水量等短时曲线。
- **通用多系列折线图 lineChart**：今天环境趋势曲线以及植保孢子/虫害历史曲线。
- **分组柱状图 barChart**：设备运行时长或补光时长日报柱状图。

前端需要处理两种模式：

1. **演示模式**：使用 `Engine` 在浏览器中模拟传感器数据和策略控制，数据保存在内存对象里。
2. **live 实时模式**：通过 WebSocket/WebSocket-like 接口接收后端实时状态，并通过 `/api/history` 和 `/api/report/daily` 拉取历史时序数据和每日汇总数据。

需要注意：**charts.js 只负责“把数据画到 Canvas”**；它不关心数据来自模拟器还是后端。真正决定日报、汇总报表等语义的是调用方 `main.js` 与运行时引擎对象。

## 项目结构与数据来源

### 数据来源矩阵

| 数据 | 演示模式来源 | live 实时模式来源 | 主要消费方 |
|---|---|---|---|
| 今日三轴 temp/hum/lux | `engine.series.temp/hum/lux` | `engine.historySeries.temp/hum/lux` | `drawToday` |
| 七日报告表 engine.rows7 | `engine.report` + `engine.today` | `LiveEngine.reportRows` | `drawReport` |
| 设备运行时长/补光 | `rows.lightsH`（演示）；`rows.fansH/padH`（演示可选） | `rows.lightsH`（live 通常省略额外设备项） | 柱状图 |
| 植保趋势 spore/pest | `rows.spore`、`rows.pest` | live 模式下初始化为空数组 | 植保折线图 |
| 日期时间 X 轴标签 | 本地日期或 short 日期切片 | live 从历史记录横坐标提取，或截取后两位 | `lineChart` / `barChart` |

### 两类数据处理路径

```mermaid
flowchart TD
    A["浏览器加载页面"] --> B["创建 Engine 或 LiveEngine"]
    B --> C{"是否 live 模式"}
    C -->|"否"| D["Engine.start() 推进模拟时钟"]
    C -->|"是"| E["LiveEngine.start() 连接后端并刷新历史"]
    D --> F["Engine 每步更新 env/state/today/series/ppHistory"]
    E --> G["WebSocket 推送新 env/state → 追加 historySeries"]
    F --> H["onTick → render()"]
    G --> H["render()"]
    H --> I["根据 activeTab 调用 drawToday 或 drawReport"]
    I --> J["调用 charts.js 中的 sparkline/lineChart/barChart"]
    K["Tab 切回 report + live 模式"] --> L["refreshReport() 拉取 /api/report/daily"]
    L --> H
    M["resize 事件"] --> H
```

**图示来源**   
- [src/engine.js:51-85](../../../../src/engine.js#L51-L85)
- [src/engine.js:107-170](../../../../src/engine.js#L107-L170)
- [src/live.js:67-130](../../../../src/live.js#L67-L130)
- [src/main.js:73-83](../../../../src/main.js#L73-L83)
- [src/main.js:185-206](../../../../src/main.js#L185-L206)
- [src/main.js:303-318](../../../../src/main.js#L303-L318)

**章节来源**   
- [src/engine.js:12-170](../../../../src/engine.js#L12-L170)
- [src/live.js:12-130](../../../../src/live.js#L12-L130)
- [src/main.js:185-206](../../../../src/main.js#L185-L206)

## 核心组件

图表模块导出三个公开函数：

| 函数 | 职责 | 输入 | 输出 |
|---|---|---|---|
| `sparkline` | 绘制单条带渐变填充的迷你折线 | Canvas、数值数组、颜色 | 无 |
| `lineChart` | 绘制网格、Y 轴刻度、可选 X 标签的多系列折线 | Canvas、系列数组、可选配置 | 无 |
| `barChart` | 绘制带有圆角矩形的分组柱状图 | Canvas、X 标签数组、系列数组、可选配置 | 无 |

另外，`lineChart` 与 `barChart` 均依赖内部 `prep(canvas)` 处理高清屏缩放和清空画布；`barChart` 又依赖内部 `rounded` 绘制圆角矩形。

**章节来源**   
- [src/charts.js:1-16](../../../../src/charts.js#L1-L16)
- [src/charts.js:18-53](../../../../src/charts.js#L18-L53)
- [src/charts.js:55-113](../../../../src/charts.js#L55-L113)
- [src/charts.js:115-148](../../../../src/charts.js#L115-L148)

## 架构总览

下图展示前端渲染管线与后端报表服务的对接方式：

```mermaid
graph TB
    UI["main.js<br/>渲染与事件处理"] --> CH["charts.js<br/>Canvas 绘图"]
    UI --> EN["engine.js<br/>演示引擎"]
    UI --> LE["live.js<br/>实时引擎"]
    LE --> APIHIS["/api/history"]
    LE --> APIRPT["/api/report/daily"]
    APIRPT --> RPY["reports.py<br/>ReportService.daily"]
    RPY --> DB[数据库查询<br/>聚合遥测 + 状态 + 告警]

    subgraph "浏览器"
      UI
      CH
      EN
      LE
    end

    subgraph "服务器"
      RPY
      DB
    end
```

**图示来源**   
- [src/main.js:185-206](../../../../src/main.js#L185-L206)
- [src/charts.js:1-148](../../../../src/charts.js#L1-L148)
- [src/live.js:81-130](../../../../src/live.js#L81-L130)
- [server/app.py:396-400](../../../../server/app.py#L396-L400)
- [server/reports.py:28-139](../../../../server/reports.py#L28-L139)

## 详细组件分析

### 1. Canvas 基类 prep 与 sparkline

`prep(canvas)` 做四件事：

1. 获取设备像素比，并限制最大为 2，避免极高 DPI 造成过大的 Canvas。
2. 取 `clientWidth` / `clientHeight`，将内部像素宽高设为显示尺寸乘以像素比。
3. 只有当实际 canvas 尺寸与预期不一致时才重新分配尺寸，减少高频渲染时的 DOM 属性变更。
4. 设置 `ctx.setTransform(dpr, 0, 0, dpr, 0, 0)`，让后续绘图和文本使用 CSS 像素逻辑坐标，避免文字被双倍放大。

`sparkline` 则接受一组数值，计算最小值与最大值，然后按等间隔 X 坐标连线；若无有效数据、不足两个点则直接返回，不进行无效绘制。

#### sparkline 坐标与渲染流程

```mermaid
flowchart TD
    Start(["sparkline 入口"]) --> Prep["准备 Canvas 上下文<br/>dpr × w × h"]
    Prep --> CheckData{"data 存在且长度 ≥ 2？"}
    CheckData -->|"否"| ReturnNoop["直接返回"]
    CheckData -->|"是"| MinMax["计算 min/max/span"]
    MinMax --> BuildPath["遍历 i：计算 x、y"]
    BuildPath --> DrawLine["以 strokeColor 绘制折线"]
    DrawLine --> Gradient["从上到下线性渐变"]
    Gradient --> FillArea["闭合面积并填充"]
    FillArea --> End(["完成"])
```

**图示来源**   
- [src/charts.js:1-16](../../../../src/charts.js#L1-L16)
- [src/charts.js:18-38](../../../../src/charts.js#L18-L38)

**章节来源**   
- [src/charts.js:1-38](../../../../src/charts.js#L1-L38)

### 2. lineChart：今天环境趋势与植保趋势

`lineChart(series, opts)` 是通用折线绘制器。调用方分别用它绘制：

- 今天的温湿度和光照曲线；
- 植保孢子数量和虫害数量的多日历史曲线。

#### 关键行为

| 维度 | 行为 |
|---|---|
| X 轴含义 | `i/(n-1)` 映射到 `pad.l` 与 `w - pad.r` 之间；若提供 `opts.xLabels`，则按标签个数采样；否则按固定 6 段小时刻度。 |
| Y 轴含义 | 基于所有有效数值的范围；可通过 `yMin`、`yMax` 覆盖；为空跨度时默认给 `max` 加 1，防止 Y 轴退化。 |
| 缺失值 | 值为 `null` 或非有限数值会被跳过，并保持 `started=false`，使同一序列出现断线而不是错误连线。 |
| 多系列 | 每个 series 独立遍历自身 data，支持不同颜色和填色。 |
| 填充 | 仅当传入 `fill=true` 且该序列没有 gap 时才进行渐变填充。 |
| 网格 | 固定 5 条水平线，按 Y 区间等分。 |
| Y 标签 | 优先使用 `fmtY(v)` 格式化；否则使用 `toFixed(0)`。 |
| X 标签 | 有 `xLabels` 时使用；否则默认按 00:00~24:00 输出。 |

#### lineChart 坐标计算要点

```mermaid
flowchart TD
    Enter(["lineChart 入口"]) --> PrepCanvas["prep(canvas)"]
    PrepCanvas --> CollectAll["收集所有有效数值"]
    CollectAll --> HasAny{"是否有有效数据"}
    HasAny -->|"否"| ExitEmpty["return，不清理无效内容"]
    HasAny -->|"是"| Bounds["确定 yMin/yMax"]
    Bounds --> Grid["绘制 5 段网格和 Y 标签"]
    Grid --> Labels["处理 xLabels 或使用默认小时刻度"]
    Labels --> ForSeries["遍历 series"]
    ForSeries --> ForPoint["遍历 data[i]"]
    ForPoint --> CheckNull{"null 或非有限值？"}
    CheckNull -->|"是"| MarkGap["标记 hasGap = true，不移动路径"]
    CheckNull -->|"否"| ComputeXY["x=pad.l+i*(iw)/(n-1)<br/>y=pad.t+ih-(v-min)/span*ih"]
    ComputeXY --> Connect["moveTo/lineTo"]
    MarkGap --> NextPoint["继续下一个点"]
    Connect --> Stroke["stroke 当前 series"]
    Stroke --> CheckFill{"fill 且无 gap？"}
    CheckFill -->|"是"| FillArea["闭合并按 gradient 填充"]
    CheckFill -->|"否"| NextSeries["下一个 series"]
    FillArea --> NextSeries
    NextPoint --> ForPoint
    NextSeries --> Done(["完成"])
```

**图示来源**   
- [src/charts.js:55-113](../../../../src/charts.js#L55-L113)

#### 今日环境曲线的归一化

调用方 `drawToday` 对今天的数据执行额外归一化：先将每条序列的有效值映射到 0~100，再把空值写成 `null`。因此，即使温度、湿度、光照量纲不同，它们也能共用一个百分比 Y 轴。

**章节来源**   
- [src/charts.js:55-113](../../../../src/charts.js#L55-L113)
- [src/main.js:204-218](../../../../src/main.js#L204-L218)

### 3. barChart：设备运行时长或补光时长

`barChart(labels, series, opts)` 的职责是按 X 标签列出多个系列的柱状值。这里主要对应：

- 演示模式：补光时长，以及在非 live 模式下叠加风机与湿帘运行时长。
- live 模式：后端聚合后的补光/灌溉等字段。

#### 关键行为

| 维度 | 行为 |
|---|---|
| X 轴标签 | `labels[i]` 在每组柱下居中位置书写；若标签较长可能横向溢出。 |
| Y 轴范围 | 自动按最大值扩展约 15%；可通过 `yMax` 固定。 |
| 柱宽 | 组宽为 `iw/n`，单系列柱宽为 `Math.min(18, (gw*0.62)/series.length)`。 |
| 缺失值 | `s.data[i] || 0`，即缺失值视为 0。 |
| 圆角矩形 | 使用 `rounded(ctx, x, y, width, height, radius=3)` 统一绘制。 |
| 半透明 | 柱体绘制前开启 0.9 透明度，随后恢复全透明，避免累积 alpha。 |

#### 柱状图渲染流程图

```mermaid
flowchart TD
    Start(["barChart 入口"]) --> PrepCanvas["prep(canvas)"]
    PrepCanvas --> MaxY["确定 yMax：默认 max(all)*1.15"]
    MaxY --> Grid["绘制 5 段网格和 Y 刻度"]
    Grid --> N["n=labels.length，gw=iw/n"]
    N --> ForLabel["遍历 labels[i]"]
    ForLabel --> DrawLabel["写入 X 标签"]
    DrawLabel --> ForSeries["遍历 series[k]"]
    ForSeries --> V{"value = s.data[i] 或 0"}
    V --> BH["bh=(v/max)*ih"]
    BH --> XPos["x = pad.l+gw*i+gw/2-(bw*series.length)/2+k*bw"]
    XPos --> Rounded["rounded(...) 绘制圆角柱体"]
    Rounded --> NextSeries["下一个 series"]
    NextSeries --> NextLabel["下一个 label"]
    NextLabel --> Done(["完成"])
```

**图示来源**   
- [src/charts.js:115-148](../../../../src/charts.js#L115-L148)

**章节来源**   
- [src/charts.js:115-148](../../../../src/charts.js#L115-L148)
- [src/main.js:219-246](../../../../src/main.js#L219-L246)

### 4. 四类报表的具体语义

尽管 charts.js 只提供通用绘图能力，但调用方在不同报表场景中赋予这些通用图表不同含义：

| 报表 | 调用者 | Canvas ID | 数据 | X 轴含义 | Y 轴含义 |
|---|---|---|---|---|---|
| **今日曲线** | `drawToday` | `chart-today` | `engine.series` 或 `engine.historySeries` 中的 temp/hum/lux | 时间索引；live 模式下取 `historyX` 中 HH:mm | 标准化 0~100% |
| **日报汇总表** | `drawReport` | `<table>` | `engine.rows7()` 或 `reportRows` | 表格行顺序 | 各列数值（℃、%、h、次） |
| **设备运行时长柱状图** | `drawReport` | `chart-rpt-bars` | 补光时长，演示模式还可加风机、湿帘时长 | 过去 7 天日期 | 小时数 |
| **植保趋势曲线** | `drawReport` | `chart-rpt-pp` | 仿真数据用 `spore`/`pest`；live 下默认为空数组 | 日期 | 数量 |

#### 具体说明

1. **日报折线图**  
   调用方把三条序列传入 `lineChart`，并把 Y 轴上下限固定为 0 和 100；同时传入 `fmtY`，使纵坐标显示百分号。

2. **汇总报表（表与统计卡片）**  
   表格由 `main.js` 通过 `.map(...).join('')` 生成 HTML，不是 Canvas 图表；统计卡片也属于 DOM 文本。

3. **设备运行时长柱状图**  
   演示模式默认只画 `lightsH`；非 live 模式会再追加 `fansH`、`padH`。X 标签在 live 模式下对完整 ISO 日期执行 `.slice(5)`，显示 mm-dd；演示模式显示完整日期字符串。

4. **植保趋势曲线**  
   演示模式下读取 `rows.spore` 与 `rows.pest`；live 模式下初始化为空数组，因此不会画出明显曲线。

**章节来源**   
- [src/main.js:204-246](../../../../src/main.js#L204-L246)

## 前后端数据契约

### 后端聚合接口

后端暴露 GET `/api/report/daily`，参数 `days` 必须在 1 到 31 之间；`ReportService.daily(days)` 返回一个按日聚合的对象数组。

#### 返回对象字段

| 字段 | 类型含义 | 说明 |
|---|---|---|
| `date` | ISO 日期字符串 | 当天日期 |
| `tmax` | 浮点数 | 当日最高温度，未找到时为 0.0 |
| `tmin` | 浮点数 | 当日最低温度，未找到时为 0.0 |
| `humAvg` | 整数 | 湿度平均值，按 `hum_sum / hum_count` 四舍五入 |
| `lightH` | 浮点数，保留一位小数 | 补光分钟换算成的小时数 |
| `irrig` | 整数 | 滴灌启动次数 |
| `alarms` | 整数 | 当日告警数 |

#### 后端聚合步骤

1. 根据当前日期向前推 `days-1` 天生成连续日期列表。
2. 查询遥测聚合表得到每日温湿汇总。
3. 查询指定设备状态序列，区分照明与灌溉逻辑：
   - `lights`：记录开灯时段并在跨天时拆分。
   - `fert`：仅在检测到“由关转开”时将当天灌溉计数加 1。
4. 合并告警计数。
5. 先产出 `daily_rows`（含 `light_min`），再产出最终输出（含 `lightH`）。
6. 将 `daily_rows` 持久化到 daily 表；返回聚合结果数组。

```mermaid
sequenceDiagram
    participant FE as "live.js"
    participant APP as "/api/report/daily"
    participant RS as "ReportService.daily"
    participant DB as "数据库"

    FE->>APP: GET /api/report/daily?days=7
    APP->>RS: daily(7)
    RS->>DB: daily_telemetry_aggregates(first,last)
    RS->>DB: state_rows_between(first,last,lites,fert)
    RS->>DB: alarm_counts_between(first,last)
    RS->>RS: 累计 lights/fert 状态变化
    RS->>RS: 汇总 tmax/tmin/humAvg/light_min/irrig/alarms
    RS->>DB: upsert_daily(daily_rows)
    DB-->>RS: 保存完成
    RS-->>APP: 输出数组
    APP-->>FE: JSON
```

**图示来源**   
- [server/reports.py:28-139](../../../../server/reports.py#L28-L139)
- [server/app.py:396-400](../../../../server/app.py#L396-L400)

### 前端消费逻辑

`LiveEngine.refreshReport()`：

- 调用 `/api/report/daily?days=7`。
- 将返回数组作为 `reportRows`。
- 查找当日记录用于构造 `today`。
- 初始化 `ppHistory`，但由于后端返回对象中没有 `spore`/`pest`，demo 将其全部赋为 0。
- 失败时添加一条 warn 事件，而不是崩溃。

#### 前端报表数据流

```mermaid
flowchart LR
    A["Tab 切换 report 或定时 refreshAll"] --> B["refreshReport()"]
    B --> C["GET /api/report/daily?days=7"]
    C --> D["res.json() 数组"]
    D --> E["this.reportRows = rows"]
    E --> F["today = 当日行或最后一行"]
    F --> G["ppHistory = [{spore:0, pest:0}, ...]"]
    G --> H["render() → drawReport()"]
    H --> I["lineChart/chart-rpt-pp 显示 spore/pest"]
```

**图示来源**   
- [src/live.js:126-144](../../../../src/live.js#L126-L144)
- [src/main.js:219-246](../../../../src/main.js#L219-L246)

**章节来源**   
- [server/reports.py:1-139](../../../../server/reports.py#L1-L139)
- [server/app.py:396-400](../../../../server/app.py#L396-L400)
- [src/live.js:126-144](../../../../src/live.js#L126-L144)
- [src/main.js:219-246](../../../../src/main.js#L219-L246)

## 依赖关系分析

### 模块依赖

```mermaid
graph LR
    MAIN["main.js"] --> CHARTS["charts.js"]
    MAIN --> ENGINE["engine.js"]
    MAIN --> LIVE["live.js"]
    LIVE --> API["HTTP/WS 后端"]
    API --> REPORTS["reports.py"]
    ENGINE --> UI["UI 更新 via onTick"]
    LIVE --> UI
    CHARTS -.->|"绘制"| CANVAS["HTMLCanvasElement"]
```

**图示来源**   
- [src/main.js:3-12](../../../../src/main.js#L3-L12)
- [src/live.js:1-5](../../../../src/live.js#L1-L5)
- [src/charts.js:1-10](../../../../src/charts.js#L1-L10)
- [server/app.py:396-400](../../../../server/app.py#L396-L400)

### 耦合与内聚

- `charts.js` 保持高内聚、低耦合：不导入应用状态，只通过参数消费数组。
- `main.js` 是唯一把业务字段组合成绘图参数的地方，因此它与 `charts.js`、`engine.js`、`live.js` 都有耦合。
- `live.js` 承担 HTTP 请求、WebSocket 状态、历史数据缓存、报表数据缓存，是真实业务状态与 UI 之间的适配器。
- `reports.py` 是纯后端服务实现，依赖数据库层，但不知道前端图表细节。

潜在风险：

- 如果后端新增报表字段但未同步前端渲染，现有 Canvas 代码仍不会报错，只是图表不变。
- `ppHistory` 在后端不包含时前端固定为 0，属于 demo 适配，不应被视为生产正确约定。

**章节来源**   
- [src/main.js:185-206](../../../../src/main.js#L185-L206)
- [src/live.js:126-170](../../../../src/live.js#L126-L170)
- [server/reports.py:28-139](../../../../server/reports.py#L28-L139)

## 性能与重绘特性

### 重绘触发时机

| 事件 | 行为 |
|---|---|
| 引擎 tick | `engine.onTick` 回调触发 `render()`，每秒多次。 |
| Tab 切换到 overview | `activeTab` 改变后立刻 `render()`，进入 `drawToday`。 |
| Tab 切换到 report | `render()` 执行 `drawReport()`；live 模式还会等待 `refreshReport().then(() => render())`。 |
| 窗口 resize | 监听 `window.resize`，根据 `activeTab` 调用 `drawToday()` 或 `drawReport()`。 |
| live 模式收到新 env/state | WebSocket 回调 `applyEnv` 修改 `historySeries` / `series` / `historyX`，然后 `emit()` 触发 `render()`。 |
| 定时刷新 | `LiveEngine.refreshAll()` 每 15 秒轮询一次，包括 `/api/history` 和 `/api/report/daily`。 |

```mermaid
sequenceDiagram
    participant WS as "WebSocket/轮询"
    participant LE as "LiveEngine"
    participant MAIN as "main.render"
    participant CH as "Charts"

    WS->>LE: applyEnv(new env)
    LE->>LE: 追加 historySeries / series / historyX
    LE->>MAIN: onTick(this)
    MAIN->>MAIN: render()
    alt today tab
        MAIN->>CH: lineChart(chart-today,...)
    else report tab
        MAIN->>CH: barChart(lineChart chart-rpt-bars/pp)
    end
```

**图示来源**   
- [src/main.js:272-282](../../../../src/main.js#L272-L282)
- [src/main.js:303-318](../../../../src/main.js#L303-L318)
- [src/live.js:150-174](../../../../src/live.js#L150-L174)

### Canvas 重绘成本

`prep` 只在 canvas 内部尺寸发生变化时才重新分配宽和高，这对每秒多次 `render()` 很有帮助；但在频繁改变容器尺寸的场景下仍应避免无意义的 resize。

`lineChart` 对每个 series 再次扫描其 data 数组，复杂度为 O(n)；如果某个 series 非常大（例如几千个点），每次重绘都会重复扫描。

`barChart` 对每个标签嵌套循环 series，复杂度约为 O(n × k)。

### 大量时序数据的优化建议

针对后端 `/api/history` 返回的大量时间序列，可考虑以下方案：

1. **分页或按需拉取**：不要一次性缓存 360 点以上历史；按视图时间窗口拉取。
2. **采样合并**：对超出可视范围的旧点做降采样，例如每分钟取均值，每小时取极值。
3. **增量重绘**：仅重绘新数据点所在的 X 区域，而不必整图清除重绘。
4. **时间窗口缓存**：按小时或时间段缓存已生成的 offscreen canvas。
5. **限制数组长度**：当前 live 模式对 `historySeries` 和 `series` 做了上限 360；可增加更强健的滑动窗口策略。
6. **避免重复数据转换**：对 `cleanedData` 做一次校验与过滤，避免传给 `lineChart` 的大数组每次都走 `filter(Number.isFinite)`。
7. **字体与抗锯齿**：大量小字体会显著增加 GPU/CPU 压力，可适当降低字体大小或减少标签密度。

**章节来源**   
- [src/charts.js:1-16](../../../../src/charts.js#L1-L16)
- [src/charts.js:55-148](../../../../src/charts.js#L55-L148)
- [src/live.js:67-106](../../../../src/live.js#L67-L106)
- [src/live.js:150-174](../../../../src/live.js#L150-L174)
- [src/main.js:272-318](../../../../src/main.js#L272-L318)

## API 参考

### Charts.sparkline(canvas, data, color)

- 作用：在给定 Canvas 上绘制迷你折线和渐变填充。
- `canvas`：HTMLCanvasElement。
- `data`：数值数组；若为空或少于 2 个元素则不绘制。
- `color`：线条与渐变起始色；末尾附加透明度后缀生成填充色。
- 复杂度：O(n)，n 为 `data.length`。
- 典型调用方：`main.js` 中六个 sparkline 图表。

**章节来源**   
- [src/charts.js:1-38](../../../../src/charts.js#L1-L38)
- [src/main.js:185-198](../../../../src/main.js#L185-L198)

### Charts.lineChart(canvas, series, opts)

- 作用：绘制多条折线，并生成网格、Y 轴刻度、X 轴标签和可选面积填充。
- `series`：数组元素包含：
  - `data`：数值数组，允许 `null` 和有限数值。
  - `color`：折线颜色。
  - `fill`：布尔值，决定是否进行面积填充；gap 存在时不填充。
- `opts.yMin` / `opts.yMax`：覆盖 Y 轴范围。
- `opts.fmtY(v)`：自定义 Y 标签格式函数。
- `opts.xLabels`：X 标签数组；若省略则按 6 段 24 小时刻度输出。
- 缺失值处理：`null` 或非法数值会断开路径并取消 fill。
- 复杂度：O(n × k)，k 为 series 数量。
- 典型调用方：今日曲线、植保趋势曲线。

**章节来源**   
- [src/charts.js:55-113](../../../../src/charts.js#L55-L113)
- [src/main.js:204-218](../../../../src/main.js#L204-L218)
- [src/main.js:238-246](../../../../src/main.js#L238-L246)

### Charts.barChart(canvas, labels, series, opts)

- 作用：绘制分组柱状图，用于补光、风机、湿帘等设备时长。
- `labels`：X 轴标签数组，对应每一天。
- `series`：数组元素包含：
  - `data`：数值数组；缺位值视为 0。
  - `color`：每个分组系列的颜色。
- `opts.yMax`：可选固定 Y 轴最大值；默认自动计算并扩大约 15%。
- 典型调用方：报表区域的设备时长柱状图。

**章节来源**   
- [src/charts.js:115-148](../../../../src/charts.js#L115-L148)
- [src/main.js:230-237](../../../../src/main.js#L230-L237)

### 调用方如何传 cleanedData

虽然 charts.js 没有名为 `cleanedData` 的参数，但其公共接口明确要求调用方传入结构化数据：

| 场景 | 调用方式 | cleanedData 形态 |
|---|---|---|
| 今日曲线 | `lineChart($('chart-today'), seriesArray, {yMin,yMax,fmtY,xLabels})` | `{data:[], color:'', fill:true}` 的数组 |
| 植保趋势 | `lineChart($('chart-rpt-pp'), ppSeries, {xLabels})` | `{data:[], color:''}` 的数组 |
| 设备时长 | `barChart($('chart-rpt-bars'), dates, barSeries)` | `dates: string[]`, `barSeries: [{data:[], color:''}]` |
| sparkline | `sparkline(canvas, numericArray, color)` | 简单数值数组 |

调用方应在数据进入 Canvas 之前完成清洗：去掉 null、非数字、超出窗口范围的值；并对 live 模式下的空数组做降级处理。

**章节来源**   
- [src/main.js:204-246](../../../../src/main.js#L204-L246)
- [src/charts.js:18-148](../../../../src/charts.js#L18-L148)

## 常见问题与诊断

### 空报表

**现象**：报表表头存在但表格空，或柱状图、趋势图空白。

**常见原因**

1. 后端 `/api/report/daily` 返回空数组。
2. `LiveEngine.refreshReport()` 发生异常，`reportRows` 初始为空。
3. 前端模板尚未替换 HTML；或者 report Tab 还未点击。
4. live 模式下植保字段初始化为 0，所以植保趋势曲线看起来为空。

**诊断方法**

- 打开浏览器开发者工具网络面板，查看 `/api/report/daily?days=7` 响应是否为非空数组。
- 在控制台检查 `window.__live.reportRows` 或 `window.__demo.engine.report` 是否存在数据。
- 如果是 live 模式且无 spore/pest，注意这是后端返回结构缺少该字段导致的初始占位，而非绘图 bug。

**章节来源**   
- [src/live.js:126-144](../../../../src/live.js#L126-L144)
- [src/main.js:219-246](../../../../src/main.js#L219-L246)
- [server/reports.py:28-139](../../../../server/reports.py#L28-L139)

### 日期格式化错误

**现象**：X 轴标签显示完整 ISO 字符串、mm-dd 错位、或中文/英文月名不正确。

**常见原因**

1. live 模式下 `barChart` 的 X 标签是 `r.date.slice(5)`，会把 `YYYY-MM-DD` 切成 `MM-DD`。
2. `drawToday` 的 X 标签来源于 `engine.historyX.map(ts => ts.slice(11,16))`，期望 ISO 时间戳形式。
3. 演示模式下 `engine.report` 的 date 使用 `dayKey`，即 `M/D` 形式，而表格可能展示不同来源的日期。

**诊断方法**

- 在 `drawReport()` 处打断点，观察 `rows.map(r => r.date)` 的实际数组。
- 检查 `engine.historyX` 的时间字符串是否符合 `YYYY-MM-DDTHH:mm:ss...` 形式。
- 若希望统一，可在 `LiveEngine` 中将后端日期转为本地可读日期后再传给渲染逻辑。

**章节来源**   
- [src/main.js:230-246](../../../../src/main.js#L230-L246)
- [src/engine.js:18-26](../../../../src/engine.js#L18-L26)
- [src/live.js:126-130](../../../../src/live.js#L126-L130)

### 横轴刻度拥挤

**现象**：日期标签互相重叠，或小时标签太密。

**解决方案**

1. 对短 Canvas，优先使用 `barChart` 时显示短日期；当前已经对 live 模式采用 `slice(5)`。
2. 在 `lineChart` 中提供 `opts.xLabels`，由调用方控制只展示部分标签。
3. 扩大图表容器宽度，CSS 限制宽度过小会导致 Canvas 太小。
4. 对于长时间窗口，应减少 X 轴标签频率，而不是按每点都写标签。
5. 如需更灵活布局，可引入专用图表库；当前 Canvas 版本不提供换行与自适应对齐。

**章节来源**   
- [src/charts.js:69-89](../../../../src/charts.js#L69-L89)
- [src/charts.js:115-140](../../../../src/charts.js#L115-L140)
- [src/main.js:230-246](../../../../src/main.js#L230-L246)

### 图表高度异常或模糊

**现象**：图片模糊、虚线变粗、文字过大、或图表高度不受容器影响。

**原因与建议**

- Canvas 的高度和宽度取决于容器元素 `clientWidth/clientHeight`；如果外层容器是 `display:none`，尺寸可能为 0 或默认值。
- 高分辨屏下 `devicePixelRatio` 可能被放大到 2 或更高，因此内部像素尺寸更大；`prep` 已限制最大为 2。
- 图表内部 padding 固定为 CSS 像素；若容器小于合理阈值（例如少于 200px），标签和网格会变得拥挤。
- 调试时在 Elements 面板中展开 Canvas 元素，检查 `width`、`height`、`clientWidth`、`clientHeight`。

**章节来源**   
- [src/charts.js:1-16](../../../../src/charts.js#L1-L16)
- [src/main.js:303-318](../../../../src/main.js#L303-L318)

### 缺失值处理导致的断线

**现象**：某条曲线中途断开，或整体不绘制。

**机制说明**

- `lineChart` 对 `raw === null` 或 `!Number.isFinite(Number(raw))` 的点不做路径移动，并设置 `hasGap=true`。
- 因此折线会出现断口，同时禁止该 series 的面积填充。
- `sparkline` 和 `barChart` 的缺失值处理更宽松：`sparkline` 要求长度至少 2；`barChart` 把缺失值当成 0。

**调试方法**

- 在 `lineChart` 的数据遍历处检查某一 series 的 data 值是否为 `null`、`NaN`、`undefined` 或空字符串。
- 对 live 模式数据，确保 `finite(value)` 已正确清理了空值和非法字符串。

**章节来源**   
- [src/charts.js:55-113](../../../../src/charts.js#L55-L113)
- [src/charts.js:18-38](../../../../src/charts.js#L18-L38)
- [src/live.js:5-9](../../../../src/live.js#L5-L9)

### 图表不随 Tab 或 resize 刷新

**现象**：切 Tab 后图表不更新；窗口缩放后图形未适应容器。

**检查点**

1. 是否在 Tab 切换事件中更新了 `activeTab` 并调用 `render()`。
2. 是否误把 Chart ID 写错，例如引用了一个不存在或隐藏的 Canvas。
3. 是否因 CSS `.hidden` 或 `grid-column` 调整导致 Canvas 尺寸变为 0。
4. 在 devtools 中手动调用 `window.dispatchEvent(new Event('resize'))` 验证 resize 监听是否生效。

**章节来源**   
- [src/main.js:73-83](../../../../src/main.js#L73-L83)
- [src/main.js:303-318](../../../../src/main.js#L303-L318)

## 结论

`charts.js` 是一个极简的 Canvas 绘图库，它并不封装业务数据模型，而是通过清晰的函数签名接收三类输入：数值序列、分类标签和多系列数据。真正的业务含义由 `main.js` 注入：

- 演示模式下，模拟器 `Engine` 提供 `today`、`series`、`ppHistory` 和七日报告。
- live 模式下，`LiveEngine` 从 `/api/history` 和 `/api/report/daily` 拉取历史与时序数据，并将后端 `ReportService` 返回的聚合字段用于表格和图表。
- 报表聚合与 Canvas 渲染之间存在明确契约：后端按 ISO 日期输出 `tmax`、`tmin`、`humAvg`、`lightH`、`irrig`、`alarms`；前端把这些字段映射到表格、柱状图和趋势图。

当前实现的优势是无第三方依赖、渲染快、适合大屏常驻；缺点是没有交互缩放、没有复杂标签换行、也没有内置分页和采样。在生产环境中，应该优先在数据接入层做时间窗口划分与降采样，在 UI 层避免对超大数组反复执行 `filter` 和 `scan`，并扩展 Canvas 标签布局以适应移动端和小屏幕。