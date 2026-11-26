# Blender 三维模型与 GLB 资产管线

<cite>
**本文引用的文件**   
- [温室模型/README.md](file://温室模型/README.md)
- [build_greenhouse.py](file://温室模型/build_greenhouse.py)
- [build_equipment_v2.py](file://温室_model/build_equipment_v2.py)
- [render_views.py](file://温室_model/render_views.py)
- [export_glb.py](../../../../tools/export_glb.py)
- [embed_glb.mjs](../../../../tools/embed_glb.mjs)
- [scene3d.js](../../../../src/scene3d.js)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查](#故障排查)
9. [结论](#结论)
10. [附录：完整工作流与版本注意事项](#附录完整工作流与版本注意事项)

## 引言

本项目为“草莓大棚智慧温室”的三维资产管线：用 Blender Python 脚本参数化生成连栋圆拱薄膜温室的结构、设备与材质，再用 Three.js 在浏览器中展示交互式 3D 场景。整个流程分为两个阶段：

| 阶段 | 工具与产物 | 主要职责 |
|---|---|---|
| 建模与材质 | `build_greenhouse.py`、`build_equipment_v2.py` | 从几何参数和照片描述生成 `.blend` 集合、材质和对象 |
| 导出与嵌入 | `export_glb.py`、`embed_glb.mjs`、`scene3d.js` | 把 Blender 几何导出为 GLB；把二进制转 base64 注入前端；浏览器内加载内嵌资源并驱动动画 |
| 效果图渲染 | `render_views.py` | 批量按相机名称渲染多张 PNG 效果图 |

该设计的关键目标是：**前端不需要单独访问 `assets/greenhouse.glb`**。二进制通过 Node.js 工具转成 base64 字符串写入全局变量，再由 `scene3d.js` 中的 Base64 缓冲区直接构建 GLTF 场景。这样，即使只打开单页演示或存在较严格的网络 / `file://` 访问限制，也能显示完整的温室三维模型和设备动画。

```mermaid
flowchart TD
    A["调整 greenhouse 参数<br/>（跨数、檐高、构件断面）"] --> B["运行 build_greenhouse.py<br/>生成 v1 .blend 基础场景"]
    C["补充实拍设备与传感器坐标"] --> D["运行 build_equipment_v2.py<br/>叠加智慧设备层 v2"]
    B --> E["导出 greenhouse.glb"]
    D --> E
    E --> F["运行 embed_glb.mjs<br/>导出 window.__GLB_B64"]
    G["Three.js 页面初始化"] --> H["scene3d.js 读取全局 GLB base64"]
    H --> I["解析 GLB 对象树"]
    I --> J["定位设备热区<br/>设置初始颜色"]
    J --> K["播放顶开窗旋转、风机加速、遮阳展开、LED 点光动画"]
```

[无图示来源：本图为管线概念示意，未直接映射单个源文件的语法结构]

**本节引用说明**  
- 总体目标、v1/v2 模型关系与渲染命令参见 [温室模型/README.md:1-90](file://温室模型/README.md#L1-L90)。

**Section sources**
- [温室模型/README.md:1-90](file://温室模型/README.md#L1-L90)

## 项目结构

仓库中与 3D 资产直接相关的文件可划分为三类：

| 类别 | 路径 | 作用 |
|---|---|---|
| 参数化结构脚本 | `温室_model/build_greenhouse.py` | 依据轴网、跨度、矢高、构件断面生成钢结构、水槽、基础、薄膜、外遮阳等集合 |
| 智慧设备脚本 | `温室_model/build_equipment_v2.py` | 基于 v1 模型添加栽培、水肥、环控、监测、气象站等设备 |
| 渲染脚本 | `温室_model/render_views.py` | 使用 Cycles CPU 渲染器按多个相机名称输出 PNG |
| GLB 导出脚本 | `智能系统-演示/tools/export_glb.py` | 从 v2 .blend 打开并导出剔除部分集合后的 GLB |
| Base64 嵌入工具 | `智能系统-演示/tools/embed_glb.mjs` | 将 GLB 转为 base64，写入 `assets/glb_b64.js` 的全局变量 |
| Three.js 运行时 | `智能系统-演示/src/scene3d.js` | 加载内嵌 GLB、放置设备热区、根据状态执行 3D 动画 |

```mermaid
graph TB
    subgraph "Blender 建模"
        BG["build_greenhouse.py<br/>结构参数化"]
        BE["build_equipment_v2.py<br/>智慧设备叠加"]
        RV["render_views.py<br/>批量渲染"]
    end

    subgraph "资产产出"
        V1["草莓大棚-温室参数化模型-v1.blend"]
        V2["草莓大棚-智慧温室-v2.blend"]
        GLB["assets/greenhouse.glb"]
        JS["assets/glb_b64.js<br/>window.__GLB_B64"]
    end

    subgraph "前端运行时"
        SC["scene3d.js<br/>Three.js 场景"]
        HTML["浏览器页面"]
    end

    BG --> V1
    V1 --> BE --> V2
    V2 --> GLB
    GLB --> JS
    JS --> SC --> HTML
    RV -->|"PNG 截图"| HTML
```

**图示来源**
- [build_greenhouse.py:1-50](file://温室_model/build_greenhouse.py#L1-L50)
- [build_equipment_v2.py:1-40](file://温室_model/build_equipment_v2.py#L1-L40)
- [render_views.py:1-30](file://温室_model/render_views.py#L1-L30)
- [export_glb.py:1-37](../../../../tools/export_glb.py#L1-L37)
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)
- [scene3d.js:1-40](../../../../src/scene3d.js#L1-L40)

**Section sources**
- [build_greenhouse.py:1-50](file://温室_model/build_greenhouse.py#L1-L50)
- [build_equipment_v2.py:1-40](file://温室_model/build_equipment_v2.py#L1-L40)
- [render_views.py:1-30](file://温室_model/render_views.py#L1-L30)
- [export_glb.py:1-37](../../../../tools/export_glb.py#L1-L37)
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)
- [scene3d.js:1-40](../../../../src/scene3d.js#L1-L40)

## 核心组件

### 温室基础场景：`build_greenhouse.py`

该脚本是连栋圆拱薄膜温室的参数化骨架。它不依赖美术手工建模，而是根据一组顶部 `PARAMS` 计算整体尺寸：

- 9 跨 × 8 m = 72 m 长度方向
- 14 间距 × 4 m = 56 m 进深方向
- 檐高约 3.0 m、矢高约 4.0 m，脊高约 7.0 m
- 立柱、拱架、檩条、水槽、独立基础、顶开窗宽度及角度等都在参数内定义

实现要点：

1. **工厂重置与单位设置**：调用 Blender API 读入工厂默认场景并把单位设为米。
2. **集合管理**：用统一函数创建集合，如钢结构、水槽、基础、薄膜、外遮阳、设备门窗、场地、相机灯光等。
3. **材质系统**：用 Principled BSDF 节点设置基础色、金属度、粗糙度、透明度；对 PO 薄膜和外遮阳网使用半透明属性；地面材质还加入了噪声纹理和颜色渐变。
4. **批量几何构造器**：内部提供累加顶点/面片的批处理对象，支持：
   - 方块体用于基础、门斗等块状物体
   - 线段四角截面生成任意方向的方管构件
   - 沿折线路径扫掠拱形截面
   - 四边面片用于薄膜和遮阳网
5. **参数化循环**：根据跨数和间数生成 150 根立柱、135 榀拱架，以及通长水槽与基础。

```mermaid
classDiagram
    class 参数配置 {
        +span : 数值
        +n_spans : 数值
        +bay : 数值
        +n_bays : 数值
        +eave_h : 数值
        +rise : 数值
        +col : 数值
        +member : 数值
        +gutter_w : 数值
        +found : 三元组
        +vent_w : 数值
        +vent_deg : 数值
    }

    class 批量构造器 {
        +box()
        +seg()
        +sweep()
        +plane()
        +build()
    }

    class 材质工厂 {
        +mat()
        +钢构件
        +薄膜PO
        +外遮阳网
        +基础混凝土
        +夹芯板
    }

    参数配置 --> 批量构造器 : "传入跨度、跨度数量"
    材质工厂 --> 批量构造器 : "赋予几何材质"
```

**图示来源**
- [build_greenhouse.py:15-60](file://温室_model/build_greenhouse.py#L15-L60)
- [build_greenhouse.py:80-140](file://温室_model/build_greenhouse.py#L80-L140)
- [build_greenhouse.py:160-200](file://温室_model/build_greenhouse.py#L160-L200)

**Section sources**
- [温室模型/README.md:24-48](file://温室模型/README.md#L24-L48)
- [build_greenhouse.py:1-60](file://温室_model/build_greenhouse.py#L1-L60)

### 设备几何体：`build_equipment_v2.py`

该脚本在已存在的 v1 模型基础上叠加第二层智慧设备。它与 v1 保持相同的几何坐标系和尺寸常量，然后打开 `草莓大棚-温室参数化模型-v1.blend`，新建集合并写入设备对象。

主要新增集合与对应功能如下：

| 集合或分类 | 包含内容 | 运行时意义 |
|---|---|---|
| 09-栽培系统 | 高架槽、A 字腿、吊挂轨道、定植盆、基质、滴灌带 | 视觉背景；当前主要用于展示实际生产布局 |
| 10-水肥系统 | 横管、阀门、水肥一体机 | 可通过“水肥机”设备标识驱动材质颜色变化 |
| 11-环控设备 | 负压风机、湿帘、内遮阳幕、顶开窗传动、电机 | 对应旋转、展开、开关等关键 3D 动画 |
| 12-监测植保 | 孢子捕捉仪、虫情测报灯、风吸式杀虫灯 | 作为监控类热区，用于标识设备位置 |
| 13-控制气象 | 环境控制柜、棚外气象站 | 作为运行状态展示点 |
| 14-室内杂项 | 基质袋等环境细节 | 丰富渲染效果 |

关键点：

- **先打开 v1 再写 v2**：避免破坏原始结构模型。
- **重复材质工厂**：为设备白壳、不锈钢、风机叶轮、湿帘、绿色内遮阳、控制柜、触摸屏等定义专用材质。
- **复用批量构造器**：圆柱用于风机轮毂，线段用于管道，方块用于设备外壳，面片用于遮罩和地布。
- **坐标与行数**：栽培行在每跨三个纵向位置上布置，但第 3 跨改为吊挂盆栽区，不参与常规高架槽网格。

```mermaid
flowchart TD
    A["打开 v1 .blend"] --> B["建立设备集合"]
    B --> C["搭建 09 栽培系统"]
    C --> D["搭建 10 水肥系统"]
    D --> E["搭建 11 环控设备"]
    E --> F["搭建 12 监测植保设备"]
    F --> G["搭建 13 控制与气象站"]
    G --> H["保存为 v2 .blend"]
```

**图示来源**
- [build_equipment_v2.py:1-40](file://温室_model/build_equipment_v2.py#L1-L40)
- [build_equipment_v2.py:120-180](file://温室_model/build_equipment_v2.py#L120-L180)

**Section sources**
- [温室模型/README.md:5-22](file://温室模型/README.md#L5-L22)
- [build_equipment_v2.py:1-40](file://温室_model/build_equipment_v2.py#L1-L40)

### 效果图渲染：`render_views.py`

渲染脚本面向 Blender 命令行模式，用于批量产出静态效果图。典型用法是先关闭某些集合，再以不同相机名称逐次渲染。

行为摘要：

| 输入选项 | 默认值 | 作用 |
|---|---:|---|
| `--out` | `温室模型/效果图` | 输出 PNG 目录 |
| `--res` | `1280x720` | 渲染分辨率 |
| `--samples` | `64` | Cycles 采样数 |
| `--cams` | 空 | 指定逗号分隔的相机对象名 |
| `--hide` | 空 | 隐藏集合，例如结构图可隐藏薄膜和外遮阳 |
| `--view` | 空 | 更改视图变换或观察样式 |
| `--exposure` | 空 | 手动曝光 |
| `--blend` | v1 blend 路径 | 指定输入 .blend 文件 |

渲染流程如下：

```mermaid
flowchart TD
    S["命令行启动"] --> P["解析 --cams / --hide / --blend 等参数"]
    P --> O["打开 Blender 工程"]
    O --> H{"是否隐藏集合"}
    H -->|是| SetHide["设置集合 hide_render"]
    H -->|否| RenderCfg["设置 Cycles 参数"]
    SetHide --> RenderCfg
    RenderCfg --> N{"是否有相机名列表"}
    N -->|是| EachCam["遍历相机对象"]
    N -->|否| DefaultCams["使用鸟瞰/人视/内部/正立面"]
    EachCam --> R["渲染 PNG"]
    DefaultCams --> R
```

**图示来源**
- [render_views.py:1-30](file://温室_model/render_views.py#L1-L30)
- [render_views.py:30-56](file://温室_model/render_views.py#L30-L56)

**Section sources**
- [render_views.py:1-56](file://温室_model/render_views.py#L1-L56)

### GLB 导出：`export_glb.py`

该脚本是 Blender 到前端资产之间的桥梁。它的输入是 v2 .blend，输出是前端可直接解析的二进制 GLB 文件。

导出策略：

1. 以无头模式打开 v2 .blend。
2. 移除 “08-相机灯光” 中的所有对象，因为网页场景由 Three.js 自带光照和相机负责。
3. 删除 “05-外遮阳” 中包含中文“网”的对象，防止俯视图时外遮阳网完全遮挡温室内部。
4. 确保输出目录存在后，调用 glTF/GLB 导出接口，并启用 Y 轴向上、应用变换、导出为紧凑 GLB 格式。
5. 不导出相机和灯光，减少最终文件大小。

```mermaid
sequenceDiagram
    participant U as "维护者"
    participant B as "Blender"
    participant E as "export_glb.py"
    participant A as "assets/greenhouse.glb"

    U->>E: 执行 blender -b --python tools/export_glb.py
    E->>B: 打开 v2 .blend
    E->>B: 删除 08-相机灯光
    E->>B: 删除 05-外遮阳 中“网”对象
    B->>E: 场景可用
    E->>A: 调用 glTF/GLB 导出接口
    E->>U: 打印导出路径和文件大小
```

**图示来源**
- [export_glb.py:1-37](../../../../tools/export_glb.py#L1-L37)

**Section sources**
- [export_glb.py:1-37](../../../../tools/export_glb.py#L1-L37)

### 前端嵌入：`tools/embed_glb.mjs`

Node.js 工具读取刚生成的 GLB，将其转成 base64 字符串，再写成一个 JavaScript 文件，暴露全局变量 `window.__GLB_B64`。

原因有两个：

1. 避免单页演示依赖独立的 HTTP 资源请求。若前端通过 `fetch('assets/greenhouse.glb')` 加载，会受到跨域、服务器路由、部署打包路径等影响。
2. 允许通过更简单的本地方式打开单页原型，甚至在某些受限环境中仍然可用。

```mermaid
flowchart LR
    G["assets/greenhouse.glb<br/>二进制文件"] --> R["Node.js readFileSync"]
    R --> T["toString('base64')"]
    T --> W["writeFileSync 生成 glb_b64.js"]
    W --> X["window.__GLB_B64 = \"...\""]
```

**图示来源**
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)

**Section sources**
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)

### Three.js 运行时：`src/scene3d.js`

这是浏览器端的可视化引擎。它不做几何建模，而是加载已经导出的 GLB，并在其中找到特定命名的对象，把它们变成可控的动画部件和点击热区。

#### 设备热区

脚本维护了一个硬编码的热区数组，每个热区都有唯一 ID、显示名称、图标、BL/G 坐标和类型：

| 设备 ID | 名称 | 类型 | 主要交互 |
|---|---|---|---|
| `vents` | 顶开窗 | 动作型 | 开启时绕枢轴旋转 |
| `fans` | 负压风机 | 动作型 | 开启时增加转速 |
| `pad` | 湿帘 | 动作型 | 通常配合环控逻辑改变外观 |
| `shade` | 内遮阳 | 动作型 | 展开/收起 |
| `lights` | LED 补光 | 动作型 | 开启时变亮并增加点光源 |
| `fert` | 水肥机 | 动作型 | 运行态改变材质颜色 |
| `cabinet` | 控制柜 | 监控型 | 显示状态颜色 |
| `spore` | 孢子捕捉仪 | 监控型 | 显示监控数据提示 |
| `pest` | 虫情测报灯 | 监控型 | 同上 |
| `trap` | 杀虫灯 | 监控型 | 同上 |
| `weather` | 气象站 | 监控型 | 外部观测站点 |

热区位置来自模型坐标（Blender 的 x、z、-y），用于射线检测命中设备区域。

#### GLB 加载顺序

```mermaid
sequenceDiagram
    participant Page as "浏览器页面"
    participant Scene as "Scene3D.load()"
    participant Cache as "全局 base64"
    participant Loader as "GLTFLoader"
    participant Tree as "GLB 对象树"
    participant Anim as "buildAnim()"
    participant Markers as "buildMarkers()"

    Page->>Scene: new Scene3D(canvas, onPick)
    Scene->>Cache: 读取 window.__GLB_B64
    alt 全局变量存在
        Cache-->>Scene: Base64 字符串
        Scene->>Scene: atob 转二进制缓冲
    else 全局变量不存在
        Scene->>Scene: fetch('assets/greenhouse.glb')
    end
    Scene->>Loader: parse(buffer)
    Loader-->>Scene: gltf.scene
    Scene->>Tree: 遍历所有 Mesh 修改材质
    Scene->>Anim: 构建动画枢轴和可调对象
    Scene->>Markers: 构建点击热区
```

**图示来源**
- [scene3d.js:1-40](../../../../src/scene3d.js#L1-L40)
- [scene3d.js:40-120](../../../../src/scene3d.js#L40-L120)
- [scene3d.js:120-200](../../../../src/scene3d.js#L120-L200)

#### 材质与名称匹配

加载完成后，脚本遍历 GLB 对象树中的 Mesh，并根据材质名称子串进行着色调整：

- “场地”“散水”表面被压暗，突出主体。
- “室内地面”颜色更深。
- “基础”降低反射，提高粗糙度。
- “薄膜”“PO”调冷色、降低不透明度，使内部可见。
- “内遮阳”保持透明且关闭深度写入，避免遮挡其他热区和 UI。
- 外遮阳网保留较低不透明度，但在导出阶段已被过滤掉大多数“网”对象。

#### 动画与状态联动

脚本中的动画容器包含：

- `anim.vents`：顶开窗枢轴对象数组，索引与跨号对应，旋转时绕自身局部轴。
- `anim.fans`：风机叶轮枢轴对象数组，根据编号定位四个风机所在的 y/z 坐标。
- `anim.shade`：内遮阳幕单一 Mesh，通常用于缩放或位移表示展开/收起。
- `anim.lights`：LED 材质的克隆副本，加入自发光颜色和强度；同时额外创建若干个虚拟点光源，模拟棚内补光效果。

动画触发依赖外部状态（例如设备运行状态对象或用户交互）。由于脚本中还暴露了这些容器、摄像机控件、指针拾取等接口，上层业务逻辑可以在状态变更后：

1. 设置目标角度或目标大小；
2. 在渲染循环里插值过渡到目标；
3. 改变 Mesh 或材质的颜色、不透明度、自发光强度；
4. 更新热区的视觉状态标记。

```mermaid
flowchart TD
    S["设备状态变更"] --> M["匹配 anim.vents / anim.fans / anim.shade / anim.lights"]
    M --> R["插值更新旋转/缩放/亮度"]
    R --> C["渲染帧绘制"]
    C --> V{"热点拾取？"}
    V -->|是| H["高亮热区图标并回调 onPick"]
    V -->|否| C
```

**图示来源**
- [scene3d.js:40-120](../../../../src/scene3d.js#L40-L120)
- [scene3d.js:120-200](../../../../src/scene3d.js#L120-L200)

**Section sources**
- [scene3d.js:1-200](../../../../src/scene3d.js#L1-L200)

## 依赖关系分析

从建模到浏览器的完整依赖链如下：

```mermaid
graph LR
    P["PARAMS 几何参数"] --> G["build_greenhouse.py"]
    G --> B1["v1 .blend"]
    DevSrc["现场照片与设备清单"] --> E["build_equipment_v2.py"]
    B1 --> E --> B2["v2 .blend"]
    B2 --> X["export_glb.py"]
    X --> GLB["greenhouse.glb"]
    GLB --> J["embed_glb.mjs"]
    J --> JS["glb_b64.js"]
    JS --> T["scene3d.js"]
    T --> Browser["Three.js WebGL 渲染"]
```

**图示来源**
- [build_greenhouse.py:1-60](file://温室_model/build_greenhouse.py#L1-L60)
- [build_equipment_v2.py:1-40](file://温室_model/build_equipment_v2.py#L1-L40)
- [export_glb.py:1-37](../../../../tools/export_glb.py#L1-L37)
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)
- [scene3d.js:1-40](../../../../src/scene3d.js#L1-L40)

耦合性和内聚性评价：

- **建模脚本内聚度高**：`build_greenhouse.py` 和 `build_equipment_v2.py` 各自承担结构和设备的构建责任，并通过集合命名约定形成弱耦合。
- **GLB 导出脚本低耦合**：`export_glb.py` 仅关注集合名称和导出参数，不关心复杂几何逻辑，适合单独重跑。
- **前端运行时依赖对象和材质命名**：`scene3d.js` 通过正则表达式和名称包含关系查找设备对象，因此 Blender 侧改名字时需要同步更新 JS 匹配规则。
- **Base64 嵌入解耦文件路径**：前端不再强依赖 `assets/greenhouse.glb` 的网络可达性，降低了单页演示环境的部署复杂度。

潜在风险：

- 如果 Blender 导出对象名随版本变化，或 Three.js GLTFLoader 行为不同，可能需要重新校准命名匹配或导入方式。
- 过大的 base64 会增加首次载入体积；但对单次演示来说通常可以接受。
- 材质名称硬编码在 JS 中，若中文翻译变动需要两端同步。

**Section sources**
- [scene3d.js:120-200](../../../../src/scene3d.js#L120-L200)
- [export_glb.py:10-37](../../../../tools/export_glb.py#L10-L37)

## 性能考虑

### 建模阶段

- 使用批量化顶点累积，而不是每次添加小 Mesh，可减少临时对象数量。
- 外层结构采用简单立方体和线段扫掠，避免过多细分几何。
- 外遮阳网采用面片和透明材质，相比复杂实体更高效，也方便渲染裁剪。

### 导出阶段

- 删除不必要的相机和灯光集合能减少 GLB 元信息量。
- 去掉遮挡视线的“网”对象，既改善俯视图视觉效果，也避免浏览器渲染大量不可见透明面。
- 选择 GLB 而非 GLTF+BIN 分离格式，更适合单文件或内嵌场景。

### 前端阶段

- 页面限定像素比上限为 2，减少高分屏上的三角形开销。
- 雾效简化远景计算，同时提升画面氛围。
- 只对必要 Mesh 修改材质；不透明关闭 `depthWrite`，避免透明材质引起的重绘问题。
- Base64 解析为二进制缓冲后再交给 GLTFLoader.parse，避免二次序列化。

优化建议：

1. 当设备数量继续增加时，应优先给可动画对象建立明确的父级 Group，而不是多次遍历整棵树。
2. 对于频繁变化的材质，可以缓存 `clone()` 的结果，只在状态真正变化时替换。
3. 若将来启用实时视频或更多传感器标签，可将热点 UI 与 WebGL 画布解耦，改用 CSS2D 或 HTML Overlay。
4. 如果未来要支持更大温室或更细拓扑，可在导出前合并静态小部件，并使用 InstancedMesh，但需要相应扩展 `scene3d.js` 的动态更新逻辑。

[无来源说明：本章节为通用性能指导，不涉及具体代码片段对照]

## 故障排查

| 现象 | 可能原因 | 处理方法 |
|---|---|---|
| 浏览器无法看到三维温室 | GLB 没有正确生成或前端未读取全局变量 | 检查 `export_glb.py` 是否成功生成 `assets/greenhouse.glb`；检查是否运行 `embed_glb.mjs` 生成包含 `window.__GLB_B64` 的文件 |
| 双击 HTML 仍报错找不到 GLB | 页面尝试 `fetch('assets/greenhouse.glb')`，但没有正确的前端服务 | 确认已运行嵌入工具生成全局 Base64；或配置开发服务器正确代理 `/assets/greenhouse.glb` |
| 顶开窗不旋转 | Blender 中对象名不含预期命名格式，或 JS 中匹配正则失效 | 检查脚本中是否生成类似“顶开窗...”命名；确保 Three.js 中 `mesh.name` 仍可被正则匹配 |
| 风机叶轮不动 | 风机叶对象名称不是“风机叶轮-N”格式 | 调整 Blender 对象的名称，或在 `scene3d.js` 中更新匹配逻辑 |
| LED 灯点亮但棚内没变亮 | LED 材质自发光已开启，但没有点光源或未激活 | 确认 `anim.lampLights` 所代表的点光源强度是否随状态增加 |
| 内遮阳遮挡过多 | 透明材质深度写入导致渲染异常 | 确保脚本中对透明材质关闭 `depthWrite`，并保持其不透明度合理 |
| 新材质在浏览器看起来不对 | 材质名称判断分支不包含中文名，或颜色空间不匹配 | 在 `scene3d.js` 的材质遍历分支中添加新名称；如需颜色一致，建议使用 sRGB 输出或统一色调 |
| 渲染图片太暗或过曝 | Cycles 曝光或视图变换不正确 | 用 `--exposure` 调整；或使用预设视图变换参数 |
| 集合没有被隐藏 | 渲染选项中集合名称不完全匹配 | 使用完整集合名，例如 `04-薄膜`、`05-外遮阳` |

**Section sources**
- [render_views.py:10-56](file://温室_model/render_views.py#L10-L56)
- [export_glb.py:15-37](../../../../tools/export_glb.py#L15-L37)
- [embed_glb.mjs:1-7](../../../../tools/embed_glb.mjs#L1-L7)
- [scene3d.js:120-200](../../../../src/scene3d.js#L120-L200)

## 结论

这个管线通过三层职责分离实现了“参数化建模 → 标准 GLB 资产 → 浏览器可执行场景”：

- `build_greenhouse.py` 保证了温室基本尺寸和拓扑的可重复生成；
- `build_equipment_v2.py` 把真实生产中的设备叠加到同一坐标系下；
- `export_glb.py` 把 Blender 几何转换为前端可用的 GLB；
- `embed_glb.mjs` 用 base64 消除文件路径限制；
- `scene3d.js` 把静态模型变成有状态、可交互、可动画的智能温室演示。

这种设计特别适合以下场景：

- 快速验证三维布局和设备位置；
- 在资源受限环境下运行 single-page 演示；
- 把运行状态映射到直观的颜色、旋转和光源变化；
- 通过修改 Blender 参数和运行脚本，自动刷新整体现状。

## 附录：完整工作流与版本注意事项

### 一、从零开始的工作流

1. 打开 Blender 工程，确认 `build_greenhouse.py` 的顶部 `PARAMS`。
2. 运行命令生成基础结构：
   - 在命令行执行 Blender 并调用该脚本；
   - 这会生成 v1 基础场景。
3. 根据需要复现现场设备，更新 `build_equipment_v2.py` 的坐标与集合；
4. 运行设备脚本叠加 v2 层，得到 `草莓大棚-智慧温室-v2.blend`；
5. 运行 `tools/export_glb.py`，输出 `assets/greenhouse.glb`；
6. 运行 `tools/embed_glb.mjs`，输出 `assets/glb_b64.js`，其中包含 `window.__GLB_B64`；
7. 启动前端页面，让 `scene3d.js` 读取全局变量；
8. 刷新浏览器查看更新后的温室、设备热区与动画。

### 二、修改设备材质并再次发布

| 步骤 | 操作 | 目的 |
|---|---|---|
| 1 | 在 Blender 中修改材质节点的颜色、金属度、粗糙度或透明度 | 获得期望的设备外观 |
| 2 | 若几何形状变化，重新运行 `build_equipment_v2.py` | 确保 v2 .blend 反映最新几何 |
| 3 | 重新运行 `export_glb.py` | 覆盖旧版 GLB |
| 4 | 重新运行 `embed_glb.mjs` | 生成新的 Base64 全局变量 |
| 5 | 刷新浏览器 | 观察新的材质、名称匹配结果和动画 |
| 6 | 如发现热区错误，检查 `scene3d.js` 中的名称匹配与坐标 | 保持 Blender 对象名和 JS 正则一致 |

### 三、修改设备热区与动画

- 新增设备时，先在 `scene3d.js` 的热区数组中添加坐标和名称。
- 在 `build_equipment_v2.py` 中为该设备对象起一个稳定、可读的英文名或含特征的中文字段名。
- 如果在 GLB 加载后需要定位某个 Mesh，参考现有逻辑：
  - 通过名称包含条件判断；
  - 或通过 `pivot()` 把 Mesh 移动到具有合适旋转原点的 Group 中；
  - 在 `buildAnim()` 中记录对该 Mesh 或材质的引用；
  - 在动画循环中按需更新其属性。

### 四、Blender 版本差异提醒

- Python API、节点树、材质属性或导出插件在不同 Blender 大版本之间可能有变化，比如材质节点名称、BLEND_METHOD 或 GLTF 导出选项。
- 如果发现脚本报错：
  1. 首先尝试使用官方推荐版本的 Blender；
  2. 检查 `Principled BSDF` 节点是否存在所需输入键；
  3. 注意透明材质在不同版本中的混合模式和表面渲染方法；
  4. 如果 glTF 导出失败，检查导出格式、Y 轴方向和对象变换应用状态；
  5. 对比当前脚本与 Blender 文档中的最新 API。

### 五、性能优化建议汇总

- 控制 GLB 文件大小：删去相机、灯光和非可视装饰集合。
- 尽量减少一次性添加到场景的 Mesh 数量，使用批量化几何。
- 在前端限制像素比，并只在必要时重建纹理。
- 对于高频状态更新，避免每帧 clone 材质；只在变化时克隆并替换。
- 对透明材质谨慎使用深度写入，避免渲染顺序造成的闪烁。
- 若设备较多，可按集合分组管理热点，避免射线检测误命中地面或屋顶。

[无来源说明：本附录总结工作流和操作建议，已在正文各小节给出具体文件出处]