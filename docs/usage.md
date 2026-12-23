**简体中文** · [English](usage.en.md) · [한국어](usage.ko.md) · [返回首页](../README.md)

# CANoe 故障注入工具 v2.7 使用说明

想先把 `SampleValue` 固定在 50，再让同一报文的 CRC 出错几秒？用下方的 07 用例即可观察信号、CRC 和计数器各自开始和恢复的过程。

## 选择下载文件

- 使用自己的工程只需 [Windows x64 免安装包](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Fault-Injection-Tool-v2.7-Windows-x64.zip)，已包含 Python。
- 运行演示时另下 [示例工程包](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Examples-v2.7.zip)。将两包解压到新的可写目录，让 `CANoe工具` 和 `示例工程` 两个文件夹并列。双击 `CANoe工具/启动工具.cmd`。后加示例包时请重启工具。
- 首次使用可选**离线模拟**，加载 `canoe_project/simcan1/testTFS.dbc`，批量导入 [01 车速分段](../示例工程/configs/cases/01_车速分段.csv)。连接、启动测量并开始用例。预期先为 200，10 秒后切到 50，1 秒后归零并保持。点击**结束并恢复**退出。

## 在真实 CANoe 仿真中运行 07

使用已安装并授权的 CANoe 和隔离的 **Simulated Bus**。先处理当前工程的未保存修改。工具会准备工作副本。若已有测量在运行，先确认它可以停止。

1. 在未连接且没有计划的窗口打开 **发送端 CRC → 手动干扰示例**。确认勾选 **下次测量启用发送规则**。入口默认离线，回主窗口选择 **真实 CANoe**。
2. 确认 `Configuration2.cfg`、`testTFS.dbc` 和 `rules.json` 均来自 [examples/TxBench](../示例工程/examples/TxBench)。simcan1 的同名 DBC 用于另一套示例。
3. 依次点击 **连接 → 启动测量**。日志应出现 **TxBench 干扰已就绪**。取消 **仅预演** 才会实际写入。若提示未就绪，先检查示例目录和规则是否匹配，再重新连接并从工具启动测量。
4. 点击 **批量导入**，选择 [07_TxBench独立时间轴.csv](../示例工程/configs/cases/07_TxBench独立时间轴.csv)。核对活动故障中的五行，点击 **执行队列**。

| 计划开始 | 输入或干扰 | 持续时间 |
| --- | --- | --- |
| 0 秒 | BenchStatus.SampleValue = 50 | 30 秒 |
| 2 秒 | BenchDetail.DetailValue = 1 | 9 秒 |
| 5 秒 | BenchStatus CRC 偏移 +1 | 5 秒 |
| 15 秒 | BenchStatus 计数器冻结 | 3 秒 |
| 25 秒 | BenchStatus CRC 再次偏移 +1 | 2 秒 |

## 运行中追加与调整计划

- **追加实验**　在第 6 秒左右选中 `BenchStatus` 报文行，设置计数器冻结 3 帧，点击 **运行中追加**（窄窗口显示 **追加**），或按 `Ctrl+Enter` 并确认。这一步不在 CSV 中。预期冻结结束后 CRC 偏移继续，`SampleValue` 仍为 50，计时不重启。
- **自己编排**　运行前点 **加入队列** 保存每项配置，双击“计划开始”或按 `F2`。填 `0`、`1.5s` 或 `500ms` 指定相对队列起点的时间。默认单位为秒，CSV 的 `start_ms` 和 `duration_ms` 用毫秒。输入“自动”恢复顺序执行。定时项从各自写入确认后计时。
- **避免冲突**　同一时刻同一目标只赋一次值。计划正在控制的目标不能重复追加。若计划稍后才开始，届时它会接替同目标的临时追加项。可单独停止追加项，或点 **结束并恢复** 一并清理。追加只影响本次执行，保存编辑过的用例请导出到新文件。

## 检查结果

在 CANoe Trace 查看 CAN1 的 `0x321` 和 `0x322`，通过 Logging 保存 ASC，再用 **CRC 校验** 载入匹配规则复核。CANoe Write 提供运行消息。确认具体字节时以原始帧为准。

一次 CANoe 13.0.117 对照测试中，干扰组和无干扰组均连续 303 帧保持 50，总线可见时长约 30.30 秒。写入确认延迟和报文周期会影响可见时长。此结果仅覆盖 TxBench 仿真，接收 ECU 的诊断、降级和恢复需按项目需求单独验证。

## 商用与再分发

[MITNC-1.0](../LICENSE) 允许符合条件的使用者将本项目获授权的原创内容用于商业项目，也允许修改、分发和销售副本。第 2 条列明的 Anthropic, PBC 等主体不获授权。

- **分享源码或修改版时**，请随包附上完整的 `LICENSE`，以保留版权声明、许可声明及第 2 条。再分发、再许可和衍生作品均须保留第 2 条的限制。
- **分发免安装包时**，请另行核对 Python、PyQt6 和其他第三方组件的许可。若整个应用须按 GPLv3 分发，MITNC 第 2 条的额外限制会与之冲突。使用真实 CANoe 仍需单独取得 Vector 授权。
