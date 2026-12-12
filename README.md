<p align="center">
  <img src="WinPulse.png" width="96" alt="WinPulse icon">
</p>

<h1 align="center">WinPulse</h1>

<p align="center">
  <b>可解释的 Windows 监控、诊断与可回滚操作</b><br>
  不承诺提升性能，不自动“优化”，不隐藏系统改动。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/vibe%20coding-AI%20assisted-8a2be2" alt="vibe coding">
</p>

> **Vibe coding 产物**
>
> 本项目的需求拆解、代码、测试和文档主要在 AI 辅助下迭代生成。它能运行、有测试覆盖，但不代表已经过专业安全审计或生产验证。涉及启动项、服务、电源计划等系统操作前，请自行审查代码和影响。

<p align="center">
  <a href="https://github.com/ximitesccc/WinPulse/releases"><img src="https://img.shields.io/badge/release-v1.0.0-1f6aa5" alt="release"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?logo=windows&logoColor=white" alt="Windows">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/PyQt6-6.x-41CD52?logo=qt&logoColor=white" alt="PyQt6">
  <img src="https://img.shields.io/badge/tests-59%20passing-2f6b46" alt="tests">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-2f6b46" alt="GPL-3.0"></a>
</p>

<p align="center">
  <img src="docs/screenshots/dashboard-top.png" alt="WinPulse 主页" width="100%">
</p>

## 功能亮点

- **主页一眼看清**：CPU、GPU、电源、温度、内存、硬盘六张状态卡。
- **历史趋势**：CPU/内存/磁盘、GPU 温度/显存、电池电量/健康度，可切换 1 小时到 30 天。
- **诊断快照**：保存当前状态、保存基线、对比两个快照和启动项/服务/任务变化。
- **可回滚操作**：启动项、服务启动类型、电源计划、内存建议、清理隔离区都有记录。
- **只读解释**：服务依赖、进程磁盘 I/O、网络连接、崩溃事件、温度/电池。
- **安全边界**：不做注册表清理、不限时“一键优化”、不自动切换电源计划、不结束进程。
- **左侧导航**：分组菜单，鼠标靠近展开、移开收起，页面仍保持独立。

## 历史趋势预览

<img src="docs/screenshots/history.png" alt="历史趋势" width="100%">

## 快速开始

### 方式一：下载 Release

1. 打开 [Releases](https://github.com/ximitesccc/WinPulse/releases)
2. 下载 `WinPulse-1.0.0.zip`
3. 解压后先创建本地环境：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

4. 双击 `WinPulse.exe`，或运行 `run_console.cmd` 查看调试输出。

> `WinPulse.exe` 是无控制台启动器，仍需要同目录下的 `.venv` 和源码；不是独立打包发行版。

### 方式二：从源码运行

```powershell
git clone https://github.com/ximitesccc/WinPulse.git
cd WinPulse
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launch_winpulse.pyw
```

## 项目原则

- 指标来源和采样间隔都有说明；
- 每个改变系统的操作都必须用户确认；
- 能回滚的写入 SQLite 备份，不能回滚的明确标记；
- 受保护的系统启动项只展示，不允许修改；
- 不做无法验证的“优化”。

---

## License

WinPulse is licensed under the **GNU General Public License v3.0 only**.

Copyright (C) 2026 ximitesccc.

See [LICENSE](LICENSE) for the full text. If you distribute modified versions, keep the source available under the same license.

## 0. 主动决策

### 0.1 GUI：PyQt6 + pyqtgraph（默认）

最初版本使用 CustomTkinter + matplotlib，理由是轻量、无 Qt 依赖。实际使用后，窗口拖动和列表滚动仍明显卡顿；排查发现两个问题叠加：

1. Tk/CustomTkinter 的控件和表格在大量子窗口、持续刷新下不够平滑；
2. 原采集器对每个进程调用 `psutil.Process.status()`，在 Windows 上会额外探测 suspend 状态，292 个进程耗时约 **1.5 秒/次**，并且每秒都在后台执行。

因此默认 GUI 已迁移到 **PyQt6 + pyqtgraph**：

- Qt 原生窗口/表格的拖动和滚动明显更顺畅；
- `QAbstractTableModel + QTableView` 不再每 2 秒重建所有表格项；
- 图表使用 pyqtgraph，并设置 `useOpenGL=True`（PyOpenGL）；
- 后台采集移除了昂贵的 `status()` 调用，进程采集从约 1.5 秒降到约 8 ms（缓存后）。

旧版 CustomTkinter 界面仍保留在 `winpulse/gui.py`，但不是默认入口，需要 `requirements-legacy.txt` 才能运行。

代价：PyQt6 + PyQtGraph + PyOpenGL 的安装体积比 Tk 版本大；在没有可用 OpenGL 驱动的机器上可设置 `WINPULSE_SOFTWARE_RENDER=1` 回退到软件渲染。

### 0.2 启动项：首版纳入“登录计划任务”，使用 PowerShell 结构化对象

纳入。枚举方式不是解析本地化的 `schtasks` 文本，而是：

- `Get-ScheduledTask` 读取任务；
- 只保留触发器中包含 `MSFT_TaskLogonTrigger` 的任务；
- 使用 `Disable-ScheduledTask` / `Enable-ScheduledTask` 切换状态；
- 任务名/路径通过环境变量传入固定 PowerShell 脚本，避免命令注入；
- 回滚时恢复扫描/修改前记录的原状态。

**重要例外：** `StartupApproved` 只管理 Run / Run32 / StartupFolder。计划任务没有等价的 StartupApproved 审批位，因此计划任务走“任务计划程序”的启用/禁用接口，而不是修改二进制审批位。这是有意的、必要的偏差；如果强行写 StartupApproved，反而不会真正控制任务。

### 0.3 内存优化：EmptyWorkingSet（回退 SetProcessWorkingSetSize）

采用：

1. 对符合条件的后台进程调用 `psapi!EmptyWorkingSet`；
2. 若失败，回退 `kernel32!SetProcessWorkingSetSize(handle, -1, -1)`；
3. 仅处理占用超过 100 MB 的非系统后台进程；
4. 不终止进程，不修改系统全局内存参数。

副作用评估：

- `EmptyWorkingSet` 只是让进程把工作集页交还给系统，进程之后仍会重新缺页加载；**可能造成相关程序短暂卡顿**，系统会逐步重新缓存；
- 提交内存（commit）不一定会下降，物理内存可用量也不一定立即改善；
- **不清理系统备用列表（standby list）**。那通常需要未文档化的 `NtSetSystemInformation` 调用，风险与收益不匹配，本项目明确不做；
- 需要时用户可以右击非系统进程降低优先级；这不会终止进程，也会记录旧优先级用于回滚。

### 0.4 显存模块的取舍

- **NVIDIA 和 AMD 依赖同时安装**：`nvidia-ml-py` 与 `amd-adlx` 都写入 `requirements.txt`。运行时先尝试 NVML，失败后尝试 ADLX，全部失败则返回 `VRAM_UNAVAILABLE`，不会让监控线程退出。
- **按进程显存**：NVML 会返回图形/计算进程 PID，但在本机 Windows/WDDM 上 `usedGpuMemory` 为 `None`；ADLX 当前只提供设备级显存。因此建议层在无法得到可靠 per-process 显存时**只报设备级总量并跳过 Top 3**。代码仍支持驱动返回 `usedGpuMemory` 的情况。
- **Intel 集显不纳入首版**：WMI `Win32_VideoController.AdapterRAM` 在 32 位字段、共享内存和驱动差异下不可靠，用它推算显存会误导用户。Intel-only 机器显示“未检测到可监控的独立 GPU / 驱动不支持”。
- **不做显存“清理”**：只监控与建议，模块和 UI 中没有任何释放显存的按钮或 API。

### 0.5 服务、计划任务、传感器、健康摘要的取舍

- **服务枚举**：使用 `psutil.win_service_iter()`（底层 Windows Service API），不用 `sc query` 文本解析。发布者读取二进制文件的 `CompanyName` 版本信息，不是 Authenticode 验签；因此“Microsoft”过滤是保守启发式，不是安全边界。只允许逐项把“自动”改为“手动”，不提供禁用/停止/启动，也没有全选。
- **计划任务**：使用 PowerShell `Get-ScheduledTask` + `Get-ScheduledTaskInfo` 的结构化 JSON，不用 `schtasks /v` 的本地化 CSV。新增的查询与启动项模块共享：启动项侧的登录任务查询现在调用同一个 `query_scheduled_tasks_all()` 后过滤 `logon`。
- **温度/风扇**：不引入 `pythonnet` + `LibreHardwareMonitorLib`。LHM 的 CPU/主板传感器路径可能依赖内核驱动或管理员安装，违背“不引入内核驱动/管理员安装”的约束。首版只读 GPU 温度（复用已初始化的 NVML/ADLX），CPU、主板、磁盘温度和风扇转速标记不可用；不提供任何风扇控制。
- **电池**：`psutil` + WMI `root\WMI` 为主；设计容量/满充容量/循环次数读不到时标注不可用，不解析本地化的 `powercfg` HTML 报告。
- **健康摘要**：`health_summary.py` 只接收统一 primitive 输入（`HealthInputs`），不读取服务/任务/传感器对象；GUI 负责把各模块状态归一化后传入，因此不存在反向依赖。
- **无健康分**：摘要只显示每项“正常/注意/不可用”，不做 0–100 分。

### 0.6 网络、崩溃事件、注册表的取舍

- **网络进程名解析**：`psutil` 的连接本身始终展示；`AccessDenied` 显示“需要更高权限”，`NoSuchProcess` 显示“进程已退出”，不因单个进程解析失败中断列表。网络模块不纳入健康摘要。
- **事件日志**：使用固定的 PowerShell `Get-WinEvent` 查询 System 日志，传入天数环境变量；不新增 pywin32 依赖。只读取事件元数据，不读取或分析 dump。最近 7 天的 41/1001/6008 纳入健康摘要。
- **注册表死链：选择选项 B，明确不做。** 不新增 `registry_scanner.py`，不提供“注册表清理/扫描”入口，也不纳入健康摘要。删除注册表项的风险/收益比不符合本项目定位：COM/SharedDLLs/App Paths 的“路径不存在”可能只是延迟加载、可选组件或环境变量展开问题；`.reg` 导出也不能等价于无风险回滚。这个判断写入第 12 节。

### 0.7 电源计划的取舍

- **切换路径**：`subprocess` 调用 `powercfg /list` 与 `powercfg /setactive`，与枚举路径一致，GUID 全部运行时解析，不硬编码平衡/高性能 GUID。
- **权限失败**：只提示“切换电源计划需要管理员权限”，复用用户的显式管理员重启入口；**不通过 ShellExecute/runas 自动重启自身**，避免 UAC 循环和参数传递歧义。
- **名称解析**：GUID 是唯一标识，名称仅用于展示；不同语言版本的标题和计划名称不参与解析。
- **电池联动**：只在用户主动切换且目标名称含“性能”/“performance”时提示耗电增加；不做计划名称/GUID 列表，也不自动切换。
- **边界**：不创建、删除、解锁或修改计划内部设置，不提供“一键优化电源”。

---

## 1. 目录树与职责

```text
winpulse/
├── app.py                       # 入口：python app.py
├── WinPulse.exe                 # 无控制台启动器；快捷方式直接指向它
├── WinPulse.ico                 # 应用/EXE/快捷方式图标
├── WinPulseLauncher.cs          # 启动器源码
├── run_console.cmd              # 调试用命令行启动：显示 traceback
├── launch_winpulse.pyw          # 单实例与异常捕获启动器
├── requirements.txt             # PyQt6 / pyqtgraph / PyOpenGL / psutil / NVML / ADLX
├── requirements-legacy.txt      # 可选旧版 CustomTkinter GUI 依赖
├── README.md
├── .gitignore
├── LICENSE                      # GNU GPL v3.0
├── tests/
│   ├── test_cleaner.py          # 隔离区清理/还原/彻底删除
│   ├── test_logger.py           # SQLite 日志、指标、CSV/JSON 导出
│   ├── test_memory_advisor.py   # 内存持续偏高状态机
│   ├── test_monitor.py          # 假 psutil 注入、采样线程启停、进程热度
│   ├── test_startup_helpers.py  # 命令行解析、StartupApproved 位判断
│   ├── test_vram_advisor.py     # 显存阈值、一次性建议、进程性质标注
│   ├── test_vram_monitor.py     # VRAM 采集结构与线程启停
│   ├── test_service_manager.py  # 服务建议规则
│   ├── test_temperature_advisor.py # 温度阈值、电池提示
│   ├── test_health_summary.py   # 健康摘要聚合与状态
│   ├── test_network_diag.py     # 连接端点、进程占位、延迟结构
│   ├── test_event_log_summary.py # 崩溃事件推断与 7 天计数
│   ├── test_power_plan_manager.py # GUID 解析、活动计划、高性能名称
│   ├── test_diagnostics.py   # 快照差异
│   └── test_alerts.py        # 阈值告警与冷却
└── winpulse/
    ├── __init__.py              # 包版本与分层说明
    ├── __main__.py              # python -m winpulse
    ├── config.py                # AppData 路径、JSON 设置、提权入口路径
    ├── models.py                # 跨层 dataclass（快照、进程、启动项、结果）
    ├── formatting.py            # 字节/百分比/时间/路径格式化
    ├── logger.py                # SQLite 操作日志、历史采样、导出、历史写线程
    ├── windows_ops.py           # ctypes/PowerShell/psutil 的 Windows 底层封装
    ├── monitor.py               # 后台分层采样线程；无 GUI 依赖
    ├── startup_manager.py       # Run/启动文件夹/登录任务枚举与 StartupApproved
    ├── cleaner.py               # 清理扫描、隔离区、永久删除、还原
    ├── memory_advisor.py        # 内存建议状态机、工作集压缩、优先级管理
    ├── vram_monitor.py          # NVIDIA NVML / AMD ADLX 显存采集；静默降级
    ├── vram_advisor.py          # 85% / 30 秒建议、进程性质标注
    ├── service_manager.py       # 服务枚举、建议规则、启动类型与回滚
    ├── scheduled_tasks.py       # 登录/启动/空闲任务只读视图
    ├── sensors_monitor.py       # GPU 温度、电池、温度建议；无可控风扇
    ├── health_summary.py        # 健康摘要纯规则；不依赖 GUI/采集对象
    ├── network_diag.py          # 连接→进程、网关/DNS 延迟；只读
    ├── event_log_summary.py     # System 崩溃事件摘要；不解析 dump
    ├── power_plan_manager.py    # powercfg 枚举/切换/回滚；只切现有计划
    ├── history_store.py         # GPU/温度/电池/电源历史补充表
    ├── diagnostics.py           # 快照保存、加载、差异比较
    ├── process_io.py            # 手动进程磁盘 I/O 归因
    ├── service_dependencies.py  # 服务依赖只读查询
    ├── alerts.py                # 用户阈值告警；只提示不执行
    ├── qt_gui.py                # 默认 GUI：PyQt6 + pyqtgraph/OpenGL
    └── gui.py                   # 可选旧版 CustomTkinter GUI（非默认入口）
```

分层关系：

```text
GUI (qt_gui.py)
  ├── QTimer 只读 MonitorService.queue
  ├── 把用户操作提交到后台线程
  └── 结果通过 queue 回到 Qt 主线程

旧版 GUI (gui.py) 保留为可选对照，不参与默认启动。

采集层 (monitor.py)
  ├── threading.Event 控制启停
  ├── 1s CPU/内存 / 2s 进程 / 5s 磁盘
  └── 不 import 任何 GUI 模块

操作层
  ├── startup_manager.py
  ├── cleaner.py
  ├── memory_advisor.py
  ├── vram_monitor.py
  ├── vram_advisor.py
  ├── windows_ops.py
  └── logger.py (SQLite)
```

---

## 2. 安装与运行

### 环境

- Windows 10/11（需要 `winreg`、`psapi`、`powershell.exe`）；
- Python 3.10+；
- 基本监控**不需要管理员权限**；
- 修改 HKLM 启动项、系统级缓存、创建还原点需要管理员权限。

### 安装

```powershell
cd winpulse
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

如果 PowerShell 禁止激活脚本：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\.venv\Scripts\Activate.ps1
```

默认启动使用 PyQt6 + pyqtgraph。如需运行保留的旧版 CustomTkinter 界面：

```powershell
python -m pip install -r requirements-legacy.txt
python -m winpulse.gui
```

### EXE 启动（推荐）

项目根目录现在有 `WinPulse.exe`，它是无控制台的 C# 启动器，直接调用项目 `.venv\Scripts\pythonw.exe launch_winpulse.pyw`，不会再出现 cmd 窗口。EXE、桌面快捷方式和 Qt 窗口都使用 `WinPulse.ico`（脉冲波形图标）。启动失败时会弹出明确的 MessageBox，而不是静默退出。

桌面 `WinPulse.lnk` 已改为：

```text
Target: <项目>\WinPulse.exe
Working directory: <项目>
Run as administrator: 是
```

双击时 Windows 会显示 UAC 提示；确认后 WinPulse 以管理员权限运行。取消 UAC 则不会启动。

> `WinPulse.exe` 是启动器，仍然使用项目内的 `.venv`，不是独立打包发行版；移动或删除 `.venv` 会导致启动失败。

`launch_winpulse.pyw` 使用会话级互斥量：重复启动只会把已有窗口置前，不会打开第二个数据库连接。启动异常会写入 `startup-error.log`，并用消息框显示。

需要看 traceback 时仍可使用调试入口：

```powershell
.\run_console.cmd
```

或：

```powershell
.\.venv\Scripts\python.exe launch_winpulse.pyw
```

### 动画与界面

- 主窗口淡入 260ms；
- 左侧菜单悬停展开/移开收起，宽度用 180ms 缓动动画；
- 菜单按钮在收起/展开时保持同一 Y 坐标，避免动画过程中点击目标位移；
- 历史/主页图表带图例、单位与“分钟”横轴。

`launch_winpulse.pyw` 会把启动异常写入当前数据目录的 `startup-error.log`（不可写时回退到用户目录 / 临时目录 / 项目目录），并用消息框显示；GUI 回调异常会写入 `gui-errors.log`。

右上角会显示“管理员”或“标准用户”。标准用户可点击“以管理员身份重启”，由 Windows 弹出 UAC；程序不会在后台偷偷提权。

### 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

当前 59 个测试覆盖：采集线程启停、假 psutil 注入、内存建议状态机、SQLite 日志/指标/导出、清理隔离区往返、启动项 helper、显存阈值/建议/进程标注、VRAM 采集线程启停、服务建议规则、温度阈值/电池提示、健康摘要聚合、网络端点占位、崩溃事件推断与 7 天计数、电源计划 GUID 解析、诊断快照差异、告警阈值。

---

## 3. 功能说明

### 3.1 监控仪表盘

- CPU 总使用率 + 每逻辑核心使用率（条形）；
- 物理内存使用率 + 提交内存（`psapi!GetPerformanceInfo`，含页面文件）；
- 磁盘 I/O 读/写速率（5 秒区间）；
- 系统盘剩余空间；
- 进程表格：PID、名称、CPU%（占全部逻辑核心，Task Manager 风格）、内存%、路径；
- 表头点击排序，默认 CPU 降序；
- 右击非系统进程可“降低优先级”，执行前说明影响；
- 采集在 `WinPulse-Monitor` 后台线程中完成，GUI 只通过 `queue.Queue` 拉取；
- 关闭窗口时 `threading.Event.set()` 后 join，避免残留采样线程。

CPU 分层：总使用率由同一次 per-core 采样求平均，避免再调用一次 `cpu_percent()` 造成总量与每核不一致。

### 3.2 启动项管理

枚举来源：

- `HKCU\...\Run`
- `HKLM\...\Run`（64 位）
- `HKLM\...\WOW6432Node\...\Run`（32 位，审批位为 `Run32`）
- 当前用户启动文件夹
- 所有用户启动文件夹
- 登录时触发的计划任务

每项显示：名称、来源、发布者、启用状态、保护状态、是否建议禁用、命令/路径。启动项、服务、计划任务、回滚中心和操作日志的表格均支持点击表头按该列重新排序；再次点击同列切换升降序。

启用/禁用：

- Run/启动文件夹：修改 `StartupApproved` 的 12 字节二进制值，`0x02` 启用、`0x03` 禁用；
- 不删除原始 Run 值，不删除 `.lnk`；
- 操作前把“原先是否存在、原始二进制”写入 SQLite 备份；
- 回滚中心一键恢复原值或删除新建的审批值；
- 计划任务：记录原启用状态，用 `Enable/Disable-ScheduledTask` 切换，回滚时恢复原状态。

保护规则（保守）：

- 程序路径位于 `%SystemRoot%\System32` 或 `SysWOW64`；
- 发布者为 Microsoft（CompanyName 以 Microsoft 开头）；
- 任务路径位于 `\Microsoft\...`，或任务作者为 Microsoft；
- 受保护项显示原因，禁用按钮不可用。

“是否建议禁用”只做非常保守的判断：**目标路径不存在**且不受保护时，标记为“建议关注（可能是残留项）”。不会仅凭“第三方软件”就建议禁用。

> 发布者来自文件版本信息的 CompanyName，不是 Authenticode 数字签名验证；它可能被伪造。这里的“保护”是防误操作启发式，不是安全边界。

### 3.3 磁盘清理

扫描类别：

| 类别 | 模式 | 风险 | 默认 | 说明 |
|---|---|---|---|---|
| 用户临时文件 | 移至隔离区 | 低 | 是 | 可一键还原 |
| 缩略图缓存 | 永久删除 | 低 | 是 | 资源管理器自动重建，被占用文件跳过 |
| Chrome/Edge 缓存 | 移至隔离区 | 中 | 否 | 只处理 Default 配置文件的 Cache/Code Cache/GPUCache |
| 系统临时文件 | 永久删除 | 中 | 否 | 部分文件需要管理员 |
| Windows Update 缓存 | 永久删除 | 中 | 否 | 仅 `SoftwareDistribution\Download`，不卸载已安装更新 |
| Prefetch | 永久删除 | 高 | 否 | 可能让程序首次启动变慢，不建议常规清理 |
| 回收站 | 清空 | 高 | 否 | 不可恢复 |
| DNS 缓存 | 刷新 | 低 | 否 | **不释放磁盘空间**，网络会短暂重新解析 |

流程：

1. 扫描只读，不删除；
2. 用户勾选类别，界面显示预计处理量、路径摘要、风险；
3. 可选“创建系统还原点”；若勾选且创建失败，**中止清理**；
4. 再次确认后执行；
5. 每个类别单独写 SQLite 日志：时间、类别/路径、文件数、处理字节、实际释放字节、是否可恢复、错误摘要。

为什么用应用内隔离区，而不是依赖回收站：

- 回收站的原位置、`$R/$I` 文件映射和“还原”动作高度依赖 Shell 版本与本地化；
- 自动定位并恢复回收站条目在首版中不值得冒误还原风险；
- 因此用户临时文件和浏览器缓存改为移到“当前数据目录”的 `quarantine\<run-id>`（默认 `%LOCALAPPDATA%\WinPulse`，见 4.5 的自动回退），清单 `manifest.jsonl` 记录每个原路径；
- 回滚中心可以一键移回；也可以在确认后“彻底删除隔离区”真正释放空间。

**注意：** 隔离区文件在彻底删除前仍占用磁盘。UI 会明确显示“处理/隔离”与“实际释放”的区别。

清空回收站、永久删除缓存不可在本工具内恢复；系统还原点只恢复系统状态，不是文件级备份。

### 3.4 内存与进程建议

- 状态机 `MemoryAdvisor`：当物理内存 ≥ 阈值（默认 60%）且持续 ≥ 30 秒，顶部显示建议横幅；
- 阈值和持续时间可在“设置”中修改；
- 横幅可忽略，直到内存降回阈值以下后才会重新提示；
- **不会自动执行任何优化**。

点击“执行内存清理…”后：

- 扫描占用 > 100 MB、非系统、非关键名称的进程；
- 对每个进程调用 `EmptyWorkingSet`，失败回退 `SetProcessWorkingSetSize`；
- 跳过 `System`、`csrss`、`winlogon`、`lsass`、`dwm`、`explorer` 等关键进程；
- 结果记录实际压缩数、失败数、可用内存变化，并说明效果不保证。

进程优先级：

- 对非系统进程可降为 Below Normal；
- 执行前确认“系统繁忙时会更晚获得 CPU，可能变慢，不会终止”；
- 记录原优先级，回滚中心可恢复；
- 持续高 CPU（默认 > 15% 占全部核心，连续 5 次采样）会在右键菜单标记“持续高 CPU”。

### 3.5 操作日志与回滚中心

SQLite 表：

- `operations`：操作日志、备份 JSON、处理/释放字节、是否可回滚、回滚时间；
- `metric_samples`：历史采样（默认每 10 秒一条，保留 7 天）。

可回滚操作：

- 启动项启用/禁用：恢复 StartupApproved 原始二进制或删除新建值；计划任务恢复原状态；
- 隔离区清理：按 manifest 把文件移回原位置；
- 进程降级：恢复原优先级（校验 PID 复用）。

回滚中心只显示 `recoverable=1 AND rolled_back=0` 的操作。部分失败不会标记为已回滚，用户可以重试。

导出：

- CSV（UTF-8 BOM，便于 Excel 打开）；
- JSON（包含 details 和 backup）。

### 3.6 设置

- 内存建议阈值（默认 60%）；
- 持续时间（默认 30 秒）；
- 进程高 CPU 阈值与连续采样次数；
- 历史采样间隔与保留天数；
- 表格最大行数。

设置保存在当前数据目录的 `config.json`。SQLite 只保存历史采样和操作日志，符合规格中的持久化边界。

---

## 4. 安全说明

### 4.1 基本监控

- 只用 psutil 和 Win32 查询接口；
- 不需要管理员权限；
- 不安装服务、驱动或计划任务；
- 不访问网络、不上传遥测；
- GUI 线程不直接轮询 psutil。

### 4.2 启动项

- 不删除原始 Run 值或快捷方式；
- 修改前保存原审批位；
- 受保护项禁止修改；
- HKLM/所有用户启动文件夹需要管理员，标准用户会看到明确提示；
- 计划任务通过任务计划程序 API 修改，不直接改 Task Scheduler 数据库。

### 4.3 清理

- 扫描与执行分离；
- 执行前列出类别、风险、模式、总量；
- 高风险类别默认不勾选；
- 不跟随 junction / symlink / reparse point；
- 占用中的文件跳过并记录；
- 可选系统还原点；
- 隔离区支持还原和彻底删除；
- 永久删除、清空回收站不可恢复。

### 4.4 内存

- 不自动执行；
- 不终止进程；
- 不改系统全局参数；
- 不清理 standby list；
- 明确提示可能短暂卡顿。

### 4.5 数据与隐私

- 所有数据在本地，默认目录为 `%LOCALAPPDATA%\WinPulse`：
  - `winpulse.sqlite3`
  - `quarantine\`
  - `config.json`
  - `logs\`
- **数据目录自动回退**：如果当前进程无法写 `%LOCALAPPDATA%\WinPulse`（受限令牌、企业策略、重定向配置等），程序会按顺序尝试：
  1. `%USERPROFILE%\WinPulseData`
  2. `%TEMP%\WinPulse`
  3. `<项目目录>\.winpulse-data`
  UI 底部会显示“数据目录：用户目录回退 / 临时目录回退 / 项目目录回退”，并显示实际 SQLite 路径。
- 日志可能包含进程路径、启动项命令和用户名；导出前请自行检查；
- 没有网络代码。

---

## 5. 性能与 GPU 说明

### 默认现在使用 GPU 图表路径

默认 GUI 是 **PyQt6 + pyqtgraph**，启动时设置：

```python
pg.setConfigOptions(useOpenGL=True, antialias=False)
```

这需要 PyOpenGL。如果显卡驱动、远程桌面或虚拟机不支持 OpenGL，可以设置环境变量：

```powershell
$env:WINPULSE_SOFTWARE_RENDER = "1"
```

然后重新启动，pyqtgraph 会使用软件渲染。

### 实际排查到的两个卡顿根因

1. **进程采集调用了 `psutil.Process.status()`**。  
   在 Windows 上它会对每个进程额外探测 suspend 状态。292 个进程时单次采集约 **1.5 秒**，而且每 2 秒执行一次。这个值界面根本不显示，已删除。缓存后进程采集约 **8 ms**。

2. **Tk/CustomTkinter 的表格和大量 Canvas 控件**在持续刷新时不够平滑。  
   已改走原生 Qt 表格，并使用 `QAbstractTableModel + QTableView`，不再每 2 秒为 80 行创建/修改 400 个 `QTableWidgetItem`。Qt 的 `QTableWidget` 初版一次刷新约 100 ms；现在模型更新通常低于 5 ms。

### 其他性能措施

- 采样队列积压时只渲染最新一帧；
- 只有“仪表盘”可见时才更新图表和进程表；
- 拖动/缩放窗口时暂停更新，260 ms 后补一帧；
- 图表每 2 秒重绘一次，数值卡片仍每秒更新；
- 进程表数据更新时保持行顺序，点击表头才重新排序，避免滚动位置被抢走；
- 用户滚动进程表时，数据更新延后 1.2 秒；
- 旧版 CustomTkinter 实现仍保留在 `gui.py`，但不再是默认入口。

> GPU 加速主要改善图表绘制；窗口和列表的顺滑程度更多来自 Qt 原生控件、模型/视图和采集器修复。

---

## 6. 显存监控说明

> **本工具不提供显存强制释放功能。Windows 用户态程序无法安全地回收其他进程的显存；显存压力下的回收由 WDDM 自动完成。本模块仅监控占用并在必要时给出建议。**

### 6.1 采集层

[vram_monitor.py](winpulse/vram_monitor.py) 是一个独立后台采集器，不导入 GUI：

- 默认每 **2 秒**采样一次；
- 使用 `threading.Event` 控制启停，`queue.Queue` 推送结构化样本；
- 采样线程独立，退出时 join，失败只返回 `VRAM_UNAVAILABLE`，不抛出到主线程。

探测顺序：

1. **NVIDIA NVML**：`pynvml`（`nvidia-ml-py`），`nvmlInit` 后选择总显存最大的设备，用 `nvmlDeviceGetMemoryInfo` 读取专用显存 used/total/free。
2. **AMD ADLX**：`amd-adlx`，`ADLXHelper.Initialize()` → `GetPerformanceMonitoringServices()` → `GetCurrentGPUMetrics(gpu).GPUVRAM()`；总量尝试 `gpu.TotalVRAM()`，共享显存尝试 `GPUSharedMemory()`。

多 GPU 环境首版只展示**一块主设备**（NVIDIA 选总显存最大者，AMD 选第一个 GPU），不汇总多卡；这是为了避免把多卡总量误读成单卡占用。
3. 两者都失败：`status=VRAM_UNAVAILABLE`，UI 显示灰色占位文字，不抛异常。

AMD 对象的生命周期：

- 成功的 ADLX 会话注册 `atexit`；
- 采集器 `stop()` 会显式 `Terminate()`；
- 初始化中途失败也会清理，避免解释器退出时崩溃。

每份样本结构：

```text
vendor, device_name,
dedicated_used_mb, dedicated_total_mb,
shared_used_mb, shared_total_mb,
source_confidence: exact | estimated | unavailable,
processes, process_usage_available,
status, error, source
```

NVIDIA 不提供共享显存接口，因此 shared 为“不适用”。AMD 共享显存在 1.4+ 驱动/绑定支持时读取 used，总量未知时明确标注“总量不可用”。

### 6.2 建议层

[vram_advisor.py](winpulse/vram_advisor.py) 不执行任何操作：

- 当专用显存占用率 **≥ 85% 且持续 ≥ 30 秒**时生成一条建议；
- 同一段高占用期间只生成一次；点击“忽略本次”后，直到占用率回落到 85% 以下才重置；
- 如果驱动能提供按进程显存，附 Top 3 及性质标注：
  - `dwm.exe`：桌面窗口管理器，系统进程，正常占用 500–800 MB，不建议操作；
  - 浏览器：浏览器 GPU 进程，可尝试关闭闲置标签页；
  - 游戏/渲染/训练关键词：可尝试重启程序或降低画质/批次设置；
  - 未知进程：只显示名称和 PID。
- 如果只能拿到设备级总量（当前 Windows/NVIDIA WDDM 常见情况），**跳过 Top 3，只报总量**，不伪造进程排名。

### 6.3 GUI

默认 GUI [qt_gui.py](winpulse/qt_gui.py) 的仪表盘新增：

- **显存卡片**：设备名、NVML/ADLX 来源、专用/共享两条进度条；
- 显存不可用或总量未知时显示灰色占位/“总量不可用”，不显示假百分比；
- 建议横幅位于显存卡片下方，与内存建议使用同一 `QFrame#banner` 样式，只提供“忽略本次”，没有任何“清理/释放显存”按钮；
- 显存采样不写入操作日志，因为本模块不执行操作；如果用户自行通过已有进程管理结束进程，仍按原日志机制处理。

旧版 `gui.py` 保持原样，避免为了追加 VRAM 模块破坏已有的 Tk 兼容路径；VRAM 集成位于当前默认的 Qt 主窗口。

### 6.4 依赖

```text
nvidia-ml-py
amd-adlx
```

- 两者同时安装；运行时按 NVML → ADLX 顺序导入；
- 任一包缺失、没有对应驱动或驱动初始化失败都会静默降级；
- 不使用 `nvidia-smi` 子进程主路径；
- 不引入 `torch`、`cupy` 等库。

---

## 7. 服务与计划任务说明

### 7.1 服务只读视图 + 逐项启动类型

[service_manager.py](winpulse/service_manager.py)：

- 使用 `psutil.win_service_iter()`（Windows Service API）枚举服务，不解析 `sc query` 的本地化文本；
- 只保留：**非 Microsoft 发布者**、启动类型为自动/手动、当前运行中；
- 发布者来自二进制版本信息的 `CompanyName`，不是 Authenticode 数字签名；
- 建议等级为硬编码三级：
  - `不建议禁用`：关键服务名/路径（Audiosrv、Dhcp、Dnscache、WinDefend、SecurityHealthService、NvContainerLocalSystem、RtkAudUService 等），或发布者 Microsoft；
  - `通常可改为手动`：保守白名单中的第三方更新器/辅助服务（Google Update、Edge Update、Adobe Updater、NVIDIA Telemetry 等）；
  - `未知，请自行判断`：其余。
- 默认不选中任何服务，没有“全选”。
- 只允许把单条“自动”服务改为“手动”，不提供停止、启动、禁用或批量操作。
- 修改前读取并备份原启动类型到 SQLite，通过 `ChangeServiceConfigW` 执行。
- 修改高风险等级的服务需要**二次确认**；回滚中心可以恢复原启动类型。

### 7.2 计划任务只读视图

[scheduled_tasks.py](winpulse/scheduled_tasks.py)：

- 使用 `Get-ScheduledTask` / `Get-ScheduledTaskInfo` 的 JSON，不在不同 Windows 语言版本上解析 `schtasks /v` 的 CSV 列；
- 只展示包含登录时、系统启动时、空闲时触发的任务；
- 显示任务名、路径、发布者、触发器、上次运行时间、上次结果、状态；
- 完全只读，没有启用/禁用/删除；
- “在任务计划程序中打开”调用 `mmc.exe taskschd.msc`；
- 与启动项模块复用同一个任务查询：`query_scheduled_tasks_all()` 过滤 `logon` 后提供给启动项 manager。
- GUI 启动后会自动扫描一次启动项、服务、计划任务、崩溃事件和电源计划，健康摘要无需用户先手动点击；之后仍保留手动扫描按钮。

---

## 8. 温度与电池说明

> **本工具不提供风扇控制，温度数据依赖硬件传感器，部分机器可能不可用。**

### 8.1 温度与风扇

[sensors_monitor.py](winpulse/sensors_monitor.py)：

- 每 **5 秒**在后台线程采样，通过队列推送给 GUI；
- **GPU 温度**直接复用显存模块已经初始化的 NVML/ADLX 后端，不重复初始化；
- **CPU、主板、磁盘温度和风扇转速首版标记为“不可用”**；
- 不引入 `pythonnet` + `LibreHardwareMonitorLib`：其 CPU/主板传感器路径可能依赖内核驱动或管理员安装，与项目安全约束冲突；
- 不控制风扇，不触发降频，不做任何温度相关的“优化”；
- 不自动切换电源计划。

当 CPU 或 GPU 温度**持续高于 90°C 超过 60 秒**时，生成横幅：

```text
温度持续偏高，建议检查散热或降低负载
```

横幅可“忽略本次”；温度回落到阈值以下后重置。当前首版 CPU 温度不可用，因此实际主要由 GPU 温度触发。

### 8.2 电池

- 基本状态来自 `psutil.sensors_battery()`；
- 设计容量、满充容量、循环次数尝试 WMI `root\WMI` 的 `BatteryStaticData`、`BatteryFullChargedCapacity`、`BatteryCycleCount`；
- 读不到设计容量时，健康度显示“设计容量不可用”，不伪造百分比；
- 当前放电功率尝试 `BatteryStatus.DischargeRate`；
- 不解析 `powercfg /batteryreport` 的本地化 HTML；失败即标注不可用；
- 桌面机没有电池时自动隐藏电池卡片；
- 当内存建议或显存建议触发且当前为电池供电时，横幅追加：
  “当前为电池供电，建议优先关闭后台高负载进程以延长续航。”
- 不自动切换电源计划。

---

## 9. 健康摘要

[health_summary.py](winpulse/health_summary.py) 只接收 `HealthInputs`：

```text
startup_enabled_third_party
services_suggest_manual
scheduled_third_party
disk_low
memory_attention
vram_attention
temperature_attention
crash_events_7d
```

该模块不 import GUI，也不访问服务/任务/传感器采集对象；GUI 只负责把各模块状态归一化后传入。

仪表盘顶部“健康摘要（只读）”显示 8 项，每项只有：

- **正常**；
- **注意**；
- **不可用**。

没有 0–100 健康分。规则：

| 项目 | 规则 |
|---|---|
| 启动项 | 已启用第三方启动项 > 8 标黄 |
| 服务 | 建议“通常可改为手动”且当前自动的数量 > 0 标黄 |
| 计划任务 | 登录/启动触发的第三方任务数量 > 0 标黄 |
| 磁盘 | 任一分区剩余 < 10% 标红 |
| 内存 | 持续高占用建议状态标黄 |
| 显存 | 持续高显存建议状态标黄 |
| 温度 | 持续高温建议状态标黄 |
| 崩溃事件 | 最近 7 天存在 41/1001/6008 事件标黄 |

不可用表示对应模块尚未扫描、数据源降级或没有传感器。摘要项可点击跳转到对应页签/卡片；崩溃事件只做日志摘要，不解析 dump；网络模块不纳入摘要，注册表模块不做。

---

## 10. 网络诊断说明

[network_diag.py](winpulse/network_diag.py) 是只读诊断模块。

### 10.1 连接 → 进程

- 使用 `psutil.net_connections(kind="inet")`，不自己写 `GetExtendedTcpTable`；
- 表格列：协议、本地地址:端口、远端地址:端口、状态、PID、进程名；
- 对 `psutil.AccessDenied` 显示“需要更高权限”，对 `psutil.NoSuchProcess` 显示“进程已退出”；
- 单个进程名解析失败不会中断列表，连接本身仍然展示；
- 默认按进程名分组，表头可点击排序；
- 没有“结束进程”按钮，只做映射展示。

### 10.2 网关与 DNS 延迟

- 默认网关来自 `route print -4` 的 `0.0.0.0 0.0.0.0 <gateway>` 行；
- 对网关执行 `ping -n 4 -w 1000`，解析平均延迟和丢包率；
- 系统 DNS 从 `HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces` 的 `NameServer` / `DhcpNameServer` 读取；
- 公共 DNS 固定测试 `223.5.5.5`、`8.8.8.8`；
- DNS 延迟使用 `nslookup example.com <server>`，记录耗时和成功/失败/超时；
- 每项命令有 5 秒超时，全部在后台线程执行；
- 结果只做对比展示，不自动推荐“更快的 DNS”。

> 本模块仅展示当前连接和基础延迟数据，不执行任何网络配置修改，也不承诺改善网络性能。

---

## 11. 崩溃事件说明

[event_log_summary.py](winpulse/event_log_summary.py) 只读汇总 System 日志：

- 查询事件 ID：41（Kernel-Power）、1001（BugCheck 报告）、6008（意外关机）、1074（正常关机/重启，用于对比）；
- 默认最近 30 天，界面可调整 1–365 天；
- 读取时间、Event ID、来源、Level、Message 摘要、BugcheckCode；
- 推断规则：
  - 41 + BugcheckCode 非零 → “内核崩溃（Bugcheck 0x…）”；
  - 41 + 0/无有效值 → “非正常关机/死机（无蓝屏代码，可能为断电或硬死机）”；
  - 1001 → 标注存在 BugCheck 记录，并提取 Message 中的 dump 路径；
  - 6008 → “上次关机是意外的”；
  - 1074 → “用户或程序发起的正常关机/重启”。
- 不打开、不解析 MEMORY.DMP 或 minidump，不判断驱动或根因；
- 事件列表按时间倒序，表头可点击排序；
- 自动扫描会附带最近 30 天事件；最近 7 天内的 41/1001/6008 纳入健康摘要，点击跳转到“崩溃事件”页。

> 本模块只汇总事件日志中的崩溃相关记录，不解析 dump 文件，不能确定根因。

事件日志路径选择固定 PowerShell `Get-WinEvent`，不新增 pywin32；如果 PowerShell 或 System 日志不可用，页面显示警告，健康摘要对应项为“不可用”。

---

## 12. 注册表扫描说明：选择不做

**本版选择选项 B：不实现注册表扫描和删除功能。**

理由：

- COM CLSID、SharedDLLs、App Paths 的“文件不存在”并不等于系统有问题，可能是可选组件、延迟安装、32/64 位视图或环境变量展开差异；
- 删除注册表项的收益无法验证，风险却可能是应用无法启动；
- `.reg` 导出/导入不是无损回滚：导入时会覆盖当前值，且不处理权限、ACL 和并发修改；
- MUICache、UserAssist 属于使用痕迹，Windows 会重建，删除没有维护收益，明确排除；
- 与此前“不夸大、不做无法验证的优化”的原则一致。

因此：

- 不新增 `registry_scanner.py`；
- UI 中不出现“注册表清理”入口；
- 健康摘要不包含注册表项；
- 如果后续新增，只考虑**只读计数**，并明确说明“检测到 N 条指向不存在文件的条目，但不代表需要处理”，不提供删除。

---

## 13. 电源计划切换说明

[power_plan_manager.py](winpulse/power_plan_manager.py)：

- `powercfg /list` 枚举已注册计划；
- 只从每行提取 GUID、名称和活动标记 `*`，GUID 是唯一标识；
- 不在代码中写死“平衡/高性能/节能”的 GUID；
- 用户从下拉框选择一个现有计划后，执行 `powercfg /setactive <GUID>`；
- 执行前读取并记录原计划 GUID、原计划名称、目标 GUID、目标名称、结果；
- 记录写入 SQLite，成功切换进入回滚中心；
- 回滚时重新枚举计划列表，确认原 GUID 仍存在；原计划被删除时返回“不可用，原始计划已不存在”；
- 权限失败时提示“切换电源计划需要管理员权限，请以管理员身份运行本工具后重试”，不会自动提权或重启自身；
- 如果当前是电池供电，而目标计划名称含“性能”或“performance”，切换前询问是否继续；用户可取消；
- 不会因为电池/AC 状态自动切换计划。

> **本工具只切换现有计划，不修改计划内部设置，不自动切换，不保证性能提升。**

不做：

- 不创建、不删除计划；
- 不解锁或启用被系统隐藏的计划（如通过 `duplicatescheme` 启用卓越性能）；
- 不修改处理器最小状态、显示器超时、硬盘休眠等计划内部设置；
- 不提供“一键优化电源”；
- 不自动切换。

如果系统只返回一个计划，界面提示“部分计划可能被系统隐藏，本工具不会自动解锁隐藏计划”。

---

## 14. 已知限制与首版简化

1. **清理恢复不是回收站恢复。** 首版用应用内隔离区实现可靠的一键还原；回收站清空仍是不可恢复操作。这是对“如文件已进回收站”这一条件的替代实现，已明确说明。
2. **隔离区不自动释放空间。** 需在回滚中心点击“彻底删除隔离区”；否则文件仍占磁盘。
3. **浏览器缓存只覆盖 Chrome/Edge 的 Default 配置文件**，不处理所有用户配置、Cookie、历史、密码、下载记录；浏览器运行中可能锁定文件。
4. **Prefetch 删除有争议。** 它被列为高风险、默认不选；不建议作为日常清理项。
5. **启动项建议非常保守。** 首版只在目标路径不存在时建议关注，不做“这个第三方软件拖慢开机”的主观判断。
6. **发布者识别不是签名验证。** CompanyName 可能缺失或被伪造；保护规则是误操作防护，不是安全边界。
7. **计划任务只枚举登录触发。** 不处理开机触发、空闲触发、服务启动触发；COM handler 类任务可能没有可解析的 Execute 路径。
8. **计划任务可见性受权限影响。** 标准用户可能看不到部分系统任务；修改系统任务通常需要管理员。
9. **不清理备用列表。** 需要未文档化系统调用，明确不做。
10. **EmptyWorkingSet 不等于“释放内存”。** 提交内存可能不降；程序会重新缓存；效果因机器状态而异。
11. **历史采样没有浏览界面。** 数据已写入 SQLite，但当前只提供操作日志导出；后续可加历史图表。
12. **磁盘剩余空间卡片只显示系统盘。** 快照中保留了所有固定分区，UI 首版聚焦系统盘。
13. **系统还原点依赖系统保护。** 未启用系统保护、组策略限制或磁盘空间不足时会失败；程序会中止清理而不是假装成功。
14. **PyQt6 依赖比 Tk 版本大。** 默认安装体积增加；旧版 Tk GUI 仍保留，但需要 `requirements-legacy.txt`。
15. **进程表不再每 2 秒自动重排。** 数值每秒更新，但行顺序保持稳定以避免滚动跳动；点击表头才按 CPU/内存重新排序。
16. **OpenGL 不可用时需要手动回退。** 远程桌面/虚拟机/旧驱动可能无法创建 OpenGL 上下文，设置 `WINPULSE_SOFTWARE_RENDER=1` 后重启。
17. **UAC 重启会新开进程。** 当前窗口关闭，监控重新开始；未保存的临时 UI 状态不会保留。
18. **没有安装包/代码签名。** 从源码运行；若自行打包，SmartScreen 可能提示未知发布者。
19. **只在当前 Windows 环境做过冒烟测试。** 不同 Windows 版本、PowerShell 5.1/7、显示缩放和多用户配置可能存在差异。
20. **所有 PowerShell 用户数据都通过环境变量传递**，但脚本仍依赖 `powershell.exe` 和系统模块 `ScheduledTasks`。
21. **日志按类别聚合，不逐文件写入 operations 表。** 隔离区清单逐文件记录；永久删除的失败文件在 details 中最多保留 20 条错误摘要。
22. **按进程显存在 Windows 上经常不可用。** NVML 在 WDDM 下可能只返回 PID、`usedGpuMemory=None`；ADLX 首版只有设备级指标，因此 Top 3 可能为空，只显示总量。
23. **Intel 集显首版不支持。** 不使用不可靠的 `AdapterRAM` 推算，Intel-only 机器显示不可用占位。
24. **不提供任何显存强制回收/清理操作。** 只监控与提示；显存压力下的回收由 WDDM 负责。
25. **服务发布者不是签名验证。** 使用文件版本 CompanyName；Microsoft 过滤是保守启发式，不是安全边界。标准用户可能无法读取部分服务配置。
26. **服务只能逐项改为手动。** 不提供禁用、停止、启动、批量操作；高风险项需要二次确认。
27. **计划任务的上次结果依赖权限和驱动。** 某些任务可能看不到 `Get-ScheduledTaskInfo` 的完整字段；页面只读，不修改任务。
28. **CPU/主板/磁盘温度和风扇首版不可用。** 为避免 LHM 的驱动/管理员安装路径，只复用 GPU 温度；部分机器 GPU 温度也不可用。
29. **电池设计容量可能读不到。** 只使用 psutil + WMI，不解析本地化 powercfg HTML；读不到时健康度标注不可用。
30. **健康摘要需要各页面先扫描。** 启动项、服务、计划任务、崩溃事件尚未扫描时显示“不可用”。
31. **网络进程名可能不完整。** 非管理员读取部分进程名会得到“需要更高权限”；连接仍展示，不视为错误。
32. **延迟测试依赖系统 ping/nslookup 和当前网络。** 5 秒超时或网络不通会显示失败/超时，不据此自动修改 DNS 或路由。
33. **崩溃事件只读日志，不解析 dump。** 没有 41/1001/6008 事件不等于系统从未崩溃；事件日志本身也可能被清理或权限限制。
34. **注册表死链不做。** 不提供扫描/删除入口；COM、SharedDLLs、App Paths 的“路径不存在”不必然代表需要处理。
35. **电源计划只切换整套方案。** 不创建、删除、解锁或修改计划内部设置；标准权限失败时只提示，不自动提权；不保证性能提升。

---

## 15. 故障排查

### 双击快捷方式没反应

先检查日志（路径会随数据目录回退而变化）：

```text
<当前数据目录>\startup-error.log
<当前数据目录>\gui-errors.log
```

当前数据目录优先为 `%LOCALAPPDATA%\WinPulse`；如果不可写，启动器还会尝试：

```text
%USERPROFILE%\WinPulseData\startup-error.log
<项目目录>\.winpulse-data\startup-error.log
%TEMP%\WinPulse-startup-error.log
<项目目录>\WinPulse-startup-error.log
```

GUI 底部会显示实际数据目录来源和 SQLite 路径。

静默启动（`pythonw.exe`）没有控制台，启动异常会通过消息框显示；命令行启动（`run_console.cmd`）会同时把 traceback 输出到控制台并暂停。

WinPulse 同时使用会话级单实例互斥量：重复双击会尝试把已有窗口置前，而不是启动第二个数据库连接。数据库打开也做了重试；WAL 不可用时会回退到 SQLite DELETE journal。

如果日志仍然是 `sqlite3.OperationalError: unable to open database file`：

1. 确认没有其他 WinPulse 进程（任务管理器里结束残留的 `python.exe` / `pythonw.exe`）；
2. 确认数据目录可写；当前进程不能写 `%LOCALAPPDATA%\WinPulse` 时，程序应自动回退到 `%USERPROFILE%\WinPulseData`；
3. 如果回退后仍失败，关闭程序后再把该目录下的 `winpulse.sqlite3` 重命名为 `winpulse.sqlite3.bak`，再启动重建。

### 启动时报缺少模块

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 启动项扫描很慢

计划任务枚举需要启动一次 PowerShell（`Get-ScheduledTask`），通常 1–5 秒。点击扫描后界面会显示进行中状态，不会阻塞 Qt 主线程。

### 修改 HKLM 启动项失败

标准用户无法写 HKLM。使用右上角“以管理员身份重启”，重新扫描后再操作。

### 清理系统缓存时大量文件被跳过

系统临时文件、Windows Update 缓存可能被服务占用；程序会跳过并记录错误，不会强制删除。需要管理员权限或关闭相关服务后再试（本工具不自动停止服务）。

### 创建还原点失败

检查：

- 是否以管理员运行；
- 系统保护是否启用；
- 是否有足够磁盘空间；
- 组策略是否禁用 `Checkpoint-Computer`。

失败时不会执行清理。

### 隔离区越来越大

打开“回滚中心”，选中 `cleanup.quarantine` 记录：
- “还原选中”把文件移回原位置；
- “彻底删除隔离区”释放空间，但不可再还原。

### 日志数据库损坏

关闭程序后备份并删除当前数据目录下的：

```text
winpulse.sqlite3
```

默认位置是 `%LOCALAPPDATA%\WinPulse\winpulse.sqlite3`；若 UI 底部显示“数据目录回退”，请使用实际显示路径。程序下次启动会重建。隔离区文件不会自动删除；可手动检查当前数据目录下的 `quarantine\`。

---

## 16. 设计取舍总结

| 需求 | 首版实现 |
|---|---|
| GUI / 图表 | PyQt6 + pyqtgraph（OpenGL）；旧版 CustomTkinter 保留为可选 |
| 计划任务 | 纳入；PowerShell `Get-ScheduledTask`，不是 `schtasks` 文本解析 |
| 启动项开关 | Run/文件夹走 StartupApproved；计划任务走 Task Scheduler |
| 清理还原 | 应用内隔离区 + manifest，一键还原；回收站本身不可逆 |
| 内存优化 | EmptyWorkingSet，回退 SetProcessWorkingSetSize；不清 standby list |
| 服务 | psutil/Windows API 枚举；仅逐项自动→手动；二次确认；可回滚 |
| 计划任务 | PowerShell 结构化查询；只读；打开 MMC；与启动项共享查询 |
| 温度/风扇 | 仅 GPU 温度复用 NVML/ADLX；CPU/主板/风扇不可用；无风扇控制 |
| 网络 | 连接→进程映射；ping/nslookup 延迟；只读、无加速 |
| 崩溃事件 | PowerShell 只读 System 日志；不解析 dump |
| 注册表死链 | 明确选择不做；无清理入口 |
| 电源计划 | powercfg 枚举/切换；只切现有计划；可回滚；无自动切换 |
| 健康摘要 | 8 项只读聚合，无健康分；不可用状态显式显示 |
| 数据持久化 | SQLite 存采样与操作；JSON 存设置 |
| 日志导出 | CSV / JSON |
| 自动优化 | 没有；所有操作需要用户确认 |
| 管理员 | 基本监控不需要；需要时显式 UAC 重启 |


---

## 17. 历史、诊断与告警

- **历史页**：读取 SQLite 的 CPU/内存/磁盘采样，以及新增的 GPU 温度、显存、电池健康、电源计划扩展表；最近 1 小时/24 小时/7 天/30 天；图表最多绘制 800 个点，导出保留原始行。
- **诊断页**：保存当前状态 JSON；可保存基线；对比两个快照。差异只覆盖启动项、服务和计划任务，不自动修改任何项目。
- **服务依赖**：服务页“查看依赖”通过只读 PowerShell 查询依赖服务和被依赖服务；不会停止或修改服务。
- **进程磁盘 I/O**：进程 I/O 页只在点击“采样一次”时读取 `io_counters`，首次显示累计值，第二次才计算速率；避免每 2 秒遍历全部进程。
- **告警阈值**：设置中可配置 CPU、内存、磁盘剩余空间、GPU 温度；达到阈值时显示顶部只读横幅，5 分钟冷却，点击“知道了”后暂不重复提示。**不自动结束进程、不改配置。**
- **回滚中心**：新增筛选框，可按操作或目标过滤；回滚仍然逐项执行。

## 18. 界面导航与主页

- 左侧分组导航：主页 / 分析 / 系统 / 监控 / 操作；默认收起为单字，鼠标靠近展开，移开收起。
- 主页顶部六张状态卡：CPU、GPU、电源、温度、内存、硬盘。
- 历史、诊断、进程 I/O、网络、崩溃事件等仍保持独立页面，只是通过左侧分组进入。
- 主页图表仍只绘制 CPU/内存/磁盘；温度、GPU、电池趋势在历史页。
- 告警、健康摘要和模块页签相互独立，避免把“告警”误当成自动优化。
