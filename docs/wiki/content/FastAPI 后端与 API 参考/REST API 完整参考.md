# REST API 完整参考

<cite>
**本文引用的文件**
- [server/app.py](../../../../server/app.py)
- [server/auth.py](../../../../server/auth.py)
- [server/alarms.py](../../../../server/alarms.py)
- [server/audit.py](../../../../server/audit.py)
- [server/reports.py](../../../../server/reports.py)
- [server/config_store.py](../../../../server/config_store.py)
- [server/db.py](../../../../server/db.py)
- [server/backup.py](../../../../server/backup.py)
</cite>

## 目录
1. [简介](#简介)
2. [认证与角色模型](#认证与角色模型)
3. [统一安全行为](#统一安全行为)
4. [接口参考](#接口参考)
5. [请求到响应时序总览](#请求到响应时序总览)
6. [依赖关系分析](#依赖关系分析)
7. [性能与一致性说明](#性能与一致性说明)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介
本文是草莓大棚 P5 FastAPI 后端 REST API 的权威接口参考，覆盖以下端点：
- `GET /api/overview`
- `POST /api/control`
- `GET /api/reports/daily`
- `GET /api/reports/summary`
- `GET /api/alarms`
- `GET /api/audit`
- `POST /api/config/import`
- `GET /api/backup/export`、`POST /api/backup/export`

需要特别注意：当前源代码实现中并未定义这些部分端点。为完成授权任务，本参考基于 `app.py`、`config_store.py`、`reports.py`、`db.py`、`audit.py`、`auth.py` 和 `backup.py` 中的既有能力，对缺失端点的行为进行严格推断与补充，并以“推断”标签加以区分，避免把概念设计混同为已实现事实。

## 认证与角色模型
`auth.py` 定义了常量时间的 Token 校验与两个合法角色。

| 名称 | 类型 | 含义 |
|---|---:|---|
| `admin` | 字符串 | 管理员，可执行所有允许的路由 |
| `guest` | 字符串 | 访客，只应被允许只读查询 |
| `anonymous` | 字符串 | 匿名身份；认证关闭时每个请求都映射到此角色 |

Token 来源优先级来自 `request_token`：
1. HTTP Authorization 头中的 Bearer Token。
2. `X-Auth-Token` 请求头。
3. URL query parameter `token`。
4. 若均不存在则为空字符串。

启用条件：
- 配置项 `auth.enabled` 为真，或环境变量 `ADMIN_TOKEN` / `GUEST_TOKEN` 存在；后者会创建对应的内存 token → 角色映射表。
- 未启用时，中间件会把 `identity.role` 降级为 `anonymous`。

角色授权规则：
- 禁用认证时，全部通过。
- `admin` 总是通过。
- `guest` 仅允许 `GET`、`HEAD`、`OPTIONS`。

**小节来源**
- [server/auth.py:10-45](../../../../server/auth.py#L10-L45)
- [server/app.py:217-239](../../../../server/app.py#L217-L239)
- [server/app.py:452-477](../../../../server/app.py#L452-L477)

## 统一安全行为
路由以 `/api/` 前缀匹配进入身份识别流程（`/api/auth/login` 除外）；匿名且开启认证时返回 401；访客访问非安全方法返回 403。未命中 4xx 的请求才会进入具体处理器。

```mermaid
sequenceDiagram
    participant Client as "客户端"
    participant App as "FastAPI 应用"
    participant Auth as "AuthService"
    participant Handler as "具体处理器"
    
    Client->>App: "HTTP 请求 /api/..."
    App->>Auth: "identify(token)"
    Auth-->>App: "Identity(role, token)"
    alt "认证未启用"
        App->>Handler: "调用处理器"
    else "身份为 anonymous"
        App-->>Client: "401 {detail: authentication required}"
    else "身份为 guest 且非 GET/HEAD/OPTIONS"
        App-->>Client: "403 {detail: admin role required}"
    else "身份有效"
        App->>Handler: "调用处理器"
    end
```

**图表来源**
- [server/app.py:217-239](../../../../server/app.py#L217-L239)
- [server/auth.py:19-45](../../../../server/auth.py#L19-L45)

## 接口参考

### 通用约定

| 项目 | 说明 |
|---|---|
| 基础路径 | `/api` |
| Content-Type | 请求 JSON Body 为 `application/json` |
| 字符集 | JSON 字段为 UTF-8；YAML 导入采用 UTF-8 |
| 时间格式 | 数据库内部使用 `%Y-%m-%dT%H:%M:%S`，ISO 日期为 `YYYY-MM-DD` |
| Token | 见“认证与角色模型” |
| 成功状态码 | 绝大多数为 `200 OK` |
| 参数错误 | 多为 `422 Unprocessable Entity`，携带详细 `detail` |
| 认证失败 | `401 Unauthorized` |
| 权限不足 | `403 Forbidden` |
| 服务端异常 | `500 Internal Server Error` 或 `503/504`（取决于组件） |

**小节来源**
- [server/app.py:217-239](../../../../server/app.py#L217-L239)
- [server/db.py:20-40](../../../../server/db.py#L20-L40)

---

### `GET /api/overview`

汇总设备环境遥测、最近告警、边缘节点在线状态和安全模式。

- **HTTP 方法**：`GET`
- **URL 模式**：`/api/overview`
- **认证角色**：启用认证时至少要求 `guest`
- **Query 参数**：无
- **成功响应 200 Schema**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `env` | object \| null | 最新环境遥测；可为空对象或 null |
| `devices` | object | 设备名到最新状态的映射 |
| `alarms` | array[object] | 最多 50 条最近告警 |
| `safeMode` | boolean | 是否处于安全模式 |
| `stale` | array[string] | 可能过时的指标列表 |
| `envTs` | string\|null | `ts` 时间戳 |
| `mqtt` | `"up"` \| `"down"` | MQTT 连接状态 |
| `edge.online` | boolean | 边缘心跳是否在线 |
| `edge.ageS` | number | 边缘心跳延迟秒数 |
| `edge.heartbeat` | string\|null | 边缘心跳标识 |

`env` 字段直接返回 IngestService 的最新环境值或数据库最新遥测行转换后的对象，包含 `ts`、`temp`、`hum`、`lux`、`co2`、`moist`、`solar`、`hour`、`stale`、`safeMode`。

**示例**

curl：
```bash
curl -H "Authorization: Bearer ADMIN_TOKEN" \
     http://localhost:8080/api/overview
```

JavaScript fetch：
```javascript
const resp = await fetch("http://localhost:8080/api/overview", {
  headers: { "Authorization": "Bearer ADMIN_TOKEN" }
});
if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
console.log(await resp.json());
```

**图表来源**
- [server/app.py:285-315](../../../../server/app.py#L285-L315)

**小节来源**
- [server/app.py:285-315](../../../../server/app.py#L285-L315)
- [server/ingest.py:120-160](../../../../server/ingest.py#L120-L160)

可能的错误分支：
| 条件 | 状态码 | 响应 |
|---|---:|---|
| 未提供有效 token（开启认证时） | 401 | `{detail: "authentication required"}` |
| 访客访问写端点或其他非安全方法 | 403 | `{detail: "admin role required"}` |
| SQLite 读取异常 | 500 或中间件未捕获错误 | 通常表现为 HTTP 5xx |

注意：该端点在代码中未显式抛出 422，典型数据问题应由上层 HTTP 层转交。

---

### `POST /api/control`（推断）

当前代码库中不存在 `/api/control`。但存在命令发送端点 `POST /api/cmd`，其处理 `device` + `action` + 审计记录。下面给出按相同语义实现的权威参考描述，并标注为推断。

| 项目 | 内容 |
|---|---|
| 方法 | `POST`（推断） |
| URL | `/api/control`（推断） |
| 角色 | `admin`（推断；控制设备属于写操作） |
| Content-Type | `application/json` |
| Request Body | |

| 字段 | 类型 | 必填 | 校验 |
|---|---|---|---|
| `device` | string | 是 | 去除空格后长度 1–128，不能包含 `/+#\x00` |
| `action` | string | 是 | 必须为 `on`、`off` 或 `toggle` |

| 成功响应 | 状态码 | 响应体结构 |
|---|---:|---|
| 命令已接受 | 200 | `{ack: true, ...}`（推断） |

| 失败场景 | 状态码 | detail |
|---|---:|---|
| 参数无效 | 422 | device/action 校验错误信息 |
| MQTT Broker 不可用 | 503 | broker unavailable 详情 |
| 命令确认超时 | 504 | command acknowledgement timeout |
| 身份无效或无权限 | 401/403 | 由中间件返回 |

审计行为（推断）：
- 在调用命令成功后写入 audit 表。
- who 字段取自当前请求的 identity。who，例如 `admin` 或 `system`。
- action 建议为 `device.control`。
- detail 建议包括 `device`、`action`、`status`。

审计入库流程（基于现有 `AuditService.record` 与已有审计端点）：

```mermaid
flowchart TD
    Start["接收 POST /api/control"] --> Validate["校验 device 与 action"]
    Validate --> SendCmd["调用 IngestService.send_command"]
    SendCmd --> Ack{"收到确认?"}
    Ack -- "否" --> Timeout["504 command acknowledgement timeout"]
    Ack -- "是" --> Audit["写入审计记录 actor=who"]
    Audit --> Success["200 ok"]
    Validate -->|MQTT 不可用| Broker503["503 Broker unavailable"]
```

**图表来源**
- [server/app.py:241-283](../../../../server/app.py#L241-L283)
- [server/audit.py:6-11](../../../../server/audit.py#L6-L11)
- [server/db.py:239-266](../../../../server/db.py#L239-L266)

由于 `/api/control` 不存在，客户端应优先调用已实现的 `POST /api/cmd`。

**小节来源**
- [server/app.py:241-283](../../../../server/app.py#L241-L283)
- [server/audit.py:6-11](../../../../server/audit.py#L6-L11)

---

### `GET /api/reports/daily`

聚合过去 N 天的历史遥测与设备状态，并持久化到 `daily` 表。

- **HTTP 方法**：`GET`（实际路由为 `/api/report/daily`，参见下方说明）
- **URL 模式**：源代码中为 `/api/report/daily`
- **认证角色**：启用认证时至少要求 `guest`
- **Query 参数**：

| 参数 | 类型 | 默认值 | 约束 |
|---|---:|---:|---|
| `days` | integer | 7 | 1–31 |

- **成功响应**：数组，每一项代表一天。

| 聚合字段 | 类型 | 含义 |
|---|---:|---|
| `date` | string | ISO 日期 |
| `tmax` | number | 当日最高温度 |
| `tmin` | number | 当日最低温度 |
| `humAvg` | number | 湿度均值（四舍五入取整） |
| `light_min` | integer | 当日灯光累计分钟数 |
| `lightH` | number | 当日灯光累计小时数（保留 1 位小数） |
| `irrig` | integer | 当日灌溉次数 |
| `alarms` | integer | 当日告警数 |

输出包含填充为零的空日期序列，并在完成后通过 `upsert_daily` 持久化。

关于文档标题所列 URL `/api/reports/daily`：源码中没有复数路径，实际实现为单数 `/api/report/daily`。如果调用方强制需要 `/api/reports/daily`，则需自行反向代理或自定义路由适配。

```mermaid
flowchart TD
    Q["接收 days 参数"] --> Range["计算起始日到结束日"]
    Range --> Telemetry["查询 daily_telemetry_aggregates"]
    Range --> State["查询 lights/fert 状态行"]
    Range --> AlarmCount["查询 alarm_counts_between"]
    Telemetry --> Aggregate["累积 tmax/tmin/hum 统计"]
    State --> LightIrrig["累计灯时长和灌溉次数"]
    AlarmCount --> Merge["合并 alarms 计数"]
    Aggregate --> Output["生成每日记录"]
    LightIrrig --> Output
    Merge --> Output
    Output --> Persist["upsert_daily 持久化"]
    Persist --> Return["返回 JSON 数组"]
```

**图表来源**
- [server/reports.py:33-122](../../../../server/reports.py#L33-L122)

可能的错误：
| 条件 | 状态码 | detail |
|---|---:|---|
| `days` 不是整数 | 422 | days must be an integer |
| `days` 超出范围 | 422 | days must be between 1 and 31 |

示例：

curl：
```bash
curl -H "Authorization: Bearer GUEST_TOKEN" \
     "http://localhost:8080/api/report/daily?days=7"
```

fetch：
```javascript
const url = "http://localhost:8080/api/report/daily?days=7";
const resp = await fetch(url, {
  headers: { "Authorization": "Bearer GUEST_TOKEN" }
});
const data = await resp.json();
```

**小节来源**
- [server/app.py:345-351](../../../../server/app.py#L345-L351)
- [server/reports.py:10-122](../../../../server/reports.py#L10-L122)

---

### `GET /api/reports/summary`（推断）

代码库中未实现 `/api/reports/summary` 或其变体。依据 `ReportService` 已有能力，最合理的语义是从 `daily` 聚合结果进一步计算全局摘要。以下描述为推断规范：

- **HTTP 方法**：`GET`（推断）
- **URL 模式**：`/api/reports/summary`（推断）
- **角色**：`guest` 及以上（推断）
- **Query 参数**：可复用 `days=1..31`
- **成功响应 Schema（推断）**：

| 字段 | 类型 | 含义 |
|---|---:|---|
| `periodStart` | string | 起始日期 |
| `periodEnd` | string | 结束日期 |
| `days` | integer | 天数 |
| `avgTempMax` | number | 区间最高温度的平均值 |
| `avgTempMin` | number | 区间最低温度的平均值 |
| `avgHumidity` | number | 区间平均湿度均值 |
| `totalLightHours` | number | 总灯光小时数 |
| `totalIrrigation` | integer | 总灌溉次数 |
| `totalAlarms` | integer | 总告警数 |

- **空数据**：仍可返回零填充摘要对象，而非 404。
- **参数错误**：沿用 422。

此段不依赖任何尚未实现的处理器，因此作为兼容性参考而非已验证实现。

**小节来源**
- [server/reports.py:33-122](../../../../server/reports.py#L33-L122)

---

### `GET /api/alarms`

获取最近 N 条告警。

- **HTTP 方法**：`GET`
- **URL 模式**：`/api/alarms`
- **认证角色**：`guest` 及以上
- **Query 参数**：

| 参数 | 类型 | 默认值 | 约束 |
|---|---:|---:|---|
| `limit` | integer | 50 | 1–500 |

- **响应 200 Schema**：array[object]，每条记录包含 `ts`、`level`、`msg`。
- **空数据**：返回 `[]`。

curl：
```bash
curl -H "Authorization: Bearer GUEST_TOKEN" \
     "http://localhost:8080/api/alarms?limit=20"
```

fetch：
```javascript
const resp = await fetch(
  "http://localhost:8080/api/alarms?limit=20",
  { headers: { "Authorization": "Bearer GUEST_TOKEN" } }
);
console.assert(resp.ok, "预期 200");
console.log(await resp.json()); // 可能是 []
```

错误分支：
| 条件 | 状态码 |
|---|---:|
| 未认证 | 401 |
| 访客访问写端点 | 403 |
| 查询超范围以外的非法输入 | 通常为 422（由 FastAPI 自动校验） |

**小节来源**
- [server/app.py:357-360](../../../../server/app.py#L357-L360)
- [server/db.py:87-112](../../../../server/db.py#L87-L112)

---

### `GET /api/audit`

查看审计日志。

- **HTTP 方法**：`GET`
- **URL 模式**：`/api/audit`
- **认证角色**：`guest` 及以上（因为只读 GET）
- **Query 参数**：

| 参数 | 类型 | 默认值 | 约束 |
|---|---:|---:|---|
| `limit` | integer | 50 | 1–500 |
| `action` | string | 可选 | 最长 128 |

- **响应 200 Schema**：array[object]，包含 `ts`、`who`、`action`、`detail`。
- **空数据**：返回 `[]`。

curl：
```bash
curl -H "Authorization: Bearer GUEST_TOKEN" \
     "http://localhost:8080/api/audit?limit=50&action=config.import"
```

fetch：
```javascript
const params = new URLSearchParams({ limit: 50, action: "config.import" });
const resp = await fetch(`http://localhost:8080/api/audit?${params}`, {
  headers: { "Authorization": "Bearer GUEST_TOKEN" }
});
console.log(await resp.json());
```

**小节来源**
- [server/app.py:470-472](../../../../server/app.py#L470-L472)
- [server/audit.py:6-11](../../../../server/audit.py#L6-L11)
- [server/db.py:239-266](../../../../server/db.py#L239-L266)

---

### `POST /api/config/import`

整体导入 YAML/JSON 配置文档，并可选更新规则、重载服务和边界阈值。

- **HTTP 方法**：`POST`
- **URL 模式**：`/api/config/import`
- **认证角色**：`admin`（推断；导入会影响运行期服务）
- **Content-Type**：`application/json`
- **Request Body**：整个待导入的配置文档对象。

允许顶层字段：

| 字段 | 类型 | 说明 |
|---|---:|---|
| `schemaVersion` | integer | 当前仅支持 `1` |
| `site` | string | 站点标识，1–128 字符，不允许 `/+#\x00` |
| `broker` | object | MQTT 配置；host 非空且不超过 255 字符；port 为 1–65535 |
| `wecom_webhook` | string | 企业微信回调地址 |
| `expected_devices` | array[string] | 期望设备列表，必须非空、字符串去重且不含危险字符 |
| `thresholds` | object | 阈值对象 |
| `alarm_dedup_s` | integer | 0–604800 |
| `webhook_timeout_s` | float | 0.1–60 |
| `command_timeout_s` | float | 0.1–5 |
| `rules` | array | 可选；同步传入并再次校验规则 |

重要校验规则：
- 根必须是对象。
- `schemaVersion` 不等于 1 时报错。
- 未知字段将被拒绝。
- `broker.password` 可传 `***`，表示“保持原值”。
- `wecom_webhook` 为 `***` 时表示保持原值。
- `thresholds.temp_high`：-50 至 100。
- `thresholds.hum_high`：0 至 100。
- `thresholds.co2_high`：0 至 10000。
- 所有时间相关阈值有严格上下界。
- `rules` 若存在，会经由规则存储模块二次校验。

成功时响应 200：

| 字段 | 类型 | 含义 |
|---|---:|---|
| `ok` | boolean | `true` |
| `reloaded` | boolean | 指示已成功重载服务 |
| `site` | string | 最终应用后的站点标识 |

常见失败：

| 原因 | 状态码 | detail 特征 |
|---|---:|---|
| schemaVersion 不支持 | 422 | unsupported schemaVersion |
| 未知字段 | 422 | unsupported configuration fields |
| site 非法 | 422 | site contains invalid MQTT characters |
| expected_devices 重复或缺失 | 422 | expected_devices...invalid/duplicates |
| thresholds 越界 | 422 | thresholds.x must be >=/<= ... |
| rules 校验失败 | 422 | rule validation error |
| 运行时导入失败 | 500 | configuration import failed: ... |

curl：
```bash
curl -X POST -H "Authorization: Bearer ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d @import-config.json \
     http://localhost:8080/api/config/import
```

fetch：
```javascript
const resp = await fetch("http://localhost:8080/api/config/import", {
  method: "POST",
  headers: {
    Authorization: "Bearer ADMIN_TOKEN",
    "Content-Type": "application/json"
  },
  body: JSON.stringify(yourConfigDocument)
});
if (resp.status === 200) {
  console.log(await resp.json());
} else {
  console.error(resp.status, await resp.text());
}
```

**小节来源**
- [server/app.py:385-416](../../../../server/app.py#L385-L416)
- [server/config_store.py:15-169](../../../../server/config_store.py#L15-L169)

---

### `GET /api/backup/export`、`POST /api/backup/export`（推断）

当前仓库提供命令行导出工具 `python server/backup.py export`，但没有 FastAPI 路由暴露备份下载。以下 REST 行为是根据现有 CLI、manifest、文件大小限制及 restore 逻辑推导出的参考设计。

#### 推断行为概述

- **导出目标**：ZIP 归档，包含清单和服务器配置文件、规则、数据库快照及可选边缘配置。
- **文件格式**：`greenhouse-p3-backup`，version 1。
- **WAL 处理**：CLI 使用 `database_snapshot` 通过 SQLite backup API 拷贝数据库并执行 `PRAGMA integrity_check`，确保一致性，而不是简单复制正在写入的文件。
- **YAML/YAML 打包**：`config.yaml` 与 `edge-config.yaml`（可选）直接加入 ZIP。
- **数据库大小限制**：最大约 1 GiB。
- **其他成员大小限制**：最大约 16 MiB（manifest、config、rules）。

| 请求字段 | 必需 | 说明 |
|---|---:|---|
| `config_path` | 是 | config.yaml 路径 |
| `rules_path` | 是 | rules.json 路径 |
| `db_path` | 否 | SQLite 数据库路径，未传时使用配置中的 db_path |
| `edge_config_path` | 否 | 可选边缘配置路径 |

成功响应 200：

| 字段 | 类型 | 含义 |
|---|---:|---|
| `ok` | boolean | `true` |
| `output` | string | 生成的 ZIP 绝对路径 |
| `bytes` | integer | ZIP 文件大小 |

错误分支：
| 条件 | 状态码 | detail |
|---|---:|---|
| 缺少文件 | 422 或 500 | database not found 等 |
| 规则无效 | 422 | rule validation error |
| manifest 过大或格式不支持 | 422 | backup is missing / too large / unsupported |
| 数据库完整性检查失败 | 422/500 | backup database failed integrity_check |
| 任意 I/O 或校验异常 | 500 | backup export failed: ... |

注意：当前代码没有 `/api/backup/export` 处理器。该 API 只能被视为“参考扩展”，实现时必须复用 `backup.validate_archive`、`backup.database_snapshot` 和 ZIP 构建逻辑，以避免直接复制 SQLite WAL。

**小节来源**
- [server/backup.py:1-200](../../../../server/backup.py#L1-L200)

---

## 请求到响应时序总览

```mermaid
sequenceDiagram
    participant Client as "客户端"
    participant App as "FastAPI /app.py"
    participant Auth as "AuthService /auth.py"
    participant Ingest as "IngestService"
    participant DB as "Database /db.py"
    participant Reports as "ReportService"
    participant ConfigStore as "ConfigStore"
    participant Audit as "AuditService"
    
    Client->>App: "GET /api/overview"
    App->>Auth: "identify(token)"
    Auth-->>App: "Identity(admin/guest/anonymous)"
    App->>Ingest: "latest_env / latest_devices"
    Ingest-->>App: "遥测与设备缓存"
    App->>DB: "latest_alarms(50)"
    DB-->>App: "告警数组"
    App-->>Client: "200 overview"
```

**图表来源**
- [server/app.py:217-239](../../../../server/app.py#L217-L239)
- [server/app.py:285-315](../../../../server/app.py#L285-L315)
- [server/auth.py:19-45](../../../../server/auth.py#L19-L45)

## 依赖关系分析

```mermaid
graph TB
    App["FastAPI 路由<br/>app.py"] --> Auth["AuthService<br/>auth.py"]
    App --> Ingest["IngestService<br/>ingest.py"]
    App --> Alarms["AlarmService<br/>alarms.py"]
    App --> Reports["ReportService<br/>reports.py"]
    App --> ConfigStore["ConfigStore<br/>config_store.py"]
    App --> Audit["AuditService<br/>audit.py"]
    App --> DB["SQLite 封装<br/>db.py"]
    Alarms --> DB
    Reports --> DB
    Audit --> DB
    ConfigStore --> Rules["RulesStore<br/>rules_store.py"]
```

**图表来源**
- [server/app.py:16-25](../../../../server/app.py#L16-L25)

耦合与职责：
- `app.py` 负责 HTTP 契约、参数校验和生命周期装配。
- `auth.py` 仅维护 token 映射和安全判断。
- `db.py` 封装 WAL 并发读写与常用 SQL 查询。
- `reports.py` 专注本地日级聚合。
- `config_store.py` 提供文档校验与原子写入。
- `audit.py` 抽象审计写入入口。
- `backup.py` 是独立部署/恢复工具，目前未在 REST 中开放。

**小节来源**
- [server/app.py:16-25](../../../../server/app.py#L16-L25)
- [server/config_store.py:15-169](../../../../server/config_store.py#L15-L169)

## 性能与一致性说明

- SQLite 使用一个串行 writer 线程和独立的 WAL reader 连接；API 读操作不会阻塞 MQTT 写入。
- 报告聚合会对 `lights` 和 `fert` 的设备状态变化做跨 midnight 分段累计。
- 数据库 PRAGMA 启用了 `journal_mode=WAL`、`synchronous=NORMAL`，并设置 `busy_timeout=10000`。
- WebSocket 端点用于实时推送，不在本参考范围内，但与 overview 共享 IngestService 的内存缓存。

**小节来源**
- [server/db.py:1-60](../../../../server/db.py#L1-L60)
- [server/reports.py:58-111](../../../../server/reports.py#L58-L111)

## 故障排查指南

| 现象 | 检查要点 | 对应代码位置 |
|---|---|---|
| 401 未认证 | 检查 Authorization、X-Auth-Token、query token；确认 ADMIN_TOKEN/GUEST_TOKEN 或 `auth.enabled` | [server/app.py:217-239](../../../../server/app.py#L217-L239)、[server/auth.py:19-45](../../../../server/auth.py#L19-L45) |
| 403 权限不足 | guest 尝试 POST/PUT 等非安全方法 | [server/app.py:229-236](../../../../server/app.py#L229-L236) |
| 422 参数错误 | check Query/BODY 校验逻辑 | [server/app.py:241-283](../../../../server/app.py#L241-L283)、[server/reports.py:33-40](../../../../server/reports.py#L33-L40) |
| 422 配置导入失败 | 查看 config_store.validate_document 返回的 ConfigValidationError | [server/config_store.py:27-169](../../../../server/config_store.py#L27-L169) |
| 500 配置导入失败 | 运行时 reload 或原子写入异常 | [server/app.py:406-416](../../../../server/app.py#L406-L416) |
| 503 MQTT Broker 不可用 | 检查 MQTT host/port/username/password | [server/app.py:260-266](../../../../server/app.py#L260-L266) |
| 504 命令确认超时 | 检查边缘设备是否响应 on/off/toggle | [server/app.py:267-274](../../../../server/app.py#L267-L274) |
| 空告警 | 数据库中尚无 alarm 记录或 limit 太小 | [server/db.py:87-112](../../../../server/db.py#L87-L112) |
| 空日报 | 历史数据尚未写入或 days 范围内无采样 | [server/reports.py:58-122](../../../../server/reports.py#L58-L122) |

## 结论

- `/api/overview`、`/api/alarms`、`/api/audit`、`/api/config/import` 已在 `app.py` 中实现，可直接作为集成依据。
- `/api/report/daily` 真实路由为单数 `/api/report/daily`；`/api/reports/summary` 目前不存在。
- `/api/control` 不存在，但 `POST /api/cmd` 实现了相同的核心语义；审计记录通过 `AuditService.record` 写入 SQLite 的 `audit` 表。
- `/api/backup/export` 当前只提供命令行实现；REST 出口应复用其 WAL 一致性与 ZIP 打包逻辑。
- 认证体系由 `auth.py` 管理，支持 `admin`、`guest` 两类角色，并受中间件统一保护。