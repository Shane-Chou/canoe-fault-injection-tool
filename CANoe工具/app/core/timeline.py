"""Monotonic event schedule, advanced only by FaultService's COM worker."""
from __future__ import annotations

import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import replace
from .models import TriggerMode, FaultStatus, FaultType


class Timeline:
    def __init__(self, steps):
        if not steps:
            raise ValueError("请先导入用例")
        self.steps = [replace(s, req=replace(s.req, fault_id="", duration_ms=None, trigger_mode=TriggerMode.IMMEDIATE),
                              status="待执行", actual_ms=None, fid="", detail="", confirmed_ms=None) for s in steps]
        events = defaultdict(lambda: ([],[]))
        for s in self.steps:
            if s.req.dry_run or s.start_ms < 0 or (s.duration_ms is not None and s.duration_ms <= 0):
                raise ValueError(f"{s.source} 时间无效或标有预演")
            events[s.start_ms][0].append(s)
            if s.end_ms is not None:
                events[s.end_ms][1].append(s)
        self.events = deque(sorted(events.items()))
        self.live = {}
        self.appended = set()
        self.targets = {s.target for s in steps}
        self.cancel = threading.Event()
        self.run_id = uuid.uuid4().hex[:8]
        self.stop_reason = ""
        self.mode = "导入用例"
        self.origin = None
        self.last_poll = 0.0
        self.misses = 0
        self.done = False
        self.error = ""

    def request_cancel(self, reason):
        if not self.cancel.is_set():
            self.stop_reason = reason
            self.cancel.set()

    def wait(self):
        if self.cancel.is_set() or self.origin is None:
            return 0
        return min(0.25,max(0,self.origin+self.events[0][0]/1000-time.monotonic())) if self.events else 0.25

    def elapsed(self):
        return round((time.monotonic()-self.origin)*1000)

    def _check_live(self,service,check_values=True):
        if time.monotonic()-self.last_poll < .25:
            return
        if not service._client.is_measurement_running():
            raise RuntimeError("测量已停止或连接不可用")
        if self.live and check_values and hasattr(service._client,"verify_held"):
            reqs = [s.req for s in self.live.values() if s.req.signal_name]
            differences = service._client.verify_held(reqs) if reqs else []
            self.misses = self.misses+1 if differences else 0
            if differences:
                service._log(f"[{self.run_id}] 保持读回第 {self.misses} 次不符："+"、".join(differences))
            if self.misses>=2:
                raise RuntimeError("保持期间连续读回不符，可能被其他发送节点覆盖："+"、".join(differences))
        self.last_poll=time.monotonic()

    def advance(self, service):
        if self.origin is None:
            self.origin = time.monotonic()
        try:
            if self.cancel.is_set():
                self.finish(service, cancelled=True)
                return
            self._check_live(service,not self.events or self.events[0][0]-self.elapsed()>200)
            if not self.events and not self.live and not self.appended:
                self.finish(service)
                return
            if not self.events or time.monotonic() < self.origin + self.events[0][0]/1000:
                return
            _, (starts, ends) = self.events.popleft()
            replacing = {s.target for s in starts if s.req.fault_type == FaultType.SIGNAL_OVERRIDE}
            # An adjacent update owns the original baseline until its last segment ends.
            releases = [s for s in ends if s.target not in replacing and self.live.get(s.target) is s]
            if releases:
                self.release(service, releases)
            if starts:
                self.misses = 0
                for s in starts:
                    s.status = "写入中"
                service._emit()
                for group in service._plan_groups(starts):
                    if self.cancel.is_set():
                        break
                    instant = self.elapsed()
                    for s in group:
                        if s.end_ms is not None and instant >= s.end_ms:
                            raise RuntimeError(f"{s.source} 已错过计划结束时间，停止用例")
                        s.actual_ms = instant
                    ids = service._apply_steps(group)
                    for s, fid in zip(group,ids,strict=True):
                        old = self.live.get(s.target)
                        if old:
                            old.status = "已完成"
                        s.fid = fid
                        if fid in getattr(service,'_lab_jobs',{}):
                            s.detail = 'TxBench'
                        self.live[s.target] = s
                        s.status = "保持中" if s.end_ms is None else "执行中"
                        service._log(f"[{self.run_id}] 用例 +{instant} ms  {s.req.bus} {s.req.message_name}.{s.req.signal_name} = {s.req.value} {'TxBench 已提交' if s.detail=='TxBench' else s.req.receipt_label}")
                    if any(s.end_ms is not None and self.elapsed() > s.end_ms+20 for s in group):
                        raise RuntimeError(f"{group[0].source} 确认耗时超过本段计划，请检查报文周期或延长时长")
            if self.cancel.is_set() or (not self.events and not self.live and not self.appended):
                self.finish(service,cancelled=self.cancel.is_set())
            else:
                service._emit()
        except Exception as exc:
            self.finish(service,error=str(exc))

    def release(self, service, rows):
        problems = []
        try:
            groups=service._plan_groups(rows)
        except Exception:
            groups=[[s] for s in rows]
        for group in groups:
            try:
                service._release_steps(group)
            except Exception as exc:
                problems.append(str(exc))
                for s in group:
                    s.status, s.detail = "恢复失败", str(exc)
                    with service._lock:
                        if s.fid in service._active:
                            service._active[s.fid].status = FaultStatus.ERROR
            else:
                for s in group:
                    self.live.pop(s.target,None)
                    s.status = "已完成"
        if problems:
            raise RuntimeError(" / ".join(problems))

    def finish(self, service, cancelled=False, error=""):
        if self.done:
            return
        running = list(self.live.values())
        try:
            self.release(service,[s for s in running if s.status != "恢复失败"])
        except Exception as exc:
            error = (error + "；" if error else "") + "恢复未确认：" + str(exc)
        for fid in list(self.appended):
            try:
                service._execute_stop(fid)
                if fid in service._active:
                    raise RuntimeError("未确认停止")
            except Exception as exc:
                error += f" 追加故障 {fid} 恢复失败：{exc}"
        for s in running:
            if s.status == "已完成" and (cancelled or error):
                s.status = "已中止" if error else "已结束"
                s.detail = error
        for s in self.steps:
            if s.status in ("待执行","写入中"):
                s.status = "失败" if error and s.status=="写入中" else "已取消"
                s.detail = error
        self.error = error
        self.done = True
        reason=self.stop_reason if cancelled else "计划执行完毕"
        confirmed=sum(1 for row in self.steps if row.fid)
        elapsed=self.elapsed() if self.origin is not None else 0
        detail=f"[{self.run_id}] {self.mode} 已下发 {confirmed}/{len(self.steps)}，耗时 {elapsed} ms"
        if error:
            self.stop_reason=(self.stop_reason+"，" if self.stop_reason else "")+error
            service._set_message(f"{detail}，用例中止：{self.stop_reason}")
        else:
            self.stop_reason=reason or "取消请求"
            service._set_message(f"{detail}，用例已结束，原因：{self.stop_reason}。本次输入已恢复")
        service._emit()
