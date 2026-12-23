# 开发与测试

[返回项目首页](../README.md) · [用例和日志](testing.md) · [历史版本](../CHANGELOG.md)

## 从源码启动

Windows x64 推荐使用 Python 3.12。以下命令在 PowerShell 中运行。如需推送修改，请先使用具有写入权限的 GitHub 账号完成 Git 身份验证。

```powershell
git clone https://github.com/Shane-Chou/canoe-fault-injection-tool.git
Set-Location -LiteralPath .\canoe-fault-injection-tool
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location -LiteralPath .\CANoe工具
& ..\.venv\Scripts\python.exe -m app.main
Set-Location -LiteralPath ..
```

直接调用虚拟环境中的解释器即可，无需调整 PowerShell 脚本执行策略。使用 Releases 的 Windows 包时，`启动工具.cmd` 会寻找同级 `runtime` 目录。源码仓库保留应用、测试、用例和示例工程，`runtime` 随 Windows 包分发。

[requirements.txt](../requirements.txt) 声明依赖下限。当前 Windows 包采用 Python 3.12，界面使用 PyQt6，DBC 由 cantools 解析，Windows 接口使用 pywin32。PyYAML、openpyxl 分别用于用例文件处理，crccheck 和 python-can 用于校验及日志读取。源码安装可能解析到不同的依赖版本。

应用源码位于 [CANoe工具](../CANoe工具)，演示数据位于 [示例工程](../示例工程)。两者作为同级目录发布。只解压 Windows 工具包时可使用自有工程，示例按钮自动隐藏。开发时从仓库根目录执行测试。

## 数据流

```mermaid
flowchart TD
    A["用例文件 / 粘贴步骤"] --> B["用例库与步骤解析"]
    C["DBC"] --> D["报文与信号映射"]
    B --> D
    D --> E["活动故障表与编辑副本"]
    F["手动配置"] --> E
    E --> G["用例时间线 / 手动队列"]
    G --> H["故障服务与恢复记录"]
    H --> I["离线模拟"]
    H --> J["CANoe COM / 仿真工程副本"]
    I --> K["操作与技术日志"]
    J --> K
    J --> L["CANoe Write 日志"]
    C --> M["CRC 与计数器规则"]
    N["用户选择的 ASC / BLF"] --> O["逐帧只读校验"]
    M --> O
    O --> P["CSV 报告与规则快照"]
    O -. "跟踪 ASC 时显示最新状态" .-> E
```

### 源码导航

| 位置 | 职责 |
| --- | --- |
| [app/main.py](../CANoe工具/app/main.py) 与 [main_window.py](../CANoe工具/app/ui/main_window.py) | 创建 Qt 应用，协调连接、测量、用例批次及界面刷新 |
| [dbc_model.py](../CANoe工具/app/core/dbc_model.py) | DBC 解码、报文树、信号属性、原始值范围与内容指纹 |
| [case_library.py](../CANoe工具/app/core/case_library.py)、[case_plan.py](../CANoe工具/app/core/case_plan.py) | 文件与工作表分组、解析步骤、定位目标和生成时序 |
| [case_edits.py](../CANoe工具/app/core/case_edits.py)、[case_editor.py](../CANoe工具/app/ui/case_editor.py) | 编辑副本、调整时间、批量导出和表格交互 |
| [timeline.py](../CANoe工具/app/core/timeline.py)、[manual_queue.py](../CANoe工具/app/core/manual_queue.py) | 计划时刻、手动顺序、同步组、取消及恢复 |
| [fault_service.py](../CANoe工具/app/core/fault_service.py) | 请求校验、后台执行、活动状态、确认和恢复 |
| [canoe_client.py](../CANoe工具/app/core/canoe_client.py)、[project_workspace.py](../CANoe工具/app/core/project_workspace.py) | 模拟客户端、COM 会话、输入读回和工程副本准备 |
| [write_log.py](../CANoe工具/app/core/write_log.py) | 读取 CANoe Write 文本，独立于原始报文采集 |
| [protection.py](../CANoe工具/app/core/protection.py)、[crc_trace.py](../CANoe工具/app/core/crc_trace.py) | 编译规则、匹配通道与 CAN ID、读取原始字节并比较 CRC 和计数器 |
| [crc_monitor.py](../CANoe工具/app/ui/dialogs/crc_monitor.py)、[crc_rule.py](../CANoe工具/app/ui/dialogs/crc_rule.py) | 校验窗口、规则设置、跟踪状态、异常筛选和报告导出 |

## 工程与状态管理

加载用例后优先核对目标能否由当前 DBC 唯一定位。编辑期间保持文件与内存副本分离。开始执行后按计划时刻或队列顺序调度，实际确认时间受 Windows 线程调度、COM 和报文周期影响。

同一总线、报文与信号连续换值时保留初始恢复基准。组内多个写入在接口支持时可以成组提交。停止时先取消未来的动作，再尝试恢复已接管的输入。异常场景下应保留未确认的记录，避免把恢复失败误判成完成。

工具在运行目录中复制工程并处理可识别的本地路径引用。默认工作副本位于 `%LOCALAPPDATA%\Codex\canoe_tool\projects`。项目含外部资源或绝对路径时，请在受控环境中复核。真实 CANoe 模式仍需本机安装、许可、可用的 COM 接口和处于仿真总线模式的工程。

### v2.7 时间轴与追加

指定的开始时间相对队列起点。手动定时项在各自写入确认后计时，未指定开始时间的行保留自动排序。所有 COM 调用仍由工作线程调度。追加项绑定当前执行，提交与执行时分别检查所属任务。TxBench 按报文和干扰类型区分控制通道。

回归入口为 [test_time27.py](../tests/test_time27.py) 和 [test_tx261.py](../tests/test_tx261.py)。参照 [07 用例操作说明](usage.md) 在隔离的 Simulated Bus 中核对原始帧。

### 运行中生成的文件

| 路径 | 内容 |
| --- | --- |
| `logs/fault_injection.log` | 操作摘要和界面提示 |
| `logs/technical.log` | 执行编号、实际时刻、读回及恢复情况 |
| `logs/canoe_write.log` | 同步读取的 CANoe Write 窗口内容 |
| `configs/crc/<SHA-256>.json` | 与 DBC 内容绑定的本地校验配置 |
| `logs/crc/*_CRC.csv` 和同名 JSON | 逐帧结果及该次规则快照 |

## 运行自动化测试

在仓库根目录使用同一虚拟环境执行下列命令。第一条运行全部测试，第二条只运行 CRC 和滚动计数器测试。

```powershell
$env:QT_QPA_PLATFORM = "windows"
& .\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q --tb=short
& .\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q tests/test_crc25.py
```

[TxBench 路径回归测试](../tests/test_txbench_paths.py) 覆盖中英文解压目录、缺少示例的启动环境和干扰未就绪的诊断信息。

v2.7 在 Windows 上通过了 **282 项测试**，其中 43 项来自 [test_crc25.py](../tests/test_crc25.py)。覆盖示例工程副本、输入解析、计划执行、表格编辑、批量导出和日志校验等路径。测试使用模拟客户端、界面夹具和本地报文文件。实际 CANoe 工程的通信、信号权限、节点逻辑和被测功能仍需在目标仿真环境中验收。

## 版本归档与维护

- 查看某个版本的代码可打开对应的 [Git 标签](https://github.com/Shane-Chou/canoe-fault-injection-tool/tags)。对比最近两个版本可用 `git diff v2.6.3-fix1 v2.7 -- CANoe工具/app tests`。
- 发布时保留应用版本号、测试、匹配的用例与操作说明。对 Windows ZIP 计算 SHA-256，校验时对照 [版本记录](../CHANGELOG.md) 或同一 Release 的 `.sha256` 附件。
- 仓库收录版本源码及通用示例。日志、用户工作表、客户项目和本地配置不随仓库分发。已纳入 Git 的示例文件仍可能被本地工具修改，提交前请复核 `git status` 与 `git diff --cached`。
- 项目的原创内容在权利人授权范围内采用 [MITNC-1.0](../LICENSE)（SPDX 标识符 `LicenseRef-MITNC-1.0`）。打包工具、源码或示例时，凡包含受许可作品或其实质部分，均应随包附上完整的 `LICENSE`，保留第三方版权和许可声明。
- [PyQt6](https://pypi.org/project/PyQt6/) 提供 GPLv3 和商业许可。若组合程序的分发受 [GPLv3 第 5、7、10 条](https://spdx.org/licenses/GPL-3.0-only.html) 约束，MITNC 第 2 条要求保留的额外限制会与其冲突。分发前请核对适用的 PyQt6 授权。

## 数值输入控件

[IntegerInput](../CANoe工具/app/ui/number_input.py) 复用 Qt 的整数校验和特殊值显示，禁用步进按钮与滚轮改值。相关回归测试见 [test_number_input.py](../tests/test_number_input.py)。
