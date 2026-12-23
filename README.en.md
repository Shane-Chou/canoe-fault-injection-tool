[简体中文](README.md)　·　**English**　·　[한국어](README.ko.md)

# CANoe Fault Injection Tool

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

**Turn a test case spreadsheet into a CAN signal sequence you can review, edit and replay.**

Import cases from CSV or Excel, map inputs to DBC signals and run them in a CANoe simulation. Review readbacks and restore the original inputs. The sender can update CRCs and rolling counters automatically. Check the transmitted bytes in ASC or BLF traces.

[Download v2.7 for Windows x64](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Fault-Injection-Tool-v2.7-Windows-x64.zip) · [Example projects](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Examples-v2.7.zip) · [Source only](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases/download/v2.7/CANoe-Source-v2.7.zip) · [All releases](https://github.com/Shane-Chou/canoe-fault-injection-tool/releases) · [Changelog and checksums](CHANGELOG.md) · [User manual](docs/usage.en.md) · [Development and tests](docs/development.md)

**v2.7** lets you set each signal’s start time and duration independently. Press `Ctrl+Enter` to add a fault during a run. [Case 07](示例工程/configs/cases/07_TxBench独立时间轴.csv) holds `SampleValue` at 50 for 30 seconds while injecting CRC and counter faults in sequence. The two faults can also overlap and end independently without restarting the signal timer.

For your own project, extract the Windows x64 package, double-click `CANoe工具/启动工具.cmd` and select your configuration and DBC. Python is included.

The interface is in Chinese. The [English user guide](docs/usage.en.md) pairs the on-screen labels with instructions for running case 07.

![The v2.5 active faults table shows a six-second ignition input and a speed change from 80 to 30 at three seconds.](docs/images/schedule.png)

In `SYNC-01`, the ignition signal stays at 1 for six seconds. Speed starts at 80 and changes directly to 30 after three seconds. Compare **计划开始** (scheduled start) with **实际下发** (actual dispatch) to check timing.

## First run

1. To follow the demo, extract both the Windows and example ZIPs into one writable folder. Keep `CANoe工具` and `示例工程` side by side. Run `CANoe工具/启动工具.cmd` or restart the tool if it is already open.
2. Choose **离线模拟** (offline simulation). Check that `testTFS.dbc` is loaded on the left. If necessary, select **加载 DBC** (load DBC) and open the [sample database](示例工程/canoe_project/simcan1/testTFS.dbc).
3. Select **批量导入** (batch import) and open [01_车速分段.csv](示例工程/configs/cases/01_车速分段.csv). Double-click the case in **用例库** (case library) to load it into **活动故障** (active faults). Review the three start times below.
4. Select **连接** (connect), **启动测量** (start measurement), then **开始用例** (run case). Watch the value change at 10 and 11 seconds. Once it holds at 0, select **结束并恢复** (end and restore) and check the operation log for the restoration result.

| Elapsed time | Target | Value | Duration | What to expect |
| --- | --- | ---: | --- | --- |
| 0 s | `CAN1.EngineStatus.Velocity` | 200 | 10 s | The tool saves the original value for restoration. |
| 10 s | Same signal | 50 | 1 s | The value changes directly from 200 to 50. |
| 11 s | Same signal | 0 | Until stopped | Ending the case triggers a restoration attempt. |

To try the CRC checker without connecting to CANoe, select **CRC 校验 → 运行示例** (CRC check → Run example).

## Three ways to use the tool

| Task | Where to start | What you can check |
| --- | --- | --- |
| Rehearse offline | Choose **离线模拟** in the main window. | Signal mapping, timing calculations, queue order and restoration logic |
| Test a CANoe simulation | Choose **真实 CANoe**, open a local `.cfg` and use Simulated Bus. | Measurement state, writes, readbacks, CANoe Write output and execution logs |
| Analyze raw frames | Open **CRC 校验**, load an ASC or BLF file, or follow an ASC file as it grows. | Received and expected values, repeated counters, unexpected jumps and out-of-range values |

The CANoe connection requires a licensed local installation. The tool prepares a working copy of the project and checks the project and measurement state. Use an isolated simulation project. The supported scope covers simulation testing and log analysis.

## Plan and run a test

- **Single inputs and manual queues.** Select a signal in the DBC tree and enter a physical or raw value. Apply it individually or press `Ctrl+Enter` to queue it. Drag rows to reorder them. Updating the same target preserves the original value for restoration.
- **Batch selection.** Import CSV, XLSX, TXT or compatible YAML cases. Open the library with `Ctrl+L` and search by file, worksheet, case ID or title. Select cases across files that use the same DBC.
- **Timing edits.** Double-click a blue value, start time or duration and press Enter to apply. Use `F2` to edit, `Ctrl+Z` to undo, `Alt+↑/↓` to reorder and Shift-drag to change synchronization groups. The tool edits a copy and can export the batch to a new workbook.
- **Concurrent inputs.** Different signals can share a scheduled start. Projects with a group interface can apply them together. Standard interfaces write them in sequence and check each readback. COM latency and simulation scheduling affect actual timing.
- **Stopping and restoring.** For a case with a held input, select **下一用例** (next case) after reviewing the result. **结束并恢复** cancels pending steps and attempts restoration. Check **技术日志** (technical log) if an operation fails or restoration remains unconfirmed.

### Included test cases

| File | What it demonstrates | Database |
| --- | --- | --- |
| [01 Speed sequence](示例工程/configs/cases/01_车速分段.csv) | Chinese aliases, direct value changes and a final hold | `testTFS.dbc` |
| [02 Multiple signals](示例工程/configs/cases/02_多信号时序.csv) | Several signal columns in one row | `testTFS.dbc` |
| [03 Ignition, locks and windows](示例工程/configs/cases/03_点火门锁车窗.csv) | Inputs across messages and fractional seconds | `testTFS.dbc` |
| [04 Engine signals](示例工程/configs/cases/04_发动机多信号_离线.csv) | Offline rehearsal and expected-value columns | [demo.dbc](示例工程/sample_dbc/demo.dbc) |
| [05 Batch selection](示例工程/configs/cases/05_批量选择示例.csv) | Multiple cases in one file and transitions between cases | `testTFS.dbc` |
| [06 Two synchronized signals](示例工程/configs/cases/06_双信号同步.csv) | Signals in the same message and in different messages | `testTFS.dbc` |
| [07 Independent timing](示例工程/configs/cases/07_TxBench独立时间轴.csv) | Timed signals, CRC offset and counter freeze | [TxBench/testTFS.dbc](示例工程/examples/TxBench/testTFS.dbc) |

The [tester’s guide](docs/testing.md) covers input formats, time units, ambiguous signal names and troubleshooting.

## CRC and rolling counters

![The CRC example filtered to show one CRC mismatch, one repeated counter and one counter jump.](docs/images/crc.png)

[Sample DBC](示例工程/sample_dbc/CRC_Demo.dbc) · [Two rules](示例工程/configs/crc_demo/rules.json) · [16-frame trace](示例工程/configs/crc_demo/example.asc) · [Frame-by-frame report](示例工程/configs/crc_demo/示例校验报告.csv)

The example contains 16 frames. Eleven pass, two establish the initial counter values for the two messages, and three show errors. Select **仅异常** (errors only) to compare your results with this table.

| Time | Message | Received | Expected | Finding |
| --- | --- | --- | --- | --- |
| 0.030 s | `BenchStatus` · `0x321` | `0x84` | `0x85` | CRC mismatch |
| 0.040 s | `BenchStatus` · `0x321` | 1 | 2 | Repeated counter |
| 0.050 s | `BenchStatus` · `0x321` | 4 | 2 | Counter jump |

- The tool suggests fields by name. Use your communication specification to set the algorithm, covered bytes, fixed Data ID and counter range. Choose from 12 CRC presets or define custom parameters. CRC and counter checks can run independently.
- The `simcan1/testTFS.dbc` file has no CRC field. To practice editing rules, load `CRC_Demo.dbc`, import the matching JSON and open `example.asc`. The tool associates rules with the SHA-256 fingerprint of the DBC contents.
- **跟踪 ASC** (follow ASC) starts at the end of the file and reads complete records as they arrive. The active faults table shows the latest frame result for each matching channel and message. Full reports and rule snapshots are saved in `logs/crc/`.
- The sender can update counters and CRCs offline or in a CANoe Simulated Bus working copy. Manual disturbance examples run only in the optional TxBench example. Receive checks read the recorded frames. ARXML parsing and the full AUTOSAR E2E state machine remain unsupported.

## Interpret the results

| Evidence | What it tells you | What to check next |
| --- | --- | --- |
| Active faults and technical logs | Dispatch, readback and restoration status | Actual versus scheduled times |
| Project fault injection (FI) acknowledgment | The project responded to the command. | For **仅回执** (acknowledgment only), inspect the actual frames. |
| ASC or BLF analysis | Whether frames satisfy the enabled rules | Channel, direction, missing frames and rule version |
| CANoe output and system response | Observed behavior | Expected behavior, timing tolerance and the final test verdict |

## Versions and maintenance

The [changelog](CHANGELOG.md) lists source tags, changes and downloads from v2.0 through v2.7.

See [Development and tests](docs/development.md) for the code structure, test commands, project copies and log locations. The Windows packages include a Python runtime and third-party dependencies. Follow the applicable licenses when using or distributing the examples and components.

## License

The [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) applies to original material the project has the right to license. It permits commercial use, modification, distribution and sale of copies subject to its terms. Section 2 excludes Anthropic, PBC and other defined parties. Redistributors must preserve the copyright notice, permission notice and Section 2. Third-party components and materials retain their own licenses.

---

[简体中文](README.md)　·　**English**　·　[한국어](README.ko.md)
