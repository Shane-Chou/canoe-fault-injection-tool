"""Frame-scoped negative tests for the bundled TxBench simulator only."""
from dataclasses import dataclass
from threading import RLock
from time import monotonic

from .bench_fixture import NAMES
from .canoe_client import CanoeError, SIMULATED_BUS_MODES
from .models import FaultType, DISTURBANCE_MODES, TriggerMode


@dataclass
class Trial:
    kind: int
    mode: int
    value: int
    limit: int
    modulus: int
    frames: int = 0
    seed: int = 261
    hold: int | None = None
    ticket: int = 0

    @property
    def done(self):
        return self.limit > 0 and self.frames >= self.limit

    def sample(self, normal, previous):
        if self.mode == 0:
            return self.value
        if self.mode == 1:
            if self.hold is None:
                self.hold = normal if previous is None else previous
            return self.hold
        if self.mode == 2:
            self.seed = (self.seed * 25173 + 13849) & 65535
            return (normal + 1 + self.seed % (self.modulus-1)) % self.modulus
        return (normal + self.value) % self.modulus

    @property
    def label(self):
        v = str(self.value) if self.mode in (0, 3) else ''
        total = str(self.limit) if self.limit > 0 else '∞'
        return f'{DISTURBANCE_MODES[self.mode]}{v} · {self.frames}/{total} 帧'


def trial(req):
    if not req.protection_request or (req.bus or 'CAN1').upper() != 'CAN1' or req.message_name not in NAMES or req.signal_name:
        raise ValueError('请在 CAN1 下选择 BenchStatus 或 BenchDetail 报文行')
    slot = NAMES.index(req.message_name)
    kind = 1 if req.fault_type == FaultType.CHECKSUM_DISTURB else 2
    modulus = ((256,65536) if kind==1 else (16,15))[slot]
    mode = req.disturbance_mode
    count = req.disturbance_count
    if mode not in DISTURBANCE_MODES or not isinstance(count,int) or not (count == -1 or 1 <= count <= 1000000):
        raise ValueError('请选择干扰模式，次数选择无限或 1 至 1000000 帧')
    if req.trigger_mode == TriggerMode.TIMED and (req.duration_ms or 0) <= 0:
        raise ValueError('定时时长必须大于 0 毫秒')
    value = 0
    if mode in (0,3):
        text = str('' if req.value is None else req.value).strip()
        try:
            value = int(text,16 if text.lower().lstrip('+-').startswith('0x') else 10)
        except ValueError as exc:
            raise ValueError('固定值和偏移量请填写整数，可用 0x 前缀') from exc
        if mode == 0 and not 0 <= value < modulus:
            raise ValueError(f'固定值范围为 0 至 {modulus-1}')
        if mode == 3 and not 0 < abs(value) < modulus:
            raise ValueError(f'请输入非零偏移量，绝对值小于 {modulus}')
    return Trial(kind,mode,value,count,modulus)


class BenchLab:
    """A single writer on the service worker. The simulator owns the frame clock."""
    def __init__(self, client=None):
        self.client = client
        self.lock = RLock()
        self.jobs = {}
        self.previous = {}
        self.serial = 0
        self.closed = False

    def _ready(self):
        if self.closed:
            raise CanoeError('TxBench 测量已结束')
        if self.client is not None:
            c = self.client
            c._ensure_connected()
            app = c._thread_app()
            if not getattr(c,'bench_copy',False) or not app.Measurement.Running or int(app.Configuration.OnlineSetup.WorkingMode) not in SIMULATED_BUS_MODES:
                raise CanoeError('TxBench 仅支持正在测量的 Simulated Bus 示例副本')

    def _write(self,slot,job):
        self.serial += 1
        job.ticket = self.serial
        if self.client is None:
            return
        def put(field,value):
            self.client.write_sysvar(f'TxBenchLab::{field}{slot}',value)
        for field,value in [('Mode',job.mode),('Limit',job.limit),('Value',job.value),('Kind',job.kind)]:
            put(field,value)
        # All payload fields precede the commit. The node latches them on its timer.
        put('Ticket',job.ticket)

    def begin(self,req):
        name = req.message_name
        job = trial(req)
        with self.lock:
            self._ready()
            slot = self._slot(name,job.kind)
            if slot in self.jobs:
                raise CanoeError(f'{name} 已有同类干扰，请先停止或等待结束')
            self._write(slot,job)
            self.jobs[slot] = job
        return job

    def _slot(self,name,kind):
        i = NAMES.index(name)
        if kind is None:
            if i in self.jobs and i+len(NAMES) in self.jobs:
                raise CanoeError("请指定 CRC 或计数器干扰")
            kind = 1 if i in self.jobs else 2
        return i + (kind-1)*len(NAMES)

    def stop(self,name,kind=None):
        with self.lock:
            slot = self._slot(name,kind)
            if slot not in self.jobs:
                return
            self._ready()
            if self.client is not None:
                cancel = Trial(0,0,0,0,1)
                self._write(slot,cancel)
                from time import sleep
                until = monotonic() + 1.5
                while self.client.read_sysvar(f'TxBenchLab::Echo{slot}') != cancel.ticket:
                    if monotonic() >= until:
                        raise CanoeError('未确认 TxBench 已恢复，请检查测量或停止测量')
                    sleep(.025)
            del self.jobs[slot]

    def progress(self,name,kind=None):
        with self.lock:
            self._ready()
            slot = self._slot(name,kind)
            job = self.jobs[slot]
            if self.client is not None:
                if self.client.read_sysvar(f'TxBenchLab::Echo{slot}') == job.ticket:
                    job.frames = int(self.client.read_sysvar(f'TxBenchLab::Frames{slot}'))
            if job.done:
                del self.jobs[slot]
            return job

    def sample(self,name,kind,normal):
        # VirtualPublisher holds the lock for the whole output and ASC record.
        job = self.jobs.get(self._slot(name,kind))
        key = name,kind
        value = normal
        if job and not job.done and job.kind == kind:
            value = job.sample(normal,self.previous.get(key))
        self.previous[key] = value
        return value

    def emitted(self,name):
        for kind in (1,2):
            job = self.jobs.get(self._slot(name,kind))
            if job and not job.done:
                job.frames += 1

    def close(self):
        with self.lock:
            self.closed = True
            self.jobs.clear()
