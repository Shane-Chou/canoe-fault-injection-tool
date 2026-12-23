[简体中文](usage.md) · **English** · [한국어](usage.ko.md) · [Home](../README.en.md)

# CANoe Fault Injection Tool v2.7 user guide

Case 07 holds `SampleValue` at 50 while the same message carries CRC and counter faults. You can add a second fault during the run and watch each one end on its own. The Chinese labels below match the application.

## Choose your downloads

- For your own project, download the [portable Windows x64 app](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Fault-Injection-Tool-v2.7-Windows-x64.zip). It includes Python.
- To follow the examples, also download the [example projects](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Examples-v2.7.zip). Extract both packages into a new writable directory. Keep `CANoe工具` and `示例工程` side by side. Double-click `CANoe工具/启动工具.cmd`. Restart the tool if you add examples later.
- For an offline rehearsal, select **离线模拟** (offline simulation), load `canoe_project/simcan1/testTFS.dbc` and import [Case 01](../示例工程/configs/cases/01_车速分段.csv). Connect, start measurement and run the case. The value starts at 200, changes to 50 after 10 seconds and holds at 0 one second later. Click **结束并恢复** to stop and restore inputs.

## Run case 07 in CANoe

Use a licensed local installation of CANoe with an isolated **Simulated Bus**. Resolve unsaved changes in the current configuration and check whether any active measurement can be stopped. The tool prepares a working copy.

1. With no active connection or pending plan, open **发送端 CRC → 手动干扰示例** (sender CRC → manual fault example). Check **下次测量启用发送规则** (enable rules for the next measurement). The example defaults to offline mode. Return to the main window and select **真实 CANoe**.
2. Check that `Configuration2.cfg`, `testTFS.dbc` and `rules.json` all come from [examples/TxBench](../示例工程/examples/TxBench). The file with the same DBC name in simcan1 belongs to another project.
3. Click **连接** (connect), then **启动测量** (start measurement). Look for **TxBench 干扰已就绪** in the log. Clear **仅预演** (dry run) to write inputs. If the ready message is missing, check the example path and rules, reconnect and start measurement from the tool.
4. Click **批量导入** (batch import). Open [07_TxBench独立时间轴.csv](../示例工程/configs/cases/07_TxBench独立时间轴.csv), review the five rows in the active faults table and click **执行队列** (run queue).

| Planned start | Input or fault | Duration |
| --- | --- | --- |
| 0 s | BenchStatus.SampleValue = 50 | 30 s |
| 2 s | BenchDetail.DetailValue = 1 | 9 s |
| 5 s | Add 1 to the BenchStatus CRC | 5 s |
| 15 s | Freeze the BenchStatus counter | 3 s |
| 25 s | Add 1 to the BenchStatus CRC again | 2 s |

## Edit a plan or add a fault during execution

- **Try an overlap.** Around second 6, select the `BenchStatus` message row and freeze the counter for three frames. Click **运行中追加** (**追加** in compact mode) or press `Ctrl+Enter` and confirm. This extra action is separate from the CSV. The CRC offset should continue after the freeze ends. `SampleValue` should stay at 50 with its original timer.
- **Build your own plan.** Before starting, click **加入队列** to queue each input. Double-click **计划开始** or press `F2`. Enter `0`, `1.5s` or `500ms` relative to the start of the queue. Plain numbers mean seconds. CSV fields `start_ms` and `duration_ms` use milliseconds. Enter `自动` to return to sequential execution. Each timed input starts counting down when its write is confirmed.
- **Resolve conflicts.** Assign a target once per start time. A target currently controlled by the plan cannot be added again. A future scheduled step takes over an earlier live addition to that target. Stop an addition individually or click **结束并恢复** to stop the run and restore inputs. Live additions affect only the current run. Export edited cases to a new file.

## Verify the result

Inspect CAN1 frames `0x321` and `0x322` in CANoe Trace. Save an ASC file with Logging and open it under **CRC 校验** with the matching rules. CANoe Write shows application events. Use the raw trace to verify transmitted bytes.

In a CANoe 13.0.117 comparison, the value stayed at 50 for 303 consecutive frames in both runs, with and without faults. The observed interval was about 30.30 seconds. Write confirmation and the message period affect the interval on the bus. The test covered TxBench simulation. Check receiver diagnostics, fallback and recovery separately against the ECU requirements.

## Commercial use and redistribution

[MITNC-1.0](../LICENSE) permits eligible users to use the project's original, licensed material commercially and to modify, distribute and sell copies. Anthropic, PBC and the other parties defined in Section 2 receive no rights.

- **When sharing source code or a modified version**, include the full `LICENSE` to preserve the copyright notice, permission notice and Section 2. Redistribution, sublicensing and derivative works remain subject to Section 2.
- **Before distributing the portable app**, check the licenses for Python, PyQt6 and other third-party components separately. If GPLv3 applies to the whole application, the additional restrictions in Section 2 of MITNC conflict with it. Running CANoe requires a separate license from Vector.
