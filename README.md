**简体中文**　·　[English](README.en.md)　·　[한국어](README.ko.md)

# CANoe 故障注入工具

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

**把一张测试用例表变成可检查、可编辑、可重复执行的 CAN 信号时序。**

从 CSV 或 Excel 导入测试用例，用 DBC 定位信号，在 CANoe 仿真中安排输入、检查读回并恢复原值。发送端可自动更新 CRC 和滚动计数器，接收端可从 ASC 或 BLF 原始帧复核结果。

[下载 v2.7 Windows x64 免安装包](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Fault-Injection-Tool-v2.7-Windows-x64.zip) · [示例工程](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Examples-v2.7.zip) · [纯源码](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Source-v2.7.zip) · [所有发布版本](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases) · [版本对照与校验值](CHANGELOG.md) · [操作手册](docs/usage.md) · [开发与测试](docs/development.md)

**v2.7** 支持为每个信号单独设置开始时间和持续时间。执行中按 `Ctrl+Enter` 可追加故障。[07 号用例](示例工程/configs/cases/07_TxBench独立时间轴.csv) 让 `SampleValue` 保持 50 达 30 秒，期间先后注入 CRC 和计数器故障。两种干扰也可以重叠，分别到期，原信号继续按原计划计时。

日常使用只需下载 Windows x64 免安装包，解压后双击 `CANoe工具/启动工具.cmd`，再选择自己的工程和 DBC。无需安装 Python。

![v2.5 的活动故障表。点火状态保持 6 秒，车速在第 3 秒从 80 改为 30](docs/images/schedule.png)

图中的 `SYNC-01` 一次安排两路信号。点火信号从第 0 秒保持到第 6 秒，车速前 3 秒为 80，后 3 秒为 30。两段车速之间直接换值。表内的“计划开始”和“实际下发”分别用于核对预定时序与执行时序。

## 第一次使用

1. 要运行下面的演示，请将工具包与示例包解压到同一个可写目录，确保 `CANoe工具` 与 `示例工程` 两个文件夹并列。双击 `CANoe工具/启动工具.cmd`。若工具已打开，请重启。
2. 首次演练请选择 **离线模拟**。在左侧确认已加载 `testTFS.dbc`，需要时选择 [示例数据库](示例工程/canoe_project/simcan1/testTFS.dbc)。导入用例后可以先检查计划。
3. 单击 **批量导入**，选择 [01_车速分段.csv](示例工程/configs/cases/01_车速分段.csv)。在用例库中双击这一条，将它载入活动故障表。核对下表中的三个时刻。
4. 依次选择 **连接 → 启动测量 → 开始用例**。观察第 10、11 秒的切换。最后一行保持为 0 时，点击 **结束并恢复**，检查操作日志和恢复结果。

| 相对起点 | 示例目标 | 输入值 | 持续时间 | 下一步 |
| --- | --- | ---: | --- | --- |
| 0 s | `CAN1.EngineStatus.Velocity` | 200 | 10 s | 保留最初的恢复值 |
| 10 s | 同一信号 | 50 | 1 s | 直接切换到下一段 |
| 11 s | 同一信号 | 0 | 到结束 | 结束用例时尝试恢复初值 |

如果只想检查 CRC，可直接打开 **CRC 校验 → 运行示例**，无需连接 CANoe。

## 三种工作方式

| 使用场景 | 从哪里开始 | 能核对什么 |
| --- | --- | --- |
| 离线演练 | 在主窗口选择“离线模拟” | 变量映射、时间计算、队列顺序和恢复逻辑 |
| CANoe 仿真工程 | 选择“真实 CANoe”和本地 `.cfg`，工程使用 Simulated Bus | 测量、工程输入及读回、CANoe Write 输出和执行日志 |
| 原始报文分析 | 打开“CRC 校验”，选择 ASC、BLF，或跟踪追加写入的 ASC | 已配置报文的实际字段、计算结果、重复、跳变与越界 |

真实 CANoe 模式需要本机安装并授权的 CANoe。工具会准备工程工作副本，检查工程状态和测量条件。请使用隔离的仿真工程。当前工具的运行范围限于仿真测试和日志分析。

## 怎么组织一次测试

- **单条与手动队列**　从 DBC 树选择信号，填写物理值或原始值。可以单条执行，也可按 `Ctrl+Enter` 加入队列，拖动调整顺序后一次执行。运行期间相同目标的新值沿用原来的恢复基准。
- **批量导入与选择**　支持 CSV、XLSX、TXT 和兼容的 YAML 用例。用 `Ctrl+L` 打开用例库，按文件、工作表、用例编号或标题查找。可以跨文件勾选，一批用例使用同一份 DBC。
- **调整时序**　双击蓝色的输入值、计划开始或持续时间，按 Enter 提交。可用 `F2` 编辑、`Ctrl+Z` 撤销、`Alt+↑/↓` 排序、Shift 拖动调整同步组。编辑在副本中完成，批量导出可生成新表。
- **同步输入**　同一计划时刻可安排不同信号。支持成组提交的工程可以一次应用一组输入。普通接口连续写入后逐项检查读回，实际时间取决于 COM 调用和仿真调度。
- **停止与恢复**　有保持项的用例可在检查完成后点击“下一用例”。“结束并恢复”会取消剩余步骤并尝试恢复。遇到失败或恢复未确认时，查看技术日志再继续下一批。

### 随包用例

| 文件 | 建议核对的内容 | 配套数据库 |
| --- | --- | --- |
| [01 车速分段](示例工程/configs/cases/01_车速分段.csv) | 中文别名、连续换值与末段保持 | `testTFS.dbc` |
| [02 多信号时序](示例工程/configs/cases/02_多信号时序.csv) | 宽表中同一行的多个信号 | `testTFS.dbc` |
| [03 点火、门锁、车窗](示例工程/configs/cases/03_点火门锁车窗.csv) | 跨报文输入与小数秒 | `testTFS.dbc` |
| [04 发动机多信号](示例工程/configs/cases/04_发动机多信号_离线.csv) | 离线演练及预期列处理 | [demo.dbc](示例工程/sample_dbc/demo.dbc) |
| [05 批量选择](示例工程/configs/cases/05_批量选择示例.csv) | 同一文件的多条用例与批次切换 | `testTFS.dbc` |
| [06 双信号同步](示例工程/configs/cases/06_双信号同步.csv) | 同报文与跨报文的两个同步场景 | `testTFS.dbc` |
| [07 独立时间轴](示例工程/configs/cases/07_TxBench独立时间轴.csv) | 信号定时、CRC 偏移和计数器冻结 | [TxBench/testTFS.dbc](示例工程/examples/TxBench/testTFS.dbc) |

更多输入示例、时间单位、同名信号处理和常见问题见 [测试人员指南](docs/testing.md)。

## CRC 与滚动计数器

![CRC 示例的仅异常视图，包含一次 CRC 不匹配、一次计数器重复和一次跳变](docs/images/crc.png)

[示例 DBC](示例工程/sample_dbc/CRC_Demo.dbc) · [两条规则](示例工程/configs/crc_demo/rules.json) · [16 帧原始记录](示例工程/configs/crc_demo/example.asc) · [逐帧校验报告](示例工程/configs/crc_demo/示例校验报告.csv)

示例包中的接收记录共 16 帧。11 帧通过，2 帧用于建立各报文的计数基准，另有 3 帧异常。选择“仅异常”后，可对照以下结果验证工具。

| 时间 | 报文 | 实际值 | 期望值 | 判定 |
| --- | --- | --- | --- | --- |
| 0.030 s | `BenchStatus` · `0x321` | `0x84` | `0x85` | CRC 不匹配 |
| 0.040 s | 同上 | 1 | 2 | 计数器重复 |
| 0.050 s | 同上 | 4 | 2 | 计数器跳变 |

- 工具按名称提示候选字段。项目通信规范决定算法、覆盖范围、固定 Data ID 和计数区间。支持 12 种 CRC 预设和自定义参数，可单独启用 CRC 或计数器。
- `simcan1/testTFS.dbc` 没有 CRC 字段。练习编辑时请加载 `CRC_Demo.dbc`，导入配套 JSON 后打开 `example.asc`。规则按 DBC 内容的 SHA-256 指纹区分。
- **跟踪 ASC** 从当前文件末尾读取新增完整记录。活动故障表显示该通道、该报文最近一帧的结果。完整报告和规则快照保存在 `logs/crc/`。
- 发送端可在离线仿真和 CANoe Simulated Bus 工作副本中更新 CRC 和计数器。手动干扰示例需要 TxBench 与匹配的规则。接收校验只读取记录帧。当前不支持 ARXML 解析和完整的 AUTOSAR E2E 状态机。

## 怎么判断测试结果

| 证据 | 可以说明什么 | 建议继续核对 |
| --- | --- | --- |
| 活动故障表、技术日志 | 是否已下发、读回何值、是否成功恢复 | 实际时刻与预定时刻的差异 |
| 工程 FI 处理器回执 | 工程对命令给出了应答 | 对于干扰请求，“仅回执”仍需检查实际报文 |
| ASC 或 BLF 校验结果 | 报文是否满足当前启用的规则 | 通道、记录方向、丢帧及规则版本 |
| CANoe 工程输出与被测功能响应 | 观察到的行为 | 用例预期、时间容差和最终判定 |

## 版本与维护

[版本历史](CHANGELOG.md)收录 v2.0 至 v2.7 的源码标签、变更及下载入口。

当前源码的模块职责、测试指令、工程副本和日志路径见 [开发与测试](docs/development.md)。项目包含 Windows 运行环境和第三方依赖的使用说明。使用工程样例和分发文件时，请遵守对应组件的授权条件。

## 许可证

本项目的原创内容在权利人授权范围内采用 [MIT + NO CLAUDE License（MITNC-1.0）](LICENSE)。除第 2 条列明的 Anthropic, PBC 等主体外，符合许可条件的使用者可商用、修改、分发和销售副本。再分发时须保留版权声明、许可声明及第 2 条的限制。第三方组件和素材沿用各自的许可。

---

**简体中文**　·　[English](README.en.md)　·　[한국어](README.ko.md)
