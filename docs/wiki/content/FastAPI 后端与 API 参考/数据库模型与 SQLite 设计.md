# 数据库模型与 SQLite 设计

<cite>
**本文引用的文件 **
- [server/db.py](../../../../server/db.py)
- [server/alarms.py](../../../../server/alarms.py)
- [server/audit.py](../../../../server/audit.py)
- [server/config_store.py](../../../../server/config_store.py)
- [server/rules_store.py](../../../../server/rules_store.py)
- [server/backup.py](../../../../server/backup.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构与数据层位置](#项目结构与数据层位置)
3. [核心表结构总览](#核心表结构总览)
4. [架构与并发模型](#架构与并发模型)
5. [详细表设计](#详细表设计)
6. [写入、报警与审计流程](#写入报警与审计流程)
7. [常用查询与聚合模式](#常用查询与聚合模式)
8. [依赖关系分析](#依赖关系分析)
9. [性能与 WAL 模式](#性能与-wal-模式)
10. [Schema 版本与扩展约定](#schema-版本与扩展约定)
11. [备份与迁移注意事项](#备份与迁移注意事项)
12. [故障排查](#故障排查)
13. [总结](#总结)

## 简介
该项目的后端使用单一进程内的 SQLite 数据库，承担环境遥测记录、设备状态追踪、报警记录、每日汇总和审计日志等职责。`server/db.py` 中的 `Database` 类既是 ORM 式封装，也是唯一的数据持久化入口：所有写入由一个后台写线程串行执行，而读操作通过一个独立连接进行，从而减少 MQTT 遥测写入对 API 读取的阻塞影响。

需要特别注意：文档目标中提到的“五张表”——History、Alarm、Audit、Config、Rules——在本项目中没有完全对应命名：
- 历史遥测主表是 `telemetry`，不是 `history`。
- 报警表在代码里名为 `alarms`（复数）。
- `daily` 表用于每日聚合，可理解为一种“历史摘要”。
- `config` 并没有数据库表；服务器配置以 YAML 文件形式由 `ConfigStore` 管理。
- `rules` 也没有数据库表；规则数组以 JSON 文件形式由 `RulesStore` 管理。

因此，实际数据库模型由以下表组成：`telemetry`、`device_state`、`alarms`、`daily`、`audit`；其中 `alarms`、`audit`、`daily`、`telemetry` 满足“告警/审计/历史/报警”语义需求，而配置与规则属于文件系统上的元数据。

## 项目结构与数据层位置
| 模块 | 主要职责 | 是否与数据库直接相关 |
|---|---|---|
| `db.py` | SQLite 连接、Schema、写队列、读写方法 | 是，核心数据层 |
| `alarms.py` | 阈值检测、离线告警、企业微信推送 | 通过 `db.insert_alarm` / `mark_alarm_delivered` 调用 |
| `audit.py` | 统一审计入口 | 通过 `db.insert_audit` 写入审计 |
| `config_store.py` | 验证并原子写入 `config.yaml` | 不写数据库，但校验字段受 `alarm_dedup_s` 等影响 |
| `rules_store.py` | 验证并原子写入 `rules.json` | 更新后写入审计 |
| `backup.py` | 导出/导入 ZIP 归档，含数据库快照 | 直接操作 SQLite 并通过 `sqlite_master` 检查必需表 |

```mermaid
graph TB
    App["业务服务"] --> DB["Database(db.py)"]
    App --> Alarms["AlarmService(alarms.py)"]
    App --> Audit["AuditService(audit.py)"]
    Alarms --> DB
    Audit --> DB
    App --> ConfigStore["ConfigStore(config_store.py)"]
    App --> RulesStore["RulesStore(rules_store.py)"]
    Backup["Backup(backup.py)"] --> DB
```

**图示来源**
- [server/db.py:1-60](../../../../server/db.py#L1-L60)
- [server/alarms.py:1-60](../../../../server/alarms.py#L1-L60)
- [server/audit.py:1-11](../../../../server/audit.py#L1-L11)
- [server/config_store.py:1-30](../../../../server/config_store.py#L1-L30)
- [server/rules_store.py:1-25](../../../../server/rules_store.py#L1-L25)
- [server/backup.py:1-40](../../../../server/backup.py#L1-L40)

**小节来源**
- [server/db.py:1-60](../../../../server/db.py#L1-L60)
- [server/backup.py:1-60](../../../../server/backup.py#L1-L60)

## 核心表结构总览

| 表名 | 业务含义 | 主键 | 索引 | 关键约束 | 建议清理策略 |
|---|---|---|---|---|---|
| `telemetry` | 环境与时序遥测点 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | `idx_telemetry_ts(ts)` | 各数值列为 `REAL`，可为空；时间列非空；安全模式和失配列表为附加扩展字段 | 按时间段保留最近 N 小时或最近 M 条记录 |
| `device_state` | 设备开关事件及最近状态 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | `idx_device_ts(device, ts)` | `ts`、`device` 非空；`on_` 为整型标志；`source` 可选文本 | 按设备和时间窗口清理 |
| `alarms` | 系统报警与通知结果 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | 无显式索引 | 默认未送达标记为 `delivered=0` | 定期归档后删除已送达历史；关注去重窗口 |
| `daily` | 按日聚合的环境和设备行为摘要 | `date TEXT PRIMARY KEY` | 无额外索引 | 日期为主键；汇总数值允许空值或零值 | 可按旧年度清理 |
| `audit` | HTTP、登录、命令、规则更新等操作审计 | `id INTEGER PRIMARY KEY AUTOINCREMENT` | `idx_audit_ts(ts)` | who/action/detail 均允许为空或默认值；detail 可能保存 JSON | 按时间范围滚动清理 |

注意：项目目标描述中的 `History` 在该实现中体现为 `telemetry`；`Alarm` 体现为 `alarms`；`Audit` 体现为 `audit`；`Config` 与 `Rules` 不在 SQLite 中创建表，而是由文件存储；`daily` 则充当“历史摘要表”。

**小节来源**
- [server/db.py:22-54](../../../../server/db.py#L22-L54)
- [server/backup.py:96-116](../../../../server/backup.py#L96-L116)

## 架构与并发模型

### 单写多读架构
`Database` 初始化时创建一个独立的只读 SQLite 连接和一个专用写线程：
1. 构造函数启动后台线程 `_writer_loop`。
2. 写请求包装成任务提交到 `queue.Queue`。
3. 写线程从队列取任务，串行执行 SQL。
4. 成功则提交事务并将 Future 设为结果；失败则回滚并将异常设为 Future 的结果。
5. 读操作在 `_read_lock` 下复用同一个只读连接执行查询。

这实现了：
- 写线程串行化所有插入、更新和批量 Upsert。
- 多个外部读者无需竞争写锁。
- API 读取不受高吞吐遥测写入严重阻塞。

```mermaid
stateDiagram-v2
    [*] --> 初始化
    初始化 --> 等待任务 : "启动写线程"
    等待任务 --> 执行写入 : "取出队列任务"
    执行写入 --> 提交事务 : "SQL 成功"
    执行写入 --> 回滚事务 : "抛出异常"
    提交事务 --> 等待任务 : "完成 Future"
    回滚事务 --> 等待任务 : "完成 Future"
    等待任务 --> [*] : "收到 None 结束信号"
```

**图示来源**
- [server/db.py:110-200](../../../../server/db.py#L110-L200)
- [server/db.py:201-240](../../../../server/db.py#L201-L240)

**小节来源**
- [server/db.py:80-200](../../../../server/db.py#L80-L200)
- [server/db.py:201-240](../../../../server/db.py#L201-L240)

## 详细表设计

### telemetry：时序遥测主表
| 列 | 类型 | 是否主键 | 是否为空 | 含义 |
|---|---|---|---|---|
| `id` | `INTEGER` | 是 | 否 | 自增主键 |
| `ts` | `TEXT` | 否 | 否 | ISO 格式时间戳 |
| `temp` | `REAL` | 否 | 可空 | 温度 |
| `hum` | `REAL` | 否 | 可空 | 湿度 |
| `lux` | `REAL` | 否 | 可空 | 光照强度 |
| `co2` | `REAL` | 否 | 可空 | CO₂ 浓度 |
| `moist` | `REAL` | 否 | 可空 | 土壤湿度 |
| `solar` | `REAL` | 否 | 可空 | 太阳辐射或相关指标 |
| `hour` | `REAL` | 否 | 可空 | 小时相关指标 |
| `stale` | `TEXT` | 否 | 可为空字符串 | 序列化后的失配/缺失状态列表 |
| `safe_mode` | `INTEGER` | 否 | 隐式默认？代码强制传入 `0` 或 `1` | 安全模式标志 |

索引：
- `idx_telemetry_ts(ts)`：面向时间区间查询。

数据类型说明：
- 所有数值字段都经 `_number` 处理：布尔值、非法浮点数会被转为空值。
- `stale` 用 JSON 数组保存，读取时解析回 Python 列表。
- `safeMode` 在入站数据中是布尔值，写入时转换为整数。

生命周期：
- 高频写入；查询多为最近时间窗口。
- 历史聚合由 `history` 函数按分钟、5 分钟、15 分钟、小时桶做平均值。
- 不建议让该表无限增长，需自行维护时间范围裁剪策略。

**小节来源**
- [server/db.py:22-26](../../../../server/db.py#L22-L26)
- [server/db.py:40-60](../../../../server/db.py#L40-L60)
- [server/db.py:220-255](../../../../server/db.py#L220-L255)
- [server/db.py:325-405](../../../../server/db.py#L325-L405)

### device_state：设备状态事件与最新状态
| 列 | 类型 | 是否主键 | 是否为空 | 含义 |
|---|---|---|---|---|
| `id` | `INTEGER` | 是 | 否 | 自增主键 |
| `ts` | `TEXT` | 否 | 否 | 时间戳 |
| `device` | `TEXT` | 否 | 否 | 设备名称 |
| `on_` | `INTEGER` | 否 | 隐式默认 0 | 开关状态，代码内部使用下划线后缀避免 Python 关键字冲突 |
| `source` | `TEXT` | 否 | 可空 | 来源信息 |

索引：
- `idx_device_ts(device, ts)`：支持按设备和时间检索。

生命周期：
- 通常每个设备频繁产生少量离散状态变化。
- 提供“最新设备状态”查询，通过自连接取每个设备的最大 `id`。
- 也支持按时间范围和条件设备获取完整事件序列。

设计注意点：
- 字段名 `on_` 是 SQLite 层面命名；返回给业务层的字典会映射成布尔值 `on`。
- 如果设备量很大且每设备仅关心最新值，可以考虑冗余一张“当前设备状态表”，否则应按时间和设备过滤查询。

**小节来源**
- [server/db.py:32-33](../../../../server/db.py#L32-L33)
- [server/db.py:247-260](../../../../server/db.py#L247-L260)
- [server/db.py:336-380](../../../../server/db.py#L336-L380)

### alarms：报警记录与送达状态
| 列 | 类型 | 是否主键 | 是否为空 | 默认值 | 含义 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | 是 | 否 | 无 | 自增主键 |
| `ts` | `TEXT` | 否 | 否 | 无 | 报警时间戳 |
| `level` | `TEXT` | 否 | 隐式 | 插入逻辑允许为空时使用 `info` | 级别 |
| `msg` | `TEXT` | 否 | 隐式 | 插入逻辑允许为空时转为空字符串 | 报警消息 |
| `delivered` | `INTEGER` | 否 | 否 | `0` | 是否已送达通知 |

行为特点：
- 插入前进行基于消息内容的短时间重复检测：相同 `msg` 在过去 `alarm_dedup_s` 秒内出现过则忽略。
- 已成功通知后，`mark_alarm_delivered` 将 `delivered` 更新为 1。
- `unhandled_alarms` 查询未送达的警告级或错误级报警。
- 本表没有显式索引；在高吞吐场景下可考虑 `(delivered, id DESC)` 或 `(ts, delivered)` 辅助索引。

业务含义：
- 不仅保存阈值超限报警，也保存边缘心跳离线、网络恢复等设备运行状态变化。
- 它是通知链路的前置事实源：先写库，再广播，最后异步发送 webhook，成功后标记已送达。

生命周期：
- 报警数量通常远小于遥测行数，但仍需要定期清理过期记录。
- “已完成送达”的记录可作为归档依据。

**小节来源**
- [server/db.py:34-42](../../../../server/db.py#L34-L42)
- [server/db.py:270-302](../../../../server/db.py#L270-L302)
- [server/alarms.py:60-150](../../../../server/alarms.py#L60-L150)
- [server/db.py:306-322](../../../../server/db.py#L306-L322)

### daily：每日汇总表
| 列 | 类型 | 是否主键 | 是否为空 | 含义 |
|---|---|---|---|---|
| `date` | `TEXT` | 是 | 否 | 日期字符串，作为主键 |
| `tmax` | `REAL` | 否 | 可空 | 最高温 |
| `tmin` | `REAL` | 否 | 可空 | 最低温 |
| `hum_avg` | `REAL` | 否 | 可空 | 平均湿度 |
| `light_min` | `INTEGER` | 否 | 通常为 0 | 低光时长或其他累计标志 |
| `irrig` | `INTEGER` | 否 | 通常为 0 | 灌溉次数或累计指标 |
| `alarms` | `INTEGER` | 否 | 通常为 0 | 当日报警数量 |

写入方式：
- 通过 `upsert_daily` 批量写入，使用 `INSERT ... ON CONFLICT(date) DO UPDATE`。
- 这意味着同一天可以多次写入，后一次覆盖前一天的汇总值。

生命周期：
- 一般由定时任务在每日结束后计算并提交。
- 该表适合长期保留，便于前端绘制月报、年报和仪表盘。

**小节来源**
- [server/db.py:38-41](../../../../server/db.py#L38-L41)
- [server/db.py:414-432](../../../../server/db.py#L414-L432)
- [server/db.py:433-444](../../../../server/db.py#L433-L444)

### audit：审计日志
| 列 | 类型 | 是否主键 | 是否为空 | 含义 |
|---|---|---|---|---|
| `id` | `INTEGER` | 是 | 否 | 自增主键 |
| `ts` | `TEXT` | 否 | 可空 | 审计时间戳 |
| `who` | `TEXT` | 否 | 可空 | 操作者，默认 `system` |
| `action` | `TEXT` | 否 | 可空 | 动作标识，如 `rules.update` |
| `detail` | `TEXT` | 否 | 可空 | 详细 JSON 或普通文本 |

索引：
- `idx_audit_ts(ts)`：按审计时间排序和筛选。

数据来源：
- `AuditService.record` 负责把 HTTP 请求、用户身份和操作动作写入审计表。
- 规则更新也主动通过 `insert_audit` 记录变更计数和发布结果。

约束与安全：
- `detail` 可能是 JSON 字符串，读取时会尝试解析；解析失败则保留原始值。
- 不应直接显示未经处理的审计细节给终端用户，尤其当 detail 包含敏感配置时。

生命周期：
- 审计记录需要保护但不一定全部长期保留；通常按保留期裁剪，例如保留近半年。

**小节来源**
- [server/db.py:45-50](../../../../server/db.py#L45-L50)
- [server/audit.py:1-11](../../../../server/audit.py#L1-L11)
- [server/rules_store.py:100-135](../../../../server/rules_store.py#L100-L135)
- [server/db.py:303-335](../../../../server/db.py#L303-L335)

### 关于 Config 与 Rules：它们不在数据库中
本项目没有 `config` 表和 `rules` 表：
- `config.yaml` 由 `ConfigStore` 校验、合并、原子写入。
- `rules.json` 由 `RulesStore` 校验、原子写入，并触发审计记录。
- `backup.py` 把这两个文件与数据库一起打包。

```mermaid
flowchart TD
    UpdateReq["配置或规则更新请求"] --> Validate["validate_document / RulesStore.validate"]
    Validate --> AtomicWrite{"写入临时文件并 fsync"}
    AtomicWrite --> ReplaceFile["原子替换目标文件"]
    ReplaceFile --> PublishBroker["尝试发布规则重载"]
    PublishBroker --> AuditRecord["记录 rules.update 审计"]
```

**图示来源**
- [server/config_store.py:90-169](../../../../server/config_store.py#L90-L169)
- [server/rules_store.py:60-135](../../../../server/rules_store.py#L60-L135)

**小节来源**
- [server/config_store.py:1-169](../../../../server/config_store.py#L1-L169)
- [server/rules_store.py:1-135](../../../../server/rules_store.py#L1-L135)
- [server/backup.py:42-70](../../../../server/backup.py#L42-L70)

## 写入、报警与审计流程

### 报警写入与送达流程
1. `AlarmService.alarm` 生成时间戳。
2. 调用 `Database.insert_alarm` 插入报警记录。
3. 若检测到短时重复消息，则丢弃。
4. 通过消息中心广播 `alarm` 事件。
5. 异步发送企业微信 webhook。
6. 成功时调用 `mark_alarm_delivered` 更新送达状态；失败则最多重试一次。
7. HTTP 成功仍可能因数据库更新失败而返回错误，但该错误不应再次触发 webhook 发送。

```mermaid
sequenceDiagram
    participant Ingest as "业务或服务"
    participant AlarmSvc as "AlarmService"
    participant DB as "Database"
    participant Hub as "消息中心"
    participant Push as "企业微信 Webhook"

    Ingest->>AlarmSvc: "评估阈值或离线状态"
    AlarmSvc->>DB: "insert_alarm(ts, level, msg)"
    DB-->>AlarmSvc: "alarm_id 或 None"
    AlarmSvc->>Hub: "广播 alarm 事件"
    AlarmSvc->>Push: "POST webhook"
    Push-->>AlarmSvc: "HTTP 成功"
    AlarmSvc->>DB: "mark_alarm_delivered(alarm_id)"
```

**图示来源**
- [server/alarms.py:60-150](../../../../server/alarms.py#L60-L150)
- [server/db.py:270-302](../../../../server/db.py#L270-L302)

**小节来源**
- [server/alarms.py:60-180](../../../../server/alarms.py#L60-L180)
- [server/db.py:270-302](../../../../server/db.py#L270-L302)

## 常用查询与聚合模式

### 历史遥测聚合
推荐使用 `Database.history(points, hours, step)`，支持的步长有：
- `1m`
- `5m`
- `15m`
- `1h`

它会对 `telemetry` 按时间桶做 `AVG`，并对 `None` 值保持 null 占位以便图表插值。

参考路径：
- [history 方法](../../../../server/db.py#L355-L405)

### 指定时间范围的原始遥测
- 使用 `all_telemetry_between(start_date, end_date)`。
- 要求日期格式为 `YYYY-MM-DD`。

参考路径：
- [all_telemetry_between](../../../../server/db.py#L407-L413)
- [_date_bounds](../../../../server/db.py#L65-L79)

### 设备状态
- `latest_devices()`：每个设备的最新状态。
- `state_rows_between(date_start, date_end, devices=None)`：时间段内完整事件序列。
- `device_state_before(ts, device)`：某个时间点之前某个设备的状态。

参考路径：
- [latest_devices](../../../../server/db.py#L336-L343)
- [state_rows_between](../../../../server/db.py#L381-L411)
- [device_state_before](../../../../server/db.py#L411-L418)

### 报警聚合
- `unhandled_alarms(limit)`：未送达的警告和错误报警。
- `alarm_counts_between(date_start, date_end)`：按日统计报警数量。
- `latest_alarms(limit)`：最近报警消息。

参考路径：
- [unhandled_alarms](../../../../server/db.py#L322-L335)
- [alarm_counts_between](../../../../server/db.py#L419-L432)
- [latest_alarms](../../../../server/db.py#L344-L354)

### 每日汇总
- `daily_rows(start, end)`：查询某段日期范围内的每日汇总。
- `upsert_daily(rows)`：批量按日期覆盖写入。

参考路径：
- [daily_rows](../../../../server/db.py#L433-L444)
- [upsert_daily](../../../../server/db.py#L414-L432)

由于接口已封装了大部分 SQL，建议优先调用这些方法而非直接拼接 SQL。对于自定义报表，应严格遵循现有列名和 `ts` 的时间格式 `%Y-%m-%dT%H:%M:%S`。

**小节来源**
- [server/db.py:306-444](../../../../server/db.py#L306-L444)

## 依赖关系分析

```mermaid
graph LR
    Telemetry["telemetry"] -- "被 history / all_telemetry_between 查询" --> ConsumerA["报表 / 图表服务"]
    DeviceState["device_state"] -- "被 latest_devices / state 查询" --> ConsumerB["设备控制面板"]
    Alarms["alarms"] -- "被 unhandled_alarms / alarm_counts 查询" --> ConsumerC["告警面板"]
    Daily["daily"] -- "被 daily_rows 查询" --> ConsumerD["日报看板"]
    Audit["audit"] -- "被 audit_rows 查询" --> ConsumerE["审计界面"]
    DB["Database(db.py)"] --- Telemetry
    DB --- DeviceState
    DB --- Alarms
    DB --- Daily
    DB --- Audit
```

**图示来源**
- [server/db.py:20-54](../../../../server/db.py#L20-L54)
- [server/db.py:306-444](../../../../server/db.py#L306-L444)

耦合要点：
- `telemetry` 与 `daily` 之间存在间接业务关联：后者通常以前者为输入做每日汇总。
- `alarms` 由 `AlarmService` 控制写入；其他模块不应直接绕过去重逻辑插入报警。
- `audit` 是对其他操作的旁路审计，不参与核心业务流程。
- `config` 和 `rules` 是文件系统依赖，但它们影响运行时参数，包括报警去重时间、阈值、规则动作等。

**小节来源**
- [server/db.py:20-54](../../../../server/db.py#L20-L54)
- [server/alarms.py:1-60](../../../../server/alarms.py#L1-L60)
- [server/audit.py:1-11](../../../../server/audit.py#L1-L11)
- [server/config_store.py:20-70](../../../../server/config_store.py#L20-L70)
- [server/rules_store.py:60-120](../../../../server/rules_store.py#L60-L120)

## 性能与 WAL 模式

### WAL 模式配置
读连接显式设置：
- `PRAGMA journal_mode=WAL`
- `PRAGMA synchronous=NORMAL`
- `PRAGMA busy_timeout=10000`
- `PRAGMA query_only=ON`

写连接也启用：
- WAL 模式
- `synchronous=NORMAL`
- `busy_timeout=10000`

### 对并发读的影响
WAL 模式下：
- SQLite 可同时供多个 reader 读取。
- 写入不会阻塞已有事务或查询。
- 读连接是隔离的，避免了 MQTT 持续写入阻塞 API 查询。

### 写入锁行为
尽管启用了 WAL：
- 同一时刻仍只有一个写事务获得写锁。
- 本项目还额外使用写线程队列将所有写入串行化。
- 写入顺序即 FIFO 队列顺序，有利于保证时序数据和去重一致性。

### 快速时序遥测的影响
- 每条遥测记录包含最多九个数值字段加 JSON 列表和安全模式字段，写入成本中等偏高。
- `ts` 上建有索引，但主键是 `id`；按 `ts` 查询会走 `idx_telemetry_ts`。
- 高频 INSERT 会产生 WAL、SHM 文件；备份流程会处理 WAL 和 SHM sidecar。
- `stale` 字段每次写都会做 JSON 序列化，应避免传入过大数组。
- 若未来遥测点增加，`telemetry` 表会越来越宽；建议新增点前评估写入量和查询选择性。

### 报警高吞吐的影响
- 报警去重需要对最近一段时间内相同消息扫描并排序取最新一条，存在 `WHERE msg=? AND ts>=? ORDER BY id DESC LIMIT 1` 的查询。
- 当前 `alarms` 没有针对 `msg`、`ts`、`id` 的组合索引，可能在海量报警下出现全表或大范围索引扫描。
- `mark_alarm_delivered` 使用 `id` 精确更新，性能较好。
- 建议在高吞吐生产环境中评估添加 `idx_alarms_msg_ts_id(msg, ts, id DESC)`，但要权衡写放大和存储空间。

```mermaid
flowchart TD
    Start["写入起点"] --> Queue["加入写队列"]
    Queue --> WriterLoop["写线程循环取出"]
    WriterLoop --> Serialize["串行执行 SQL"]
    Serialize --> Commit["提交事务"]
    Commit --> NotifyFuture["通知等待的 Future"]
    WriteError["异常"] --> Rollback["回滚事务"]
    Rollback --> NotifyError["Future 设置异常"]
```

**图示来源**
- [server/db.py:110-200](../../../../server/db.py#L110-L200)
- [server/db.py:201-240](../../../../server/db.py#L201-L240)

**小节来源**
- [server/db.py:80-130](../../../../server/db.py#L80-L130)
- [server/db.py:270-302](../../../../server/db.py#L270-L302)
- [server/backup.py:140-180](../../../../server/backup.py#L140-L180)

## Schema 版本与扩展约定

### 当前 Schema 管理方式
目前代码没有使用单独的 schema migration 表，也没有 `PRAGMA schema_version` 常量管理：
- Schema 定义放在模块级字符串 `SCHEMA`。
- `_initialize` 通过 `executescript(SCHEMA)` 在写连接上执行。
- 所有表使用 `CREATE TABLE IF NOT EXISTS`，这意味着旧库不会因为列不存在立即崩溃，但不会自动补新列。
- 没有 `ALTER TABLE` 迁移语句。

结论：
- 这是一种简单但脆弱的“应用冷启动建表”模式。
- 修改 `SCHEMA` 不会改变已有数据库的结构；运维必须显式运行迁移脚本或在部署过程中单独执行 `ALTER TABLE`。

### 推荐的版本管理改进
未来建议采用以下方式之一：
1. 使用 `PRAGMA application_id` 或 `application_version` 与迁移表组合。
2. 使用集中迁移脚本，首次部署时比较 `sqlite_master` 和期望 schema。
3. 在升级阶段同时检查 `telemetry`、`alarms`、`audit`、`daily` 是否有缺失列。

```mermaid
flowchart TD
    Deploy["部署开始"] --> CheckExists{"表是否存在"}
    CheckExists -->|是| CheckColumns{"是否需要新增列"}
    CheckExists -->|否| CreateTable["create table if not exists"]
    CheckColumns -->|需要| RunMigration["按版本号迁移"]
    CheckColumns -->|不需要| Ready["数据库可用"]
    RunMigration --> Ready
```

**图示来源**
- [server/db.py:110-120](../../../../server/db.py#L110-L120)
- [server/db.py:20-54](../../../../server/db.py#L20-L54)

### 扩展字段命名约定
虽然 `db.py` 中没有强制的列前缀规范，但可以从项目现状推导出良好实践：
- 业务数据字段保持清晰语义名，例如 `temp`、`hum`、`moist`。
- 新增遥测点应在 `TELEMETRY_POINTS` 白名单中同步注册，否则 `history` 查询会被拒绝。
- JSON 或兼容布尔转换字段可考虑 `_mode`、`_flag`、`_raw` 类后缀，例如当前已有的 `on_`、`stale`、`safe_mode`。
- 新增扩展字段时建议使用领域前缀区分来源：
  - 环境传感器：`env_xxx`
  - 设备控制器：`dev_xxx`
  - 平台扩展：`p2_xxx` 或 `gh_xxx`
- 不要在纯 Python 逻辑中使用数据库列名，尽量通过 `_telemetry_dict`、`_state_dict` 等方法映射。

**小节来源**
- [server/db.py:12-18](../../../../server/db.py#L12-L18)
- [server/db.py:35-54](../../../../server/db.py#L35-L54)
- [server/db.py:60-79](../../../../server/db.py#L60-L79)
- [server/db.py:255-260](../../../../server/db.py#L255-L260)

## 备份与迁移注意事项

### backup.py 的行为
- `database_snapshot` 打开源库和目标库并使用 `sqlite3.backup`，随后跑 `PRAGMA integrity_check`。
- `export` 将 `config.yaml`、`rules.json`、`database.sqlite` 以及可选 `edge-config.yaml` 打包进 ZIP，并使用 `sqlite3.backup` 生成一致快照。
- `validate_archive` 要求归档包含 manifest、配置文件、规则文件和数据库，且数据库必须包含 `telemetry`、`device_state`、`alarms`、`daily`、`audit` 五张表。
- `restore` 会识别 WAL/SHM 侧边文件并先行保存到 `.previous`，然后原子替换目标文件。

```mermaid
flowchart TD
    Export["export"] --> Snapshot["SQLite 备份"]
    Snapshot --> ZipArchive["写入 ZIP 归档"]
    ZipArchive --> DoneExport["输出备份文件"]

    Restore["restore"] --> Validate["验证清单和文件"]
    Validate --> SaveSidecars["复制并删除 WAL/SHM"]
    SaveSidecars --> AtomicReplace["原子替换目标文件"]
    AtomicReplace --> Success["恢复完成"]
```

**图示来源**
- [server/backup.py:60-116](../../../../server/backup.py#L60-L116)
- [server/backup.py:117-200](../../../../server/backup.py#L117-L200)

### 迁移注意事项
- 不要假设 `CREATE TABLE IF NOT EXISTS` 能修复缺失列。
- 修改 `SCHEMA` 后必须确认部署步骤中包含 `ALTER TABLE` 或迁移工具。
- 修改表后再恢复旧备份可能缺少新列，导致后续写入或查询失败。
- `daily` 使用 `ON CONFLICT(date) DO UPDATE`，迁移时要避免误删历史日期行。
- `alarm_dedup_s` 是由配置驱动的参数，不是数据库列；备份恢复不影响其历史数据的去重效果，只影响新报警的去重时间窗口。

**小节来源**
- [server/backup.py:60-116](../../../../server/backup.py#L60-L116)
- [server/backup.py:117-200](../../../../server/backup.py#L117-L200)
- [server/db.py:110-120](../../../../server/db.py#L110-L120)
- [server/db.py:414-432](../../../../server/db.py#L414-L432)

## 故障排查

### 常见错误来源
| 现象 | 可能原因 | 定位位置 |
|---|---|---|
| 写入失败并抛 Future 异常 | 写线程无法建立连接、SQL 错误或写队列关闭 | `db.py` 写循环与 `_submit` |
| API 读取卡顿 | 大量未提交事务或磁盘 IO 压力；WAL 文件膨胀 | WAL 与 sync 配置 |
| 报警重复 | `alarm_dedup_s` 太小或不同消息文本 | `insert_alarm` 去重逻辑 |
| 报警未送达却重复通知 | webhook 失败重试或数据库 `delivered` 更新失败 | `notify_alarm` 与 `mark_alarm_delivered` |
| 历史查询报不支持的点 | 新点未加入 `TELEMETRY_POINTS` 白名单 | `history` 方法 |
| 历史聚合缺少字段 | 对应数值列为 `NULL` | `telemetry` 数据结构 |
| 恢复后缺少列 | 备份来自旧 schema，部署未执行 ALTER | backup + schema 升级流程 |
| 备份校验失败 | 数据库缺少必需表或完整性检查失败 | `validate_archive` |

### 调试建议
- 先看 `unhandled_alarms` 是否堆积，判断告警推送是否受阻。
- 检查 `audit_rows` 中最近的 `rules.update`，确认规则变更是否成功。
- 若 `daily` 数据缺失，检查是否在预期时间范围内调用了 `upsert_daily`。
- 对高延迟查询优先考虑增加索引并缩小时间范围。
- 大表清理时应使用带 `ts` 或 `date` 的范围条件，避免全表扫描。

**小节来源**
- [server/db.py:270-335](../../../../server/db.py#L270-L335)
- [server/db.py:322-444](../../../../server/db.py#L322-L444)
- [server/backup.py:96-116](../../../../server/backup.py#L96-L116)

## 总结
本项目的 SQLite 数据模型围绕大棚监控的核心业务展开：`telemetry` 承载高频时序遥测，`device_state` 跟踪设备状态事件，`alarms` 保存报警事实，`daily` 存储每日聚合，`audit` 保存系统操作痕迹。真正的“配置”和“规则”通过文件持久化并由各自的 Store 做严格校验。

该设计的优势在于：
- 单写线程简化了事务、去重和审计。
- WAL 配合只读连接提升了读并发。
- `daily` 提供高效聚合视图。
- `backup.py` 把配置、规则和数据库纳入统一归档。

需要改进的重点是：
- Schema 版本管理较弱，缺少自动迁移。
- `alarms` 缺少针对高频去重查询的复合索引。
- `config` 和 `rules` 虽不出现在数据库表中，但在文档和维护中应与 schema 一起受控。
- 扩展现有表字段时应遵循一致的命名约定并维护 Python 解析器与 SQL 的一致性。