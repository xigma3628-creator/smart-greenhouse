# Web Push 推送骨架

<cite>
**本文引用的文件**   
- [push.py](../../../../server/push.py)
- [config.yaml](../../../../server/config.yaml)
- [app.py](../../../../server/app.py)
- [alarms.py](../../../../server/alarms.py)
- [db.py](../../../../server/db.py)
- [requirements.txt](../../../../server/requirements.txt)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构中与推送相关的部分](#项目结构中与推送相关的部分)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖与集成路径分析](#依赖与集成路径分析)
7. [最小可行集成步骤](#最小可行集成步骤)
8. [前端订阅与存储对象设计](#前端订阅与存储对象设计)
9. [启用 Web Push 的操作清单](#启用-web-push-的操作清单)
10. [安全要求与浏览器兼容性说明](#安全要求与浏览器兼容性说明)
11. [降级与回退行为](#降级与回退行为)
12. [故障排查](#故障排查)
13. [结论](#结论)

## 简介

`server/push.py` 是 P5 渐进式 Web 应用（PWA）的可选 Web Push 后端骨架。当前模块默认关闭，用于在外部网络可达、已安装 `pywebpush`、且配置了可用 VAPID 密钥对和浏览器订阅时，把告警推送到支持 Web Push 的设备。

仓库中已有如下关键事实：

- `config.yaml` 中 `push.enabled` 为 `false`。
- `app.py` 在启动时会加载 `PushService`，并把实例注入到告警服务。
- `AlarmService.alarm` 会在创建数据库告警、广播 WebSocket 事件后，调用 `PushService.notify_alarm`。
- `requirements.txt` 明确注释掉了 `pywebpush`，因为当前环境没有安装该库，也没有能连上的 FCM 端点。

因此，Web Push 是一个可独立启用的可选功能；即使不启用，也不会影响现有的 WebSocket alarm 广播和告警日志。

## 项目结构中与推送相关的部分

本节只看与 Web Push 骨架直接相关的文件：

| 文件 | 责任 |
| --- | --- |
| `server/push.py` | 定义 `PushService`，负责加载配置、管理本地订阅、调起 `pywebpush.webpush`、处理过期订阅清理。 |
| `server/config.yaml` | 提供 `push.enabled`、VAPID 公钥/私钥、Subject、存储路径、超时等配置。 |
| `server/app.py` | 启动阶段创建 `PushService` 并挂入 FastAPI 应用状态及告警流程。 |
| `server/alarms.py` | 生成告警后调用 `push.notify_alarm`，是目前 push 的主要发送触发点。 |
| `server/db.py` | 当前只维护 SQLite 表，未提供 `client.push.sub`；后续可按此风格扩展持久化表。 |
| `server/requirements.txt` | 列出运行时依赖，`pywebpush` 被注释，需要启用时再取消注释或单独安装。 |

```mermaid
graph TB
    App["FastAPI 应用<br/>server/app.py"] --> Alarms["告警服务<br/>server/alarms.py"]
    App --> Push["推送服务<br/>server/push.py"]
    Alarms -->|"notify_alarm"| Push
    Push --> Config["配置文件<br/>server/config.yaml"]
    Push --> Store["订阅存储文件<br/>server/data/push_subscriptions.json"]
    Push --> Pywebpush["pywebpush.webpush<br/>外部依赖"]
    Push --> FCM["FCM / Web Push 网关<br/>外部服务"]
```

**图示来源**
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [alarms.py:1-200](../../../../server/alarms.py#L1-L200)
- [push.py:1-200](../../../../server/push.py#L1-L200)

**章节来源**
- [push.py:1-40](../../../../server/push.py#L1-L40)
- [config.yaml:1-41](../../../../server/config.yaml#L1-L41)
- [app.py:1-200](../../../../server/app.py#L1-L200)
- [requirements.txt:1-5](../../../../server/requirements.txt#L1-L5)

## 核心组件

### `PushService`

`PushService` 是 Web Push 的核心类，承担以下职责：

- 从配置对象读取 `push.*` 字段，解析是否启用、VAPID 公钥与私钥、通知超时、订阅存储路径。
- 以 JSON 文件形式持久化订阅列表，最多保留最近 50 条。
- 对外暴露状态查询、订阅写入、按告警发送三个主要接口。
- 通过单线程线程池异步投递消息，避免阻塞主业务。
- 自动剔除返回 `404` 或 `410` 的失效订阅。

关键属性和方法映射如下：

| 名称 | 作用 | 重要参数 / 返回值 |
| --- | --- | --- |
| `enabled` | 是否启用 Web Push | 来源于 `push.enabled` |
| `subject` | VAPID claims 的 `sub` | 通常为用户或管理员邮箱地址 |
| `public_key` / `private_key` | VAPID 密钥对的 Base64 字符串 | 两者非空时才可能发送 |
| `timeout_s` | 每次 `webpush` 调用超时秒数 | 默认约 `5`，最小为 `1` |
| `status()` | 检查启用状态、VAPID、依赖、FCM | 返回布尔值和计数字典 |
| `subscribe(subscription)` | 校验并新增订阅 | 返回包含存储数量和 enabled 标志的对象 |
| `notify_alarm(alarm_id, data)` | 调度一次 Web Push 告警 | 无 pywebpush 或未启用时返回 `False` |
| `_deliver(alarm)` | 内部真正调用 `pywebpush.webpush` | 处理 404/410 并清理失效端点 |
| `close()` | 关闭线程池 | 不等待提交任务完成 |

```mermaid
classDiagram
    class PushService {
        +bool enabled
        +string subject
        +string public_key
        +string private_key
        +float timeout_s
        +Path path
        +dict subscriptions
        +status() dict
        +subscribe(subscription) dict
        +notify_alarm(alarm_id, data) bool
        -_deliver(alarm) void
        -_load() list
        -_save() void
        +close() void
    }
```

**图示来源**
- [push.py:41-187](../../../../server/push.py#L41-L187)

**章节来源**
- [push.py:41-187](../../../../server/push.py#L41-L187)

## 架构总览

整体流程是：**业务产生告警 → 告警服务写入数据库并广播 WebSocket → 如开启 Web Push，则异步推送到浏览器**。

```mermaid
sequenceDiagram
    participant Business as "业务层"
    participant Alarm as "AlarmService<br/>alarms.py"
    participant DB as "SQLite 数据库<br/>db.py"
    participant Hub as "WebSocket 广播 hub"
    participant Push as "PushService<br/>push.py"
    participant Worker as "线程池工作者"
    participant Pywp as "pywebpush.webpush"
    participant FCM as "Web Push 服务"

    Business->>Alarm: alarm(level, msg)
    Alarm->>DB: insert_alarm(ts, level, msg)
    Alarm->>Hub: broadcast{"type":"alarm","data":data}
    Alarm->>Push: notify_alarm(alarm_id, data)
    alt 已启用且有订阅
        Push->>Worker: _deliver(data)
        Worker->>Pywp: webpush(subscription, payload, vapid...)
        Pywp->>FCM: 发送推送请求
        FCM-->>Pywp: 响应状态码
        opt 404 或 410
            Worker->>Push: 标记端点失效并清理
        end
    else 未启用或缺配置
        Push-->>Alarm: False
    end
```

**图示来源**
- [alarms.py:120-175](../../../../server/alarms.py#L120-L175)
- [push.py:120-187](../../../../server/push.py#L120-L187)

**章节来源**
- [alarms.py:120-175](../../../../server/alarms.py#L120-L175)
- [push.py:120-187](../../../../server/push.py#L120-L187)

## 详细组件分析

### `PushService.__init__`：配置加载与初始化

构造方法从外层配置的 `push` 段读取：

- `enabled`：控制整个功能开关。
- `subject`：作为 VAPID claims 的邮件联系人，默认是示例邮箱。
- `vapid_public_key`、`vapid_private_key`：Base64 URL-safe 编码后的 VAPID 密钥。
- `subscriptions_path`：订阅存储文件路径，默认为 `server/data/push_subscriptions.json`。
- `timeout_s`：单次外网调用超时，强制至少 `1` 秒。
- 同时创建一个单 worker 的线程池，名称前缀为 `p5-push`，以减少并发访问和外部网络冲击。
- 立即加载现有订阅文件；如果文件损坏或不存在，会回退为空列表。

这个设计保证：即使首次运行没有订阅数据、或者没有启用 push，服务端也不会因为缺配置而崩溃。

**章节来源**
- [push.py:54-91](../../../../server/push.py#L54-L91)

### `_clean_subscription`：订阅对象校验

该函数把浏览器传过来的订阅转成受控数据结构。它要求：

| 字段 | 规则 |
| --- | --- |
| `endpoint` | HTTPS URL，长度不超过 2048。 |
| `keys.p256dh` | 必填 Base64 字符串，长度不超过 512。 |
| `keys.auth` | 必填 Base64 字符串，长度不超过 256。 |
| `expirationTime` | 可选时间字段，直接透传到存储对象。 |

如果传入的不是对象、缺少关键字段、或字段类型错误，会抛出 `ValueError`。`PushService.subscribe` 调用方可以捕获该异常，将错误返回给前端而不破坏订阅列表。

**章节来源**
- [push.py:41-53](../../../../server/push.py#L41-L53)

### `subscribe`：新增或替换订阅

订阅保存过程有简单的线程锁保护：

1. 清洗并验证订阅对象。
2. 删除同 `endpoint` 的旧记录，实现“覆盖写入”。
3. 追加新订阅。
4. 截断到最近 50 条。
5. 原子写入 JSON 文件。
6. 返回 `{ ok, stored, enabled }`。

这意味着当前存储形态不是关系型数据库，而是轻量 JSON 文件。若未来要迁移到 `client.push.sub`，应先在数据库定义表结构和读写接口，再让 `subscribe` 持久化到数据库，而非仅写 JSON。

```mermaid
flowchart TD
    Start(["收到 subscribe"]) --> Clean["校验并清洗订阅"]
    Clean --> Valid{"校验通过？"}
    Valid -->|否| Error["抛出 ValueError"]
    Valid -->|是| Lock["加锁"]
    Lock --> RemoveOld["移除相同 endpoint 的旧订阅"]
    RemoveOld --> Append["追加新订阅"]
    Append --> Trim["保留最近 50 条"]
    Trim --> Save["原子写入文件"]
    Save --> Count["计算数量"]
    Count --> Unlock["释放锁"]
    Unlock --> Return["返回存储结果"]
```

**图示来源**
- [push.py:107-126](../../../../server/push.py#L107-L126)

**章节来源**
- [push.py:92-106](../../../../server/push.py#L92-L106)
- [push.py:107-126](../../../../server/push.py#L107-L126)

### `notify_alarm` 与 `_deliver`：Web Push 发送流程

`notify_alarm` 是业务入口：

- 如果 push 未启用、没有已保存订阅、没有 VAPID 私钥或未安装 `pywebpush`，直接返回 `False`。
- 成功时把投递任务提交到线程池，避免阻塞告警主流程。
- 线程池提交失败时返回 `False`。

`_deliver` 内部执行实际发送：

- 构造一个带标题、级别、正文和时间戳的 JSON 负载。
- 对所有订阅逐个调用 `pywebpush.webpush`。
- 使用配置文件中的 `timeout_s`。
- 如果响应状态码为 `404` 或 `410`，记录失效端点并在下一次锁区间内清理。
- 其余异常都会记录警告日志。

```mermaid
flowchart TD
    Entry(["_deliver"]) --> Build["构建告警负载"]
    Build --> Iterate["遍历订阅列表副本"]
    Iterate --> Send["调用 pywebpush.webpush"]
    Send --> CheckCode{"状态码？"}
    CheckCode -->|404 或 410| MarkStale["记录失效端点"]
    CheckCode -->|其他| LogWarn["记录推送失败警告"]
    MarkStale --> Next["继续或结束"]
    LogWarn --> Next
    Next --> Cleanup{"有过期端点？"}
    Cleanup -->|是| Filter["过滤并持久化"]
    Cleanup -->|否| Done(["结束"])
    Filter --> Done
```

**图示来源**
- [push.py:128-187](../../../../server/push.py#L128-L187)

**章节来源**
- [push.py:128-187](../../../../server/push.py#L128-L187)

### `status` 与外部连通性检查

`status()` 返回一个便于诊断的字典：

| 字段 | 含义 |
| --- | --- |
| `enabled` | 配置是否启用 push。 |
| `vapid` | 公钥和私钥是否同时存在。 |
| `publicKey` | 当前配置的 VAPID 公钥值。 |
| `subscriptions` | 当前保存的订阅数量。 |
| `pywebpush` | Python 是否能找到 `pywebpush` 包。 |
| `fcm` | 是否能连接到 `fcm.googleapis.com:443`。 |

`_fcm_reachable` 只做最基础的 TCP 连接检测，不代表真正的 Web Push 协议可用，也不证明某个具体订阅有效。

**章节来源**
- [push.py:92-106](../../../../server/push.py#L92-L106)
- [push.py:188-200](../../../../server/push.py#L188-L200)

### VAPID 密钥生成辅助逻辑

模块中包含 `openssl` 子进程调用链，用于生成素曲线 `prime256v1` 的 ECDSA 私钥，并导出 DER 格式的私钥和公钥，最终转换为 Base64 URL-safe 字符串。这主要用于命令模式，例如：

- `python -m server.push init`：输出新的 VAPID 密钥对。
- `python -m server.push check`：检查密钥、存储、依赖和 FCM 连通性。

这些 CLI 能力说明模块本身具备完整的自检和初始化思路，但当前生产默认配置并未启用它。

**章节来源**
- [push.py:201-268](../../../../server/push.py#L201-L268)

## 依赖与集成路径分析

### 当前依赖状态

| 依赖 | 当前状态 | 说明 |
| --- | --- | --- |
| `fastapi`、`uvicorn` | 启用 | Web 服务器框架。 |
| `paho-mqtt` | 启用 | MQTT 客户端。 |
| `PyYAML` | 启用 | 加载配置。 |
| `pywebpush` | 禁用 | 行首注释掉；当前环境无可用 FCM 端点。 |

因此，即使把 `push.enabled` 改为 `true`，也不会真正发出 Web Push；`notify_alarm` 会在找不到 `pywebpush` 时记录警告并跳过。

**章节来源**
- [requirements.txt:1-5](../../../../server/requirements.txt#L1-L5)
- [push.py:137-150](../../../../server/push.py#L137-L150)

### 告警到推送的调用链

`AlarmService.alarm` 的工作顺序是：

1. 插入数据库告警。
2. 广播 WebSocket alarm 事件。
3. 调用 WeCom webhook。
4. 若设置了 push 实例，则调用 `push.notify_alarm`。

可见 Web Push 是附加通道，而不是唯一通道。它的成功与否不会影响 WebSocket 事件广播。

```mermaid
flowchart LR
    Threshold["阈值或离线判断"] --> Alarm["AlarmService.alarm"]
    Alarm --> DB["插入 alarms 表"]
    Alarm --> WS["WebSocket hub.broadcast"]
    Alarm --> Webhook["WeCom webhook"]
    Alarm --> PushTrigger["push.notify_alarm"]
    PushTrigger --> PushSend["pywebpush.webpush"]
```

**图示来源**
- [alarms.py:133-170](../../../../server/alarms.py#L133-L170)
- [push.py:128-153](../../../../server/push.py#L128-L153)

**章节来源**
- [alarms.py:120-175](../../../../server/alarms.py#L120-L175)

## 最小可行集成步骤

### 目标状态

- 配置文件启用 push。
- 配置正确的 VAPID 公私钥。
- Python 环境安装了 `pywebpush`。
- 浏览器成功订阅，后端保存到 `server/data/push_subscriptions.json`。
- 服务器能访问外部 Web Push 网关。
- 告警能通过 WebSocket 与 Web Push 两种方式接收。

### 第一步：启用并配置 VAPID 密钥

在 `server/config.yaml` 中：

- 把 `push.enabled` 设为 `true`。
- 填入可用的 `vapid_public_key` 和 `vapid_private_key`。
- 根据需要调整 `timeout_s`。
- 保持 `subscriptions_path` 指向可写入的文件路径。
- 确保 `subject` 是有效的联系邮箱。

当前文件中已经包含 VAPID 字段和默认值，但 `enabled` 为 `false`。

**章节来源**
- [config.yaml:15-28](../../../../server/config.yaml#L15-L28)
- [push.py:54-75](../../../../server/push.py#L54-L75)

### 第二步：安装 pywebpush

目前 `requirements.txt` 中这一行被注释。启用 Web Push 时应：

- 启用部署环境的网络。
- 安装 `pywebpush`。
- 确认 Python 能成功 `import pywebpush`。
- 如果部署机不能上外网，则不需要启用 Web Push，仍可使用 WebSocket 和 webhook。

**章节来源**
- [requirements.txt:1-5](../../../../server/requirements.txt#L1-L5)
- [push.py:137-146](../../../../server/push.py#L137-L146)

### 第三步：获取可用订阅并存入后端

后端当前只支持通过 `PushService.subscribe` 直接添加一个合法订阅对象。最小集成方式：

1. 前端 service worker 和 PWA manifest 完整可用。
2. 浏览器显示允许通知权限。
3. 前端获取 `subscription.endpoint`、`subscription.keys.p256dh`、`subscription.keys.auth`。
4. 把这些字段传给 `/api/client/push/sub` 类似的后端接口。
5. 后端调用 `PushService.subscribe`，把清洗后的对象存入 JSON 文件。
6. 检查 `status()` 中 `subscriptions` 数量是否增加。

当前项目中没有定义 `client.push.sub` 路由，这一步需要在 app 注册 API 路由并调用 `Application.state.push.subscribe`。

**章节来源**
- [push.py:107-126](../../../../server/push.py#L107-L126)

### 第四步：让告警事件接入 send

`push.py` 并没有独立的通用 `send(message)` 供报表接入；当前只有面向告警的 `notify_alarm`。接入推荐做法如下：

| 场景 | 建议接入位置 |
| --- | --- |
| 告警 | 已经在 `AlarmService.alarm` 中调用。 |
| 定时报表 | 新建一个统一的推送调度器，封装 `notify_alarm` 或扩展 `PushService`，把报表摘要包装成结构化负载。 |
| 手动通知 | 通过应用状态暴露 `push`，由管理接口调用其发送接口。 |

如果要复用现有结构，可以把报表也包装成类似告警的结构体，例如增加 `title`、`level`、`msg`、`ts` 等字段，然后交给同一个发送入口；不过需要注意，当前 `_deliver` 会把所有负载统一序列化为 `{ title, level, body, ts }`。

**章节来源**
- [alarms.py:133-170](../../../../server/alarms.py#L133-L170)
- [push.py:137-162](../../../../server/push.py#L137-L162)

## 前端订阅与存储对象设计

### 浏览器订阅对象

浏览器提供的 `PushSubscription` 至少包含：

| 字段 | 类型 | 后端期望 |
| --- | --- | --- |
| `endpoint` | 字符串 | HTTPS 地址，长度有限制。 |
| `keys.p256dh` | 字符串 | 客户端椭圆曲线公钥。 |
| `keys.auth` | 字符串 | 共享认证密钥。 |
| `expirationTime` | 数字或字符串 | 可选，用于表示订阅过期时间。 |

后端的清洗函数会去掉首尾空白、限制最大长度，并丢弃非法对象。

```mermaid
erDiagram
  PUSH_SUBSCRIPTIONS_JSON {
    array subscriptions
  }

  SUBSCRIPTION_ITEM {
    string endpoint
    object keys
    number expirationTime
  }

  KEYS {
    string p256dh
    string auth
  }

  PUSH_SUBSCRIPTIONS_JSON ||--o{ SUBSCRIPTION_ITEM : "数组项"
  SUBSCRIPTION_ITEM ||--|| KEYS : "包含"
```

**图示来源**
- [push.py:41-53](../../../../server/push.py#L41-L53)

### 后端临时存储与未来 `client.push.sub`

当前实现使用 JSON 文件，而非 SQLite。数据库脚本中没有 `client.push.sub` 建表语句。若将来迁移为数据库存储，建议遵循 `db.py` 现有的模式：

| 列名 | 类型 | 约束与说明 |
| --- | --- | --- |
| `id` | INTEGER PRIMARY KEY AUTOINCREMENT | 主键。 |
| `user_id` | TEXT | 绑定到用户或设备。 |
| `endpoint` | TEXT | HTTPS URL，唯一索引。 |
| `p256dh` | TEXT | Base64 字符串。 |
| `auth` | TEXT | Base64 字符串。 |
| `created_at` | TEXT | ISO 时间或时间戳。 |
| `updated_at` | TEXT | 最后更新时间。 |
| `expired` | INTEGER | 是否因 404/410 判定失效。 |

迁移时需考虑：

- `endpoint` 应设唯一约束，防止重复写入。
- 写入时需要幂等替换。
- 清理失效订阅时应走事务。
- 读多写少场景可沿用 `db.py` 的 reader/writer 分离策略。
- 仍需保留现有 JSON 文件的兼容逻辑，直到数据迁移完成。

当前代码不应被视为生产级用户级订阅持久化方案；它更像 P5 PWA 的最小骨架。

**章节来源**
- [db.py:18-63](../../../../server/db.py#L18-L63)
- [push.py:92-126](../../../../server/push.py#L92-L126)

## 启用 Web Push 的操作清单

| 序号 | 操作 | 风险或注意事项 |
| --- | --- | --- |
| 1 | 在 `config.yaml` 设置 `push.enabled: true` | 只在机器能访问外网且已安装 pywebpush 时生效。 |
| 2 | 配置有效的 VAPID 公钥与私钥 | 密钥丢失会导致只能生成新对，但不能继续向已有旧订阅发送。 |
| 3 | 配置有效的 `subject` | 这是 VAPID claims 中的联系人邮箱，不是浏览器通知来源邮箱。 |
| 4 | 安装 `pywebpush` | 当前 requirements 已被注释，需单独安装或启用依赖。 |
| 5 | 确保服务器可访问 fcm.googleapis.com 或其他支持的 Web Push 服务 | `status().fcm` 只做 TCP 测试。 |
| 6 | 实现前端 service worker 和 Web Push 订阅流程 | 必须使用 HTTPS 或通过 `localhost`。 |
| 7 | 实现后端 API 保存浏览器订阅对象 | 当前只有 `PushService.subscribe`，尚未提供对应路由。 |
| 8 | 触发告警验证推送 | 先用 WebSocket 确认报警仍在工作，再查看 Web Push。 |
| 9 | 观察清理过期订阅 | 404/410 会被自动清理，防止无效订阅堆积。 |

**章节来源**
- [config.yaml:15-28](../../../../server/config.yaml#L15-L28)
- [push.py:80-106](../../../../server/push.py#L80-L106)
- [push.py:150-187](../../../../server/push.py#L150-L187)

## 安全要求与浏览器兼容性说明

### 安全要求

Web Push 并不是简单的“后端发 HTTP 给手机”。它包含三层要求：

1. **HTTPS 或 localhost**  
   现代浏览器通常要求 service worker 和推送 API 运行在安全上下文中。部署在公网时必须是 HTTPS；开发环境可通过 `https://127.0.0.1` 或 `https://localhost`。

2. **浏览器授权**  
   用户必须在浏览器通知权限弹窗中明确允许。拒绝授权后无法获得有效订阅。

3. **VAPID 密钥对**  
   每个站点必须有唯一的 VAPID 公私钥。私钥保存在后端，公钥交给浏览器。推送消息会使用该密钥签名。

4. **外部网络可达**  
   服务器必须能访问浏览器所属的 Web Push 网关。仓库中的连通性检测目标是 Google FCM。

### 浏览器组合限制

仓库注释明确指出：

> 本机没有安装 pywebpush，也没有可达 FCM 端点，因此没有产生真实手机通知。

这表明本项目当前不在该工作站完成端到端 Web Push 验证。对于不同浏览器、操作系统和设备厂商，Web Push 的实现差异较大：

- iOS Safari 历史上不支持原生 Web Push，通常需要改用厂商方案。
- Android Chrome 通常基于 Firebase Cloud Messaging。
- 某些桌面浏览器只支持有限的推送能力。
- 企业代理、防火墙、反病毒软件可能阻断出站 443 或特定域名。

因此，不能假设“启用了 push.enabled”就能在所有移动设备上拿到通知。

**章节来源**
- [push.py:1-20](../../../../server/push.py#L1-L20)
- [push.py:188-200](../../../../server/push.py#L188-L200)

## 降级与回退行为

### 未启用 push

当 `push.enabled` 为 `false` 时：

- `notify_alarm` 直接返回 `False`。
- 不会检查 `pywebpush`。
- 不尝试连接外部 Web Push 服务。
- 不影响 WebSocket alarm 广播。
- 不影响 WeCom webhook。

这是本骨架的重要安全特性：缺失外部能力不会污染主告警链路。

### pywebpush 缺失

当 push 已启用但没有安装 `pywebpush`：

- 第一次遇到该情况时记录一条 warning。
- 后续不再重复报相同告警。
- `notify_alarm` 返回 `False`。

```mermaid
flowchart TD
    Notify["收到 notify_alarm"] --> Enabled{"enabled 为真？"}
    Enabled -->|否| Skip["返回 False"]
    Enabled -->|是| HasSubs{"有订阅和 VAPID 私钥？"}
    HasSubs -->|否| Skip
    HasSubs -->|是| Dep{"pywebpush 已安装？"}
    Dep -->|否| Warn["记录一次警告"] --> Skip
    Dep -->|是| Submit["提交线程池投递"]
    Submit --> Result["根据结果返回 True 或 False"]
```

**图示来源**
- [push.py:128-153](../../../../server/push.py#L128-L153)

**章节来源**
- [push.py:128-153](../../../../server/push.py#L128-L153)

### WebSocket alarm 仍是主通道

告警的核心通道仍然是数据库、hub 广播和 webhook。Web Push 是补充通知渠道，所以即使 Web Push 不可用、用户卸载应用、浏览器不支持或订阅过期，WS alarm 事件仍应正常可用。

当前 `AlarmService` 在广播后再发送 Web Push，因此 WS 广播不会因为 push 失败而受影响。

**章节来源**
- [alarms.py:133-170](../../../../server/alarms.py#L133-L170)

## 故障排查

### 已启用但收不到推送

请按以下顺序检查：

1. 确认 `push.enabled` 为 `true`。
2. 确认 `vapid_public_key` 与 `vapid_private_key` 均非空。
3. 确认 `pywebpush` 已成功安装。
4. 检查 `status().fcm` 是否为真。
5. 检查是否有订阅记录。
6. 确认浏览器已授予通知权限。
7. 检查服务器出口网络是否被封堵。

如果以上都通过但仍失败，应查看 Python 日志中的推送失败警告。`_deliver` 会对除 404/410 之外的异常记录详细日志。

**章节来源**
- [push.py:80-106](../../../../server/push.py#L80-L106)
- [push.py:150-187](../../../../server/push.py#L150-L187)

### 订阅被自动清理

如果日志中出现端点失效清理，常见原因是：

- 浏览器禁止通知。
- 应用卸载。
- 浏览器清除站点数据。
- Web Push 服务商返回 404 或 410。

此时后端会自动删除该订阅，需要前端重新发起订阅流程。

```mermaid
stateDiagram-v2
    [*] --> Saved
    Saved --> Active : "正常送达"
    Active --> Stale : "404 或 410"
    Stale --> Deleted : "清理订阅"
    Active --> Invalid : "其他网络或格式错误"
    Invalid --> NotSent : "保留订阅再次尝试"
```

**图示来源**
- [push.py:154-187](../../../../server/push.py#L154-L187)

**章节来源**
- [push.py:154-187](../../../../server/push.py#L154-L187)

### 配置正确但一直提示依赖缺失

这是因为 `requirements.txt` 中 `pywebpush` 被注释。仅在确认部署环境可以访问外网后，取消注释并重装依赖。不要为了绕过检查而修改 `importlib.util.find_spec` 的检查逻辑；它正是为了避免在无依赖时误报推送成功。

**章节来源**
- [requirements.txt:1-5](../../../../server/requirements.txt#L1-L5)
- [push.py:137-146](../../../../server/push.py#L137-L146)

## 结论

`server/push.py` 提供了结构清晰但 deliberately minimal 的 Web Push 骨架。它将：

- 配置驱动开关
- 校验并缓存浏览器订阅
- 在告警发生时异步投递
- 清理明显无效的订阅
- 在外部依赖不可用时优雅降级

目前它是一个“已准备好启用”但未启用的可选功能。最小可行集成的关键是：

- 配置 VAPID 密钥并启用 `push.enabled`。
- 安装 `pywebpush`。
- 在前端建立 service worker 和浏览器订阅。
- 在后端实现保存订阅对象的 API，最终使用 `PushService.subscribe` 和 `notify_alarm`。
- 始终把 WebSocket alarm 视为稳定回退，不要把 Web Push 当作告警的唯一通道。
- 明确 Web Push 不适用于所有浏览器和操作系统组合，尤其移动端差异显著。

这样既保留了项目的最小化设计，又为未来生产化订阅存储、报表推送和多通道告警预留了清晰的扩展点。