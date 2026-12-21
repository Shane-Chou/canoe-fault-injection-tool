"""故障编排服务：串行命令队列 + Ack 轮询 + 超时降级。

- 所有 COM 调用都必须通过 Worker 线程执行，本类仅提供纯逻辑与阻塞调用，
  由上层 Worker 决定线程模型（见 ``app/workers``）。
- 支持 dry-run：只产出 CAPL 指令字符串，不真正写 CANoe。
"""
from __future__ import annotations

import dataclasses
from decimal import Decimal, InvalidOperation
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from .canoe_client import CanoeClient, CanoeError
from .dbc_model import DbcModel
from .bench_lab import BenchLab, trial
from .models import (
    ActiveFault,
    FaultRequest,
    FaultStatus,
    FaultType,
    TriggerMode,
    ValueKind,
)
from .timeline import Timeline
from .manual_queue import ManualTimeline
from .validators import check_signal_value, ensure_required

ACK_POLL_INTERVAL_MS = 50


class FaultError(RuntimeError):
    """故障注入业务异常（校验失败 / 执行失败）。"""


def _min_ack_timeout(duration_ms: int | None) -> int:
    """超时降级策略：定时故障按剩余时长截断，最长 3000ms，最短 500ms。

    - duration_ms 为空 -> 3000ms；
    - 否则 `max(500, min(duration_ms, 3000))`，避免短故障因 Ack 稍慢而误报超时。
    """
    if not duration_ms:
        return 3000
    return max(500, min(int(duration_ms), 3000))


@dataclass
class _Command:
    """一条待执行的 CAPL 指令。"""

    kind: str  # inject / stop / recover_all
    req: FaultRequest | None = None
    fault_id: str | None = None
    expected_active: ActiveFault | None = None
    append_to: Timeline | None = None


@dataclass
class ServiceState:
    """与 UI 交互的纯数据快照，便于 Worker 通过 Qt signal 回传。"""

    active: list[ActiveFault] = field(default_factory=list)
    connected: bool = False
    running: bool = False
    queue_depth: int = 0
    last_message: str = ""
    plan: object = None
    rows: tuple = ()
    plan_running: bool = False
    plan_origin: float | None = None


class FaultService:
    """故障注入业务编排核心。

    串行执行所有指令：同一时刻只处理一条命令，Ack 通过 CAPL 回写
    ``FI::Ack``（格式 ``ok:<faultId>`` / ``err:<faultId>:<code>``）。
    """

    def __init__(
        self,
        client: CanoeClient,
        dbc: DbcModel | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self._client = client
        self._dbc = dbc
        self._log = log or (lambda msg: None)
        self._queue: "queue.Queue[_Command | None]" = queue.Queue()
        self._active: dict[str, ActiveFault] = {}
        self._deadlines: dict[str, float] = {}
        self._lab_jobs = {}
        self._verified_signals: dict[str, tuple[FaultRequest, tuple]] = {}
        self._demo_velocity_fault: tuple[str, int] | None = None
        self._demo_ignition_fault: tuple[str, int] | None = None
        self._requests: dict[str, FaultRequest] = {}  # 供 replay 重建请求
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._watchdog: threading.Thread | None = None
        self._watchdog_stop = threading.Event()
        self._was_disconnected = False
        self._running = False
        self._last_message = ""
        self._plan = None
        self._stopping_ids = set()
        self._recover_pending = False
        self._on_state: Callable[[ServiceState], None] | None = None

    def set_dbc_model(self, dbc: DbcModel | None) -> None:
        self._dbc = dbc

    # ------------------------------------------------------------------
    # 状态回调（供 Worker 桥接到 Qt signal）
    # ------------------------------------------------------------------
    def set_state_callback(self, cb: Callable[[ServiceState], None]) -> None:
        self._on_state = cb

    def snapshot(self) -> ServiceState:
        connected = self._client.is_connected()
        running = self._client.is_measurement_running()
        with self._lock:
            return ServiceState(
                active=list(self._active.values()),
                connected=connected,
                running=running,
                queue_depth=self._queue.qsize(),
                last_message=self._last_message,
                plan=self._plan,
                rows=tuple(dataclasses.replace(s) for s in self._plan.steps) if self._plan else (),
                plan_running=self.plan_running,
                plan_origin=self._plan.origin if self._plan else None,
            )

    def _set_message(self, msg: str) -> None:
        self._last_message = msg
        self._log(msg)

    def _emit(self) -> None:
        if self._on_state:
            try:
                self._on_state(self.snapshot())
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start_worker(self) -> None:
        """启动后台线程串行消费命令队列。"""
        with self._lock:
            if self._running:
                return
            context_factory = self._client.worker_context_factory()
            self._running = True
        self._worker = threading.Thread(
            target=self._run_consumer, args=(context_factory,), name="FaultServiceWorker", daemon=True
        )
        self._worker.start()
        self._watchdog_stop.clear()
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, name="FaultServiceWatchdog", daemon=True
        )
        self._watchdog.start()

    def stop_worker(self) -> None:
        self.cancel_plan("关闭后台执行通道")
        with self._lock:
            self._running = False
        self._watchdog_stop.set()
        self._queue.put(None)

    def _watchdog_loop(self) -> None:
        """断连检测：周期性检查连接状态，断连时标记活动故障并清空队列。

        仅在「已连接 -> 断连」的跳变沿触发一次，避免每秒重复写日志。
        """
        while not self._watchdog_stop.is_set():
            try:
                connected = self._client.is_connected()
            except Exception:
                connected = False
            if not connected and not self._was_disconnected:
                self._handle_disconnect()
            self._was_disconnected = not connected
            self._watchdog_stop.wait(1.0)

    def _handle_disconnect(self) -> None:
        """断连时：活动故障标 unknown，并清空排队中的命令。"""
        drained = self._drain_queue()
        with self._lock:
            self._recover_pending=False
            self._stopping_ids.clear()
        self._mark_all_unknown("CANoe 已断开，活动故障状态不可信")
        if drained:
            self._log(f"断连：已丢弃 {drained} 条排队中的命令")
        self._emit()

    def _drain_queue(self) -> int:
        """丢弃队列中尚未执行的命令，返回丢弃条数（保留停止哨兵 None）。"""
        drained = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return drained
            if item is None:
                self._queue.put(item)  # 保留停止哨兵
                return drained
            self._queue.task_done()
            drained += 1

    # ------------------------------------------------------------------
    # 对外操作（线程安全，入队）
    # ------------------------------------------------------------------
    def submit(self, req: FaultRequest, *, append_to=None) -> str:
        """入队一条故障注入命令，返回分配的 fault_id（异步执行）。

        入队前做同步校验（字段、连接、测量状态、信号存在性、fault_id 重复），
        校验失败抛 FaultError；实际注入由 Worker 线程异步执行。
        """
        if not self._running:
            raise FaultError("后台执行通道未运行，请重新连接")
        if self._recover_pending:
            raise FaultError("正在恢复，完成后可再次注入")
        target = (req.bus.casefold(),req.message_name,req.signal_name,req.fault_type)
        if append_to is not None:
            if append_to is not self._plan or append_to.done or append_to.cancel.is_set():
                raise FaultError("当前计划已结束或正在恢复，未追加")
            if req.dry_run:
                raise FaultError("仅预演不能追加到正在执行的计划")
            if target in append_to.live:
                raise FaultError("该目标的同类故障正在执行，请等待该项完成。其他信号、CRC 和计数器可以分别追加。")
        elif self.plan_running and target in self._plan.targets:
            raise FaultError("此信号正在按用例执行。结束用例后可手动更新该信号。")
        self._validate(req)
        active = self._active_signal(req)
        fault_id = (active.fault_id if active else req.fault_id) or uuid.uuid4().hex[:12]
        self._log(f"单条请求 {fault_id} {req.bus} {req.message_name}.{req.signal_name or req.fault_type.value} "
                  f"值={req.value} 触发={req.trigger_mode.value} 时长={req.duration_ms} 预演={req.dry_run}")
        self._queue.put(_Command(kind="inject", req=req, fault_id=fault_id, append_to=append_to))
        self._emit()
        return fault_id

    def _validate(self, req: FaultRequest) -> None:
        try:
            ensure_required(req)
        except ValueError as exc:
            raise FaultError(str(exc)) from exc
        if not self._client.is_connected():
            raise FaultError("CANoe 未连接")
        if not self._client.is_measurement_running():
            raise FaultError("CANoe 未在测量中")
        lab = self._lab_request(req)
        if lab:
            try:
                trial(req)
            except ValueError as exc:
                raise FaultError(str(exc)) from exc
            if req.fault_id and req.fault_id in self._active:
                raise FaultError("重复的故障编号")
            return
        if req.protection_request and not req.dry_run and self._dbc:
            from .bench_fixture import DBC, NAMES
            if getattr(self._dbc,'digest',None)==DBC and req.message_name in NAMES:
                if not getattr(self._client, 'tx_fields', None):
                    raise FaultError('TxBench 干扰未就绪。请停止测量，在“发送端 CRC”勾选启用后从工具启动测量。')
                if getattr(self._client, 'bench_copy', None) is False:
                    raise FaultError('发送已启用，但当前工作副本没有 TxBench 控制变量。请停止测量并重新连接原版 TxBench 工程。')
                raise FaultError('发送已启用，但 TxBench 数据库或发送规则与示例不匹配。请核对同目录的 testTFS.dbc 和 rules.json。')
        tx_fields = getattr(self._client, "tx_fields", None)
        if not req.dry_run and isinstance(tx_fields, set):
            ch = (req.bus or 'CAN1').strip().casefold()
            if (ch, req.message_name, req.signal_name) in tx_fields:
                raise FaultError("此字段正由发送端自动更新，不能同时手动赋值")
            if req.protection_request and any(k[:2] == (ch, req.message_name) for k in tx_fields):
                raise FaultError("本报文已启用发送端保护，不能同时使用干扰操作")
        if (not req.dry_run and req.protection_request and
                (getattr(self._client,"uses_verified_signal_override",False) is not True or
                 getattr(self._client,"supports_demo_velocity",False) is True)):
            raise FaultError("当前模拟或示例环境没有可确认的干扰执行器。请使用预演，或通过“CRC 校验”检查原始帧。")
        if (not req.dry_run and req.fault_type != FaultType.SIGNAL_OVERRIDE
                and getattr(self._client, "uses_verified_signal_override", False) is True):
            try:
                self._client.check_fi_ready()
            except CanoeError as exc:
                raise FaultError(str(exc)) from exc
        if self._is_demo_velocity(req):
            self._demo_speed(req, req.value)
        if self._is_demo_signal(req, "IgnitionStatus"):
            self._demo_ignition_value(req.value)
        if req.fault_id:
            active = self._active_signal(req)
            with self._lock:
                if req.fault_id in self._active and active is not self._active[req.fault_id]:
                    raise FaultError(f"fault_id 重复：{req.fault_id}")
        if req.fault_type == FaultType.SIGNAL_OVERRIDE and self._dbc:
            if self._dbc.get_signal(req.message_name or "", req.signal_name or "") is None:
                raise FaultError(
                    f"信号不存在：{req.message_name}.{req.signal_name}"
                )
            warning = check_signal_value(
                self._dbc,
                req.message_name or "",
                req.signal_name or "",
                req.value,
                req.value_kind,
            )
            if warning:
                self._log(warning)

    def inject(self, req: FaultRequest) -> str:
        """submit 的别名，兼容早期调用方。"""
        return self.submit(req)

    def replay(self, fault_id: str) -> str:
        """重放一条已注入（或曾经注入）的故障，返回新的 fault_id。"""
        with self._lock:
            req = self._requests.get(fault_id)
        if req is None:
            raise FaultError(f"找不到可重放的故障：{fault_id}")
        return self.submit(dataclasses.replace(req, fault_id=""))

    def batch_submit(self, reqs: list[FaultRequest]) -> list[str]:
        """批量提交故障注入，返回 fault_id 列表（失败即抛错，fail-fast）。"""
        return [self.submit(req) for req in reqs]

    @property
    def pending_work(self):
        return bool(self.plan_running or self._recover_pending or self._queue.unfinished_tasks)

    def stop(self, fault_id: str) -> bool:
        if self.plan_running and any(s.fid==fault_id for s in self._plan.steps):
            self.cancel_plan("停止选中故障")
            return True
        with self._lock:
            if self._recover_pending or fault_id in self._stopping_ids:
                return False
            self._stopping_ids.add(fault_id)
            self._log(f"停止选中请求：{fault_id}")
            self._queue.put(_Command(kind="stop", fault_id=fault_id,
                                     expected_active=self._active.get(fault_id)))
        self._emit()
        return True

    def recover_all(self, reason="全部恢复") -> bool:
        with self._lock:
            if self._recover_pending:
                return False
            if not self._running:
                raise FaultError("后台执行通道未运行，恢复未提交")
            self._recover_pending=True
            self.cancel_plan(reason)
            self._log(f"提交恢复请求：{reason}，当前活动 {len(self._active)} 项")
            self._queue.put(_Command(kind="recover_all"))
        self._emit()
        return True

    def submit_stop(self, fault_id: str) -> None:
        self.stop(fault_id)

    def submit_recover_all(self) -> None:
        self.recover_all()

    def reset(self) -> None:
        """清空活动表、请求记录与队列（测量停止后调用）。"""
        with self._lock:
            self._active.clear()
            self._deadlines.clear()
            self._requests.clear()
            self._verified_signals.clear()
            self._lab_jobs.clear()
            self._demo_velocity_fault = None
            self._demo_ignition_fault = None
            self._last_message = "活动故障表已清空"
        self._log(self._last_message)
        self._emit()

    # ------------------------------------------------------------------
    # 命令消费循环
    # ------------------------------------------------------------------
    def _run_consumer(self, context_factory) -> None:
        try:
            with context_factory():
                self._consume()
        except Exception as exc:
            with self._lock:
                self._running = False
            self._mark_all_unknown(f"后台 CANoe 通道无法运行：{exc}")
            self._emit()

    @property
    def plan_running(self):
        return self._plan is not None and not self._plan.done

    def start_plan(self, steps, *, manual=False):
        if self.plan_running:
            raise FaultError("已有用例在执行")
        if not self._running:
            raise FaultError("请先连接 CANoe")
        if self.pending_work or self._stopping_ids:
            raise FaultError("上一条命令尚未完成，请稍后开始")
        plan = ManualTimeline(steps) if manual else Timeline(steps)
        for step in plan.steps:
            try:
                self._validate(step.req)
            except (ValueError,FaultError) as exc:
                raise FaultError(f"{step.source}：{exc}") from exc
        self._log(f"[{plan.run_id}] 启动{plan.mode}，共 {len(steps)} 项")
        self._plan = plan
        self._queue.put(_Command("wake"))
        return plan

    def cancel_plan(self, reason="结束并恢复"):
        if self.plan_running:
            self._log(f"[{self._plan.run_id}] 结束请求：{reason}")
            self._plan.request_cancel(reason)
            self._queue.put(_Command("wake"))

    def _plan_groups(self, rows):
        grouped = {}
        for i,s in enumerate(rows):
            req = s.req
            k = i
            if (req.fault_type == FaultType.SIGNAL_OVERRIDE
                and getattr(self._client,"uses_verified_signal_override",False) is True
                and (getattr(self._client,"group_demo_inputs",False) is True or
                     not (self._is_demo_velocity(req) or self._is_demo_signal(req,"IgnitionStatus")))):
                if self._client.latch_for(req):
                    k = (req.bus,req.message_name)
                elif hasattr(self._client,"write_verified_group"):
                    k = ("direct",req.bus)
            grouped.setdefault(k,[]).append(s)
        return list(grouped.values())

    def _apply_steps(self, rows):
        # A scheduled occurrence takes over a still-running addition on the same target.
        plan = self._plan
        if plan and plan.appended:
            targets = {s.target for s in rows}
            for fid in list(plan.appended):
                r = self._requests[fid]
                if (r.bus.casefold(),r.message_name,r.signal_name,r.fault_type) in targets:
                    if r.fault_type != FaultType.SIGNAL_OVERRIDE:
                        self._execute_stop(fid)
                        if fid in self._active:
                            raise FaultError("追加故障尚未恢复")
                    self._log(f"[{plan.run_id}] 计划接替追加故障 {fid}")
        if len(rows)==1:
            req = rows[0].req
            previous = self._active_signal(req)
            fid = previous.fault_id if previous else uuid.uuid4().hex[:12]
            self._execute_inject(_Command("inject",req,fid))
            with self._lock:
                current = self._active.get(fid)
            if current is None or current is previous:
                raise FaultError(self._last_message or "写入未确认")
            if plan:
                plan.appended.discard(fid)
            return [fid]
        ids = [(a.fault_id if (a:=self._active_signal(s.req)) else uuid.uuid4().hex[:12]) for s in rows]
        updates=[(s.req,s.req.value,None) for s in rows]
        if self._client.latch_for(rows[0].req):
            previous=self._client.write_latched(updates)
        else:
            occupied=[original[0] for fid,(_,original) in self._verified_signals.items()
                      if fid not in ids and original[0] is not None]
            previous=self._client.write_verified_group(updates,occupied=occupied)
        for fid, s, baseline in zip(ids,rows,previous,strict=True):
            self._verified_signals.setdefault(fid,(s.req,baseline))
            self._register_active(s.req,fid,s.req.value)
        if plan:
            plan.appended.difference_update(ids)
        return ids

    def _release_steps(self, rows):
        if len(rows)==1:
            fid = rows[0].fid
            self._execute_stop(fid)
            if fid in self._active:
                raise FaultError(self._last_message or "恢复未确认")
            return
        updates=[(s.req,None,self._verified_signals[s.fid][1]) for s in rows]
        if self._client.latch_for(rows[0].req):
            self._client.write_latched(updates)
        else:
            self._client.write_verified_group(updates)
        for s in rows:
            del self._verified_signals[s.fid]
            self._remove_active(s.fid)

    def _lab_request(self, req):
        lab = getattr(self._client, 'bench_lab', None)
        if req.protection_request and isinstance(lab, BenchLab):
            return lab
        return None

    def _start_lab(self, lab, req, fid):
        job = lab.begin(req)
        self._register_active(req, fid, job.label)
        with self._lock:
            self._lab_jobs[fid] = (lab, req.message_name, job.kind, time.monotonic())
            self._active[fid].status = FaultStatus.LAB_WAIT
        self._set_message(f'TxBench {req.message_name} 已提交，等待示例发送帧 · {job.label}')

    def _poll_lab(self):
        changed = False
        for fid,(lab,name,kind,submitted) in list(self._lab_jobs.items()):
            if lab.closed:
                self._lab_jobs.pop(fid,None)
                self._remove_active(fid)
                self._set_message(f'TxBench {name} 随测量停止，已结束本次干扰')
                changed=True
                continue
            try:
                job = lab.progress(name,kind)
                if job.done:
                    self._lab_jobs.pop(fid, None)
                    self._remove_active(fid)
                    plan = self._plan if self.plan_running else None
                    if plan:
                        for target,step in list(plan.live.items()):
                            if step.fid == fid:
                                del plan.live[target]
                                getattr(plan,'timers',{}).pop(target,None)
                                step.status = "已完成"
                                step.detail = job.label
                    self._set_message(f'TxBench {name} 已处理 {job.frames} 帧，后续帧恢复正常规则。请用接收复核或 Trace 核对。')
                    changed = True
                    continue
                with self._lock:
                    row = self._active.get(fid)
                    if row is None:
                        continue
                    if job.frames and (row.status != FaultStatus.LAB_RUN or (job.frames % 5 == 0 and row.value != job.label)):
                        if row.status != FaultStatus.LAB_RUN:
                            self._set_message(f'TxBench {name} 发送端已处理首帧。异常结果以原始帧复核为准。')
                        row.status = FaultStatus.LAB_RUN
                        row.value = job.label
                        changed = True
                    elif not job.frames and time.monotonic()-submitted > 1.5:
                        raise CanoeError('尚未观察到示例发送帧，请检查测量和发送节点')
            except Exception as exc:
                with self._lock:
                    row = self._active.get(fid)
                    if row and row.status != FaultStatus.UNKNOWN:
                        row.status = FaultStatus.UNKNOWN
                        self._set_message(f'TxBench {name} 未确认，{exc}')
                        changed = True
        if changed:
            self._emit()

    def _consume(self) -> None:
        while True:
            if self._lab_jobs:
                self._poll_lab()
            if self.plan_running:
                self._plan.advance(self)
            try:
                wait = self._plan.wait() if self.plan_running else None
                if self._lab_jobs:
                    wait = min(.08,wait) if wait is not None else .08
                cmd = self._queue.get(timeout=self._recovery_wait(wait))
            except queue.Empty:
                continue
            if cmd is None:
                if self.plan_running:
                    self._plan.finish(self,cancelled=True)
                self._queue.task_done()
                break
            if cmd.kind=="wake":
                self._queue.task_done()
                if not self.plan_running:
                    self._emit()
                continue
            try:
                self._execute(cmd)
            except CanoeError as exc:
                # COM 写失败：recover_all 失败保留活动表并标 error，其余标 unknown
                if cmd.kind == "recover_all":
                    self._mark_all_error(f"recover_all 失败：{exc}")
                else:
                    with self._lock:
                        if cmd.fault_id in self._active:
                            self._active[cmd.fault_id].status = (FaultStatus.ERROR if cmd.kind=="stop" else FaultStatus.UNKNOWN)
                    self._set_message(f"指令执行失败（{cmd.kind} {cmd.fault_id}）：{exc}")
            except Exception as exc:  # noqa: BLE001 - 保证循环不中断
                self._set_message(f"执行失败：{exc}")
            finally:
                with self._lock:
                    if cmd.kind=="stop":
                        self._stopping_ids.discard(cmd.fault_id)
                    elif cmd.kind=="recover_all":
                        self._recover_pending=False
                    self._queue.task_done()
                self._emit()

    def _execute(self, cmd: _Command) -> None:
        if not self._client.is_connected():
            self._mark_all_unknown("CANoe 未连接，活动故障状态不可信")
            raise CanoeError("CANoe 未连接")

        if cmd.kind == "recover_all" and self.plan_running:
            self._plan.finish(self,cancelled=True)
        if cmd.kind == "inject":
            plan = cmd.append_to
            if plan is not None:
                if plan is not self._plan or plan.done or plan.cancel.is_set():
                    self._set_message("原计划已结束，未执行追加故障")
                    return
                r = cmd.req
                key = (r.bus.casefold(),r.message_name,r.signal_name,r.fault_type)
                if key in plan.live:
                    raise FaultError("同一目标的计划已开始，未追加")
                self._validate(r)
                current = self._active_signal(r)
                if current:
                    cmd.fault_id = current.fault_id
            self._execute_inject(cmd)
            if plan is not None and cmd.fault_id in self._active:
                plan.appended.add(cmd.fault_id)
                self._log(f"[{plan.run_id}] +{plan.elapsed()} ms 追加 {cmd.fault_id}")
        elif cmd.kind == "stop":
            if cmd.fault_id not in self._active:
                return
            if cmd.expected_active is not None:
                with self._lock:
                    if self._active.get(cmd.fault_id) is not cmd.expected_active:
                        return
            self._execute_stop(cmd.fault_id or "")
        elif cmd.kind == "recover_all":
            self._execute_recover_all()

    # ------------------------------------------------------------------
    # 注入
    # ------------------------------------------------------------------
    def _execute_inject(self, cmd: _Command) -> None:
        req = cmd.req
        assert req is not None
        fid = cmd.fault_id or ""
        active = self._active_signal(req)
        if active is not None:
            fid = active.fault_id
        dry_run = req.dry_run

        resolved_value = self._resolve_value(req)

        lab = self._lab_request(req)
        if lab:
            if dry_run:
                self._set_message(f'dry-run：TxBench {req.message_name} {req.fault_type.value} {trial(req).label}，未执行')
            else:
                self._start_lab(lab,req,fid)
            return
        if dry_run:
            command_lines = self._build_command(req, fid, resolved_value)
            self._set_message("dry-run：" + "; ".join(command_lines))
            return

        if self._is_demo_velocity(req) and getattr(self._client,"group_demo_inputs",False) is not True:
            self._apply_demo_velocity(req, fid, resolved_value)
            return
        if self._is_demo_signal(req, "IgnitionStatus") and getattr(self._client,"group_demo_inputs",False) is not True:
            value = self._demo_ignition_value(resolved_value)
            previous = self._client.set_demo_ignition(value)
            if self._demo_ignition_fault is not None:
                previous = self._demo_ignition_fault[1]
            self._demo_ignition_fault = (fid, previous)
            self._register_active(req, fid, value)
            self._set_message(f"EngineStatus.IgnitionStatus 已更新为 {value}，总线读回一致：{fid}")
            return
        if req.fault_type == FaultType.SIGNAL_OVERRIDE and getattr(self._client, "uses_verified_signal_override", False) is True:
            occupied = tuple(
                previous[0] for active_id, (_, previous) in self._verified_signals.items()
                if active_id != fid and previous[0] is not None
            )
            previous = self._client.apply_verified_signal(req, resolved_value, occupied=occupied)
            self._verified_signals.setdefault(fid, (req, previous))
            self._register_active(req, fid, resolved_value)
            self._set_message(f"{req.bus or 'CAN1'} {req.message_name}.{req.signal_name}={resolved_value}，总线读回一致：{fid}")
            return
        self._client.check_fi_ready()
        self._set_ack_sentinel(fid)
        self._client.write_sysvar("FI::FaultId", fid)
        self._client.write_sysvar("FI::FaultType", req.fault_type.value)
        self._client.write_sysvar("FI::Bus", req.bus or "CAN1")
        self._client.write_sysvar("FI::Message", req.message_name or "")
        self._client.write_sysvar("FI::Signal", req.signal_name or "")
        self._client.write_sysvar("FI::Value", resolved_value)
        self._client.write_sysvar("FI::DisturbanceMode", int(req.disturbance_mode or 0))
        self._client.write_sysvar("FI::DisturbanceCount", int(req.disturbance_count))
        self._client.write_sysvar("FI::Command", "inject")

        timeout_ms = _min_ack_timeout(req.duration_ms)
        ack = self._wait_ack(fid, timeout_ms)
        status, message = self._parse_ack(ack, fid)

        if status == FaultStatus.OK:
            self._register_active(req, fid, resolved_value)
            self._set_message(f"{req.bus} {req.message_name}.{req.signal_name or req.fault_type.value}={resolved_value} {req.receipt_label}：{fid}")
        else:
            self._set_message(message)

    def _is_demo_velocity(self, req: FaultRequest) -> bool:
        return self._is_demo_signal(req, "Velocity")

    def _is_demo_signal(self, req: FaultRequest, signal: str) -> bool:
        return (
            self._client.supports_demo_velocity
            and req.fault_type == FaultType.SIGNAL_OVERRIDE
            and (req.bus or "CAN1").casefold() == "can1"
            and req.message_name == "EngineStatus"
            and req.signal_name == signal
        )

    @staticmethod
    def _demo_ignition_value(value: Any) -> int:
        try:
            state = Decimal(str(value))
            if state.is_finite() and state in (0, 1):
                return int(state)
        except InvalidOperation:
            pass
        raise FaultError("IgnitionStatus 需要 0（关闭）或 1（开启）")

    def _restore_demo_ignition(self, fault_id: str) -> bool:
        demo = self._demo_ignition_fault
        if demo is None or demo[0] != fault_id:
            return False
        self._client.set_demo_ignition(demo[1])
        self._demo_ignition_fault = None
        self._remove_active(fault_id)
        self._set_message(f"示例点火状态已恢复为 {demo[1]}：{fault_id}")
        return True

    def _demo_speed(self, req: FaultRequest, value: Any) -> int:
        if req.value_kind != ValueKind.PHYSICAL:
            raise FaultError("示例车速只支持物理值")
        try:
            speed = Decimal(str(value))
            if not speed.is_finite() or speed != speed.to_integral_value():
                raise InvalidOperation
        except InvalidOperation:
            raise FaultError("示例车速需要有限的整数物理值") from None
        if not 0 <= speed <= 255:
            raise FaultError("该报文使用无符号 8 位车速编码，只能发送 0–255。未发送故障值。")
        if speed > 200 and not self._client.supports_demo_overrange:
            raise FaultError("当前仿真副本无法表达该超限值，请重新连接示例工程")
        return int(speed)

    def _apply_demo_velocity(self, req: FaultRequest, fid: str, value: Any) -> None:
        speed = self._demo_speed(req, value)
        previous = self._client.set_demo_velocity(int(speed))
        if self._demo_velocity_fault is not None:
            previous = self._demo_velocity_fault[1]
        self._demo_velocity_fault = (fid, previous)
        self._register_active(req, fid, int(speed))
        label = "示例超限车速" if speed > 200 else "示例车速"
        self._set_message(f"CAN1 {label}已更新为 {speed}，总线读回一致：{fid}")

    def _restore_demo_velocity(self, fid: str) -> bool:
        demo = self._demo_velocity_fault
        if demo is None or demo[0] != fid:
            return False
        self._client.set_demo_velocity(demo[1])
        self._demo_velocity_fault = None
        self._remove_active(fid)
        self._set_message(f"示例仿真车速已恢复为 {demo[1]}：{fid}")
        return True

    def _resolve_value(self, req: FaultRequest) -> Any:
        """决定传给 CAPL 的值（阶段 0 结论：方案 A，物理值直传）。

        物理值（默认）与原始值（高级设置）均原样直传给 CAPL：
        - 物理值 -> CAPL 用 ``setSignal`` 写入（factor/offset/mux/float 由
          CANoe 信号服务器统一处理，见 docs/signal_encoding_decision.md）；
        - 原始值 -> CAPL 按原始值写报文字节（方案 B 兜底，由用户在高级
          设置中自行提供原始值，Python 不做二次转换）。
        """
        if req.value is None or str(req.value) == "":
            return ""
        return req.value

    # ------------------------------------------------------------------
    # 停止 / 恢复
    # ------------------------------------------------------------------
    def _execute_stop(self, fault_id: str) -> None:
        if fault_id in self._lab_jobs:
            lab,name,kind,_ = self._lab_jobs[fault_id]
            if not lab.closed:
                lab.stop(name,kind)
            del self._lab_jobs[fault_id]
            self._remove_active(fault_id)
            self._set_message(f'TxBench {name} 已停止干扰，恢复正常规则')
            return
        if fault_id not in self._active:
            return
        if self._restore_demo_ignition(fault_id) or self._restore_demo_velocity(fault_id):
            return
        verified = self._verified_signals.get(fault_id)
        if verified is not None:
            req, original = verified
            self._client.apply_verified_signal(req, None, restore=original)
            del self._verified_signals[fault_id]
            self._remove_active(fault_id)
            if (req.message_name,req.signal_name)==("LockingState","LockState") and original[0]==("testNS","LockRq"):
                self._set_message(f"门锁输入 LockRequest 已恢复为 {original[2]}，LockState 由工程逻辑决定：{fault_id}")
            else:
                self._set_message(f"{req.message_name}.{req.signal_name} 已恢复：{fault_id}")
            return
        self._client.check_fi_ready()
        self._set_ack_sentinel(fault_id)
        self._client.write_sysvar("FI::FaultId", fault_id)
        self._client.write_sysvar("FI::Command", "stop")
        ack = self._wait_ack(fault_id, 3000)
        status, message = self._parse_ack(ack, fault_id)
        if status == FaultStatus.OK:
            self._remove_active(fault_id)
            self._set_message(f"故障已恢复：{fault_id}")
        else:
            self._set_message(message)

    def _execute_recover_all(self) -> None:
        problems=[]
        controlled=[entry[0] for entry in (self._demo_velocity_fault,self._demo_ignition_fault) if entry]
        controlled.extend(self._verified_signals)
        controlled.extend(self._lab_jobs)
        for fault_id in controlled:
            try:
                self._execute_stop(fault_id)
            except Exception as exc:
                problems.append(f"{fault_id} {exc}")
        if problems:
            raise CanoeError("以下故障恢复未确认："+"；".join(problems))
        if (getattr(self._client, "uses_verified_signal_override", False) is True or isinstance(getattr(self._client,'bench_lab',None),BenchLab)) and not self.list_active():
            self._set_message("全部故障已恢复")
            return
        self._client.check_fi_ready()
        self._set_ack_sentinel("recover_all")
        self._client.write_sysvar("FI::Command", "recover_all")
        ack = self._wait_ack("recover_all", 3000)
        status, message = self._parse_ack(ack, "recover_all")
        if status == FaultStatus.OK:
            with self._lock:
                self._active.clear()
                self._deadlines.clear()
            self._set_message("全部故障已恢复")
        else:
            self._mark_all_error(message)

    # ------------------------------------------------------------------
    # Ack 轮询（哨兵 + faultId 二次校验）
    # ------------------------------------------------------------------
    def _set_ack_sentinel(self, fault_id: str) -> None:
        """写 Command 前将 Ack 置为哨兵值，防止读到上一次残留的 ok/err。"""
        self._client.write_sysvar("FI::Ack", f"pending:{fault_id}")

    def _wait_ack(self, fault_id: str, timeout_ms: int) -> str | None:
        """轮询 FI::Ack 直到其变为非哨兵值或超时。

        调用前需先通过 _set_ack_sentinel 写入 pending:<faultId>；
        返回原始 ack 字符串；超时返回 None。
        """
        sentinel = f"pending:{fault_id}"
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            ack = self._client.read_sysvar("FI::Ack")
            if ack:
                ack = str(ack).strip()
                if ack != sentinel and (ack == f"ok:{fault_id}" or ack == f"err:{fault_id}"
                                       or ack.startswith(f"err:{fault_id}:")):
                    return ack
            time.sleep(ACK_POLL_INTERVAL_MS / 1000.0)
        return None

    @staticmethod
    def _parse_ack(ack: str | None, fault_id: str) -> tuple[FaultStatus, str]:
        if not ack:
            return (
                FaultStatus.TIMEOUT,
                f"等待 Ack 超时（fault_id={fault_id}），未收到匹配回执，状态未确认。请检查工程 FI 处理器和回执编号",
            )
        if ack == f"ok:{fault_id}":
            return FaultStatus.OK, ""
        # err:<faultId>:<code>
        parts = ack.split(":", 2)
        code = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "unknown")
        return FaultStatus.FAILED, f"CAPL 拒绝故障指令：{code}"

    # ------------------------------------------------------------------
    # 活动故障登记
    # ------------------------------------------------------------------
    def _active_signal(self, req: FaultRequest) -> ActiveFault | None:
        if req.fault_type != FaultType.SIGNAL_OVERRIDE:
            return None
        bus = (req.bus or "CAN1").strip().casefold()
        with self._lock:
            return next((
                fault for fault in self._active.values()
                if fault.fault_type == FaultType.SIGNAL_OVERRIDE
                and fault.bus.strip().casefold() == bus
                and fault.message_name == req.message_name
                and fault.signal_name == req.signal_name
            ), None)

    def _register_active(self, req: FaultRequest, fid: str, resolved_value: Any) -> None:
        with self._lock:
            self._active[fid] = ActiveFault(
                fault_id=fid,
                fault_type=req.fault_type,
                bus=req.bus or "CAN1",
                message_name=req.message_name or "",
                signal_name=req.signal_name or "",
                value=str(resolved_value),
                value_kind=req.value_kind,
                trigger_mode=req.trigger_mode,
                duration_ms=req.duration_ms,
                note=req.note,
                status=FaultStatus.ACK_ONLY if req.protection_request else FaultStatus.OK,
                started_at=datetime.now(),
            )
            self._requests[fid] = req  # 供 replay 重建请求
            if req.trigger_mode == TriggerMode.TIMED:
                self._deadlines[fid] = time.monotonic() + req.duration_ms / 1000
            else:
                self._deadlines.pop(fid, None)

    def _remove_active(self, fault_id: str) -> None:
        with self._lock:
            self._active.pop(fault_id, None)
            if self._plan is not None:
                self._plan.appended.discard(fault_id)
            self._deadlines.pop(fault_id, None)

    def _mark_all_unknown(self, message: str) -> None:
        with self._lock:
            for fault in self._active.values():
                fault.status = FaultStatus.UNKNOWN
            self._last_message = message
        self._log(message)

    def _mark_all_error(self, message: str) -> None:
        """recover_all 失败/超时：活动表保留并标记 error。"""
        with self._lock:
            for fault in self._active.values():
                fault.status = FaultStatus.ERROR
            self._last_message = message
        self._log(message)

    def _recovery_wait(self, wait):
        """Use the command worker's existing wait. A replacement invalidates queued stops."""
        with self._lock:
            if not self._deadlines or not self._running:
                return wait
            now = time.monotonic()
            for fid, deadline in list(self._deadlines.items()):
                remaining = deadline - now
                if remaining > 0:
                    wait = remaining if wait is None else min(wait, remaining)
                    continue
                del self._deadlines[fid]
                if not self._recover_pending and fid not in self._stopping_ids:
                    self._stopping_ids.add(fid)
                    self._log(f"定时时长 {self._active[fid].duration_ms} ms 已到，恢复 {fid}")
                    self._queue.put(_Command("stop", fault_id=fid, expected_active=self._active[fid]))
            return wait

    # ------------------------------------------------------------------
    # CAPL 指令文本（dry-run / 调试用）
    # ------------------------------------------------------------------
    def _build_command(
        self, req: FaultRequest, fault_id: str, resolved_value: Any
    ) -> list[str]:
        lines = [
            f'FI::Bus <- "{req.bus or "CAN1"}"',
            f'FI::FaultId <- "{fault_id}"',
            f'FI::FaultType <- "{req.fault_type.value}"',
            f'FI::Message <- "{req.message_name or ""}"',
            f'FI::Signal <- "{req.signal_name or ""}"',
            f'FI::Value <- "{resolved_value}"',
            f"FI::DisturbanceMode <- {int(req.disturbance_mode or 0)}",
            f"FI::DisturbanceCount <- {int(req.disturbance_count)}",
            'FI::Command <- "inject"',
        ]
        return lines

    def list_active(self) -> list[ActiveFault]:
        with self._lock:
            return list(self._active.values())

    def active_faults(self) -> list[ActiveFault]:
        return self.list_active()

    def list_requests(self) -> list[FaultRequest]:
        """返回本次会话中已成功注入过的全部请求，按执行顺序排列（供导出用例）。"""
        with self._lock:
            return list(self._requests.values())