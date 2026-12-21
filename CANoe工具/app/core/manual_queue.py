"""Manual snapshots run in the user's order, always on the existing STA worker."""
from __future__ import annotations

from collections import deque
from dataclasses import replace
import time

from .case_plan import Step
from .models import FaultType, TriggerMode
from .timeline import Timeline
from .validators import ensure_required, check_signal_value


def manual_steps(requests, dbc):
    """Compile a preview without reading or writing CANoe."""
    elapsed=0
    steps=[]
    seen=set()
    current=None
    targets=set()
    anchors={}
    scheduled=set()
    for r in requests:
        if r.start_ms is not None:
            if not 0<=r.start_ms<=2147483647:
                raise ValueError("开始时间必须为 0 至 2147483647 毫秒")
            if r.parallel_group:
                anchors[r.parallel_group]=max(anchors.get(r.parallel_group,0),r.start_ms)
    for i,original in enumerate(requests,1):
        try:
            if original.dry_run:
                raise ValueError("仅预演状态下无法加入执行队列，请取消预演或使用单条预演")
            req=replace(original, fault_id="")
            ensure_required(req)
            duration=req.duration_ms if req.trigger_mode==TriggerMode.TIMED else None
            if not dbc:
                raise ValueError("请先加载 DBC")
            if req.fault_type==FaultType.SIGNAL_OVERRIDE:
                sig=dbc.get_signal(req.message_name,req.signal_name)
                if sig is None:
                    raise ValueError(f"当前 DBC 中找不到 {req.message_name}.{req.signal_name}")
                check_signal_value(dbc,req.message_name,req.signal_name,req.value,req.value_kind)
            elif not any(m["message_name"]==req.message_name for m in dbc.build_tree()):
                raise ValueError(f"当前 DBC 中找不到报文 {req.message_name}")
            group=req.parallel_group
            if not group or group!=current:
                if group and group in seen:
                    raise ValueError("同组信号必须相邻，请整体移动")
                if group:
                    seen.add(group)
                current=group
                start=anchors.get(group,req.start_ms)
                if start is None:
                    start=elapsed
                if start>2147483647:
                    raise ValueError("累计开始时间超过 2147483647 毫秒")
                targets.clear()
            if group and req.fault_type!=FaultType.SIGNAL_OVERRIDE:
                raise ValueError("同步组只支持 CAN 信号")
            step=Step(req,start,duration,f"手动队列第 {i} 项","同步" if group else "手动")
            if step.target in targets:
                raise ValueError("同步组中同一信号只能有一个值，请使用更新选中")
            if (group in anchors or req.start_ms is not None) and (start,step.target) in scheduled:
                raise ValueError("同一时刻重复设置同一目标，请调整计划开始时间")
            if group in anchors or req.start_ms is not None:
                scheduled.add((start,step.target))
            targets.add(step.target)
            steps.append(step)
            elapsed=max(elapsed,start+(duration or 0))
        except ValueError as exc:
            raise ValueError(f"第 {i} 项：{exc}") from exc
    return steps


def queue_start(requests,index,ms,dbc):
    """An explicit start is absolute. Clearing it restores automatic order."""
    rows=list(requests)
    a,b=group_range(rows,index)
    for i in range(a,b):
        rows[i]=replace(rows[i],start_ms=ms)
    return rows


def reorder_requests(requests,old,new):
    """Move whole manual groups, leaving explicit start constraints in their time slots."""
    blocks=[]
    i=0
    while i<len(requests):
        a,b=group_range(requests,i)
        if a<=old<b:
            src,offset=len(blocks),old-a
        if a<=new<b:
            dst=len(blocks)
        blocks.append(requests[a:b])
        i=b
    if src==dst:
        return list(requests),old
    anchors=[max((r.start_ms for r in block if r.start_ms is not None),default=None) for block in blocks]
    blocks.insert(dst,blocks.pop(src))
    rows=[]
    for j,(block,anchor) in enumerate(zip(blocks,anchors)):
        if j==dst:
            focus=len(rows)+offset
        rows.extend(replace(r,start_ms=anchor) for r in block)
    return rows,focus


def group_range(rows, index):
    group=rows[index].parallel_group
    a,b=index,index+1
    if group:
        while a and rows[a-1].parallel_group==group:
            a-=1
        while b<len(rows) and rows[b].parallel_group==group:
            b+=1
    return a,b


class ManualTimeline(Timeline):
    """Explicit times share one clock. Auto rows wait for preceding timed rows."""

    def __init__(self, steps):
        super().__init__(steps)
        self.mode = "手动队列"
        self.timers = {}
        self.order = {id(s): i for i, s in enumerate(self.steps)}
        self.auto = deque()
        fixed = {}
        anchors = {s.req.parallel_group for s in steps if s.req.parallel_group and s.req.start_ms is not None}
        for s in self.steps:
            if s.req.start_ms is not None or s.req.parallel_group in anchors:
                fixed.setdefault(s.start_ms, []).append(s)
            elif self.auto and s.req.parallel_group and self.auto[-1][0].req.parallel_group == s.req.parallel_group:
                self.auto[-1].append(s)
            else:
                self.auto.append([s])
        self.fixed = deque(sorted(fixed.items()))
        self.events.clear()

    def _next(self):
        first = self.fixed[0] if self.fixed else (None, [])
        if self.auto:
            group = self.auto[0]
            limit = self.order[id(group[0])]
            if (first[0] is None or group[0].start_ms < first[0]) and not any(
                self.order[id(s)] < limit and (key in self.timers or
                    (s.detail == 'TxBench' and s.req.disturbance_count > 0))
                for key, s in self.live.items()
            ):
                return group[0].start_ms, group
        return first

    def wait(self):
        if self.cancel.is_set() or self.origin is None:
            return 0
        now = time.monotonic()
        deadline = min(self.timers.values(), default=now + .25)
        start, _ = self._next()
        if start is not None:
            deadline = min(deadline, self.origin + start/1000)
        return max(0, min(.25, deadline - now))

    def advance(self, service):
        if self.origin is None:
            self.origin = time.monotonic()
        try:
            if self.cancel.is_set():
                self.finish(service, cancelled=True)
                return
            self._check_live(service, self.wait() > .2)
            now = time.monotonic()
            due = [self.live[k] for k, end in self.timers.items() if end <= now]
            for s in due:
                del self.timers[s.target]
            at, starts = self._next()
            if at is None or now < self.origin + at/1000:
                starts = []
            elif self.auto and starts is self.auto[0]:
                self.auto.popleft()
            else:
                self.fixed.popleft()
            replacing = {s.target for s in starts if s.req.fault_type == FaultType.SIGNAL_OVERRIDE}
            releases = [s for s in due if s.target not in replacing]
            for s in starts:
                old = self.live.get(s.target)
                if old and old.target not in replacing and old not in releases:
                    releases.append(old)
            if releases:
                self.release(service, releases)
            if starts:
                for s in starts:
                    s.status = "写入中"
                service._emit()
                for group in service._plan_groups(starts):
                    if self.cancel.is_set():
                        break
                    instant = self.elapsed()
                    for s in group:
                        s.actual_ms = instant
                    ids = service._apply_steps(group)
                    confirmed = time.monotonic()
                    for s, fid in zip(group, ids, strict=True):
                        old = self.live.get(s.target)
                        if old:
                            old.status = "已完成"
                        s.fid = fid
                        if fid in service._lab_jobs:
                            s.detail = "TxBench"
                        s.confirmed_ms = round((confirmed-self.origin)*1000)
                        self.live[s.target] = s
                        self.timers.pop(s.target, None)
                        if s.duration_ms:
                            self.timers[s.target] = confirmed + s.duration_ms/1000
                        s.status = "执行中" if s.duration_ms else "保持中"
                        service._log(f"[{self.run_id}] {s.source} +{instant} ms {s.req.bus} "
                                     f"{s.req.message_name}.{s.req.signal_name or s.req.fault_type.value}={s.req.value}，"
                                     f"时长 {s.duration_ms or '保持'}，+{s.confirmed_ms} ms 已确认，ID={fid}")
                self.misses = 0
            if self.cancel.is_set() or not (self.fixed or self.auto or self.live or self.appended):
                self.finish(service, cancelled=self.cancel.is_set())
            elif starts or due:
                service._emit()
        except Exception as exc:
            self.finish(service, error=str(exc))
