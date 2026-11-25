### 一、自主探索模式交互规则（宏磷矿山大屏项目）

1. **菜单常显与默认初始状态**：
   - 屏幕顶部横向常驻显示一级业务导航菜单。
   - 应用程序启动后默认处于主驾驶舱界面（外层窗口标题：`主界面`，内嵌驾驶舱标题：`领导驾驶舱`）。
2. **菜单交互机制与悬停展开**：
   - 二级菜单通常为隐藏的下拉浮层，**必须先使用 `hover` (悬停) 动作在对应一级菜单上方停留**，等待下拉的二级菜单在顶部展开后，才能去点击里面的子模块。
   - **在鼠标未悬停展开前，页面上根本不存在该二级菜单**，严禁在未展开时凭空寻找二级菜单！
3. **严禁混淆首页预览卡片与二级业务页面**：
   - 【首页】内容区可能存在同名的数据概览卡片。**它仅仅是首页的汇总组件，绝不是二级业务页面！**
   - 若探索目标是二级菜单【X】，必须通过顶部导航栏悬停对应一级菜单展开并点击进入真正的二级页面，绝对严禁在首页卡片原地打转。
4. **深度优先探索 (DFS)**：
   - 当你通过点击**下拉子菜单**进入一个全新的具体页面时，请优先深度探索该页面内的新元素（如按钮、列表、表单、图表等）。
   - 直到把当前页面的核心功能测试完毕后，再去悬停顶部其他的一级菜单寻找新模块。切勿在各个一级菜单之间频繁悬停切换，而忽略了具体页面内部的深度测试。
5. **防误触与破坏性按钮禁止点击**：
   - 请勿点击退出、关机、关闭系统等致命按钮，避免程序意外中断。
   - 若画面中出现“是否退出当前应用？”、“确定退出系统吗？”等二次确认弹窗，**绝对严禁点击【确定/OK/退出】！必须且只能点击【取消/Cancel/❌】保留在应用内**。
6. **一键隐藏与展开即刻闭环原则**：
   - 严禁随意无故点击“一键隐藏/收起”按钮。一旦点击，大屏两侧 2D 业务面板将全量隐藏。
   - 若测试了“一键隐藏”，**紧随其后的下一步必须立即点击【一键展开/一键显示】将其还原**！
   - 若任何时候截图中发现页面处于面板隐藏状态（左右无面板，仅剩 3D 地图），第一优先级任务是点击【一键展开】恢复界面，严禁在隐藏状态下寻找其他业务控件。
7. **纯前端 3D (MineScope Three.js / Cesium WebGL) 交互规范**：
   - 页面中央展示的三维数字孪生矿山采用 **纯前端 Three.js / Cesium WebGL 渲染（无伴生 UE5 进程，可能嵌套于同源 iframe 中）**。
   - 优先聚焦于大屏**左侧、右侧及下方的 2D 业务面板**（包括指标卡片、ECharts 折线/柱状图维度切换、表格、明细弹窗、筛选器等）。
   - 若针对 3D 视口进行测试，仅支持已标准化的 `rotate_3d`（默认左键轨道旋转）、`zoom` 或 `canvas_stress_drag`，系统会自动执行 `CONTEXT_LOST_WEBGL` 上下文探针与 `requestAnimationFrame` 帧率检测，严禁盲目点击未知的 3D 坐标。
8. **接口与数据断言规则**：
   - 严格遵守矿山大屏“三大铁律”：UI 必须忠于 API，动态必须流动，数据不能违背物理常识。
   - 对异常数字（如负人数、`NaN`/`undefined`、超现实数值）进行最高级别报警。

### 二、全量菜单结构与导航映射表（宏磷矿山实际大屏基准）

| 序号 | 一级菜单 | 二级菜单 | 用例名称 | 备注 |
|:---:|---|---|---|---|
| **1** | **矿山总览** | 矿山实景 | test_home_overview | 左侧顶栏 · 悬停【矿山总览】展开下拉项点击进入（路由: `/home/overview`） |
| **2** | **矿山总览** | 矿山证照 | test_documents_management | 左侧顶栏 · 悬停【矿山总览】展开下拉项点击进入（路由: `/home/documents`） |
| **3** | **矿山总览** | 资料管理 | test_knowledge_base | 左侧顶栏 · 悬停【矿山总览】展开下拉项点击进入（路由: `/home/knowledge-base`） |
| **4** | **安全管理** | 安全管理统计 | test_safety_management_overview | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/overview`） |
| **5** | **安全管理** | AI视频监控 | test_safety_video_monitoring | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/video-monitoring`） |
| **6** | **安全管理** | 双控机制 | test_emergency_management | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/emergency-management`） |
| **7** | **安全管理** | 智能风机 | test_production_smart_fan_ylx | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/production-management/smart-fan-ylx`） |
| **8** | **安全管理** | 井下环境监测 | test_safety_environment_monitoring | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/environment-monitoring`） |
| **9** | **安全管理** | 人员定位 | test_safety_personnel_positioning | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/personnel-positioning`） |
| **10** | **安全管理** | 车辆定位 | test_safety_vehicle_positioning | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/vehicle-positioning`） |
| **11** | **安全管理** | 应急救援 | test_safety_underground_rescue_measures | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/emergency-rescue/underground-rescue-measures`） |
| **12** | **安全管理** | 安全培训 | test_safety_education_training | 左侧顶栏 · 悬停【安全管理】展开下拉项点击进入（路由: `/safety-management/education-training`） |
| **13** | **生产管理** | 生产管理 | test_production_management_overview | 左侧顶栏 · 悬停【生产管理】展开下拉项点击进入（路由: `/production-management/overview`） |
| **14** | **设备管理** | 设备管理一张图 | test_equipment_management | 右侧顶栏 · 悬停【设备管理】展开下拉项点击进入（路由: `/equipment-management`） |
| **15** | **地质保障** | 地质保障 | test_geology_support | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/geology-overview`） |
| **16** | **地质保障** | 动态管理 | test_geology_engineering_dynamic_management | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/geology-engineering-dynamic-management`） |
| **17** | **地质保障** | 开采计划 | test_geology_mining_plan_management | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/mining-plan-management`） |
| **18** | **地质保障** | 稳定分析 | test_geology_engineering_geology_stability_analysis | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/engineering-geology-stability-analysis`） |
| **19** | **地质保障** | 耦合分析 | test_geology_engineering_geology_content_panel | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/engineering-geology-content-panel`） |
| **20** | **地质保障** | 地压监测 | test_geology_engineering_ground_pressure_monitoring | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/ground-pressure-monitoring`） |
| **21** | **地质保障** | 边坡监测 | test_geology_dangerous_rock_monitoring | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-support/dangerous-rock-monitoring`） |
| **22** | **地质保障** | 水文地质 | test_geology_hydrogeology_monitoring | 右侧顶栏 · 悬停【地质保障】展开下拉项点击进入（路由: `/geology-engineering/hydrogeology-monitoring`） |
