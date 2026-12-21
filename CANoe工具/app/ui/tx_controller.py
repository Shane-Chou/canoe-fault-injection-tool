"""Measurement-scoped TX rules. The reader and the sender have independent lifetimes."""
from datetime import datetime
from pathlib import Path
from time import monotonic
from PyQt6.QtCore import QTimer, Qt

from app.core.canoe_client import CanoeError, RealCanoeClient, FakeCanoeClient
from app.core.tx_protection import compile_tx, save_profile, read_profile, VirtualPublisher
from app.core.tx_simulation import prepare_workspace
from app.core.bench_lab import BenchLab
from app import EXAMPLES
from app.core.bench_fixture import SAMPLE, SLOTS, matches, attach_fixture

ROOT=Path(__file__).resolve().parents[2]


class TxController:
    def __init__(self,win):
        self.win=win
        self.dialog=None
        self.model=None
        self.rules=[]
        self.armed=False
        self.workspace=None
        self.publisher=None
        self.last=None
        self.status=''
        self.timer=QTimer(win)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    @property
    def busy(self):
        return self.workspace is not None or self.publisher is not None

    def reset(self,model):
        self.model=model
        self.rules=[]
        self.armed=False
        self.last=None
        self.status='选择报文配置发送规则。未启用时保持原来的发送行为。'
        if model:
            self.path=ROOT/'configs'/'tx'/(model.digest+'.json')
            rx=ROOT/'configs'/'crc'/(model.digest+'.json')
            options=[self.path,rx,SAMPLE/'rules.json',EXAMPLES/'configs'/'crc_demo'/'rules.json']
            for path in options:
                if not path.exists():
                    continue
                try:
                    rules=read_profile(path,model)
                except Exception as exc:
                    if path in (self.path,rx):
                        self.status=f'无法加载本地规则，{exc}'
                        self.win._on_log(self.status)
                        break
                    continue
                self.rules=rules
                if rules:
                    self.status='已按 DBC 指纹匹配规则。请核对后勾选启用，启动测量时生效。'
                break
        self._notify()

    def _notify(self):
        self.win.tx_action.setText('发送端 CRC' + (' ●' if self.armed else ''))
        if self.dialog:
            self.dialog.reload()

    def save(self,rules):
        if self.busy:
            raise ValueError('请停止测量后再修改发送配置')
        save_profile(self.path,self.model,rules,replace=True)
        self.rules=list(rules)
        self.armed=False
        self.last=None
        self.status='发送规则已保存。请核对后重新勾选启用。'
        self._notify()

    def open(self):
        if self.dialog is None:
            from .dialogs.tx_dialog import TxDialog
            self.dialog=TxDialog(self)
        if not self.dialog.isVisible() and self.dialog.preview is None:
            self.dialog.reload()
        self.dialog.showNormal()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def start(self,client):
        if self.busy:
            if client.is_measurement_running():
                raise CanoeError('发送端已经运行，请勿重复启动')
            self.stop()
        if not self.armed:
            client.start_measurement()
            return
        if client.is_measurement_running():
            raise CanoeError('请先停止测量，再启动带发送规则的新测量')
        if self.win._service and (self.win._service.pending_work or self.win._service.list_active()):
            raise CanoeError('请完成当前操作并恢复活动输入后再启动发送规则')
        model=self.model
        if not model or model is not self.win._dbc_model or not self.rules:
            raise CanoeError('发送规则与当前 DBC 不匹配')
        from hashlib import sha256
        work=None
        pub=None
        lab=None
        try:
            if sha256(Path(model.path).read_bytes()).hexdigest()!=model.digest:
                raise ValueError('DBC 文件内容已变动，请重新加载并确认规则')
            streams=compile_tx(model,self.rules)
            fixture=matches(model,self.rules)
            if isinstance(client,RealCanoeClient):
                work=prepare_workspace(client,model,streams)
                if fixture and getattr(client,'bench_copy',False):
                    attach_fixture(work)
                    lab=BenchLab(client)
                work.install()
                self.workspace=work
                self.win._on_log('发送端已定位仿真副本中的发送点  '+'，'.join(work.summary))
            elif isinstance(client,FakeCanoeClient):
                path=ROOT/'logs'/'tx'/datetime.now().strftime('%Y%m%d_%H%M%S_%f_TX.asc')
                pub=VirtualPublisher(model,self.rules,path)
                save_profile(path.with_suffix('.json'),model,self.rules)
                if fixture:
                    lab=pub.lab=BenchLab()
                pub.tick(0,[])
            else:
                raise ValueError('当前客户端没有可验证的仿真发送接口')
            client.tx_fields={(f'can{t.channel}',name,s) for name,t in streams.items() for s in t.fields}
            if lab and work:
                for slot in SLOTS:
                    client.read_sysvar(f'TxBenchLab::Ticket{slot}')
                    client.read_sysvar(f'TxBenchLab::Echo{slot}')
                    client.read_sysvar(f'TxBenchLab::Frames{slot}')
            client.start_measurement()
            client.bench_lab=lab
        except Exception as exc:
            client.tx_fields=set()
            if pub:
                pub.close()
            rollback=''
            if self.workspace:
                try:
                    if client.is_measurement_running():
                        client.stop_measurement()
                    self.workspace.restore()
                    self.workspace=None
                except Exception as restore:
                    rollback=f'。副本恢复未确认，{restore}'
            self.status=f'发送端未启动，{exc}{rollback}'
            self._notify()
            raise CanoeError(self.status) from exc
        self.publisher=pub
        self.last=pub
        self.origin=monotonic()
        if pub:
            self.status=f'离线模拟发送中 · {pub.path.name} · 仅写本地 ASC'
            interval=min(t.msg.cycle_time or 100 for t in pub.messages.values())
            self.timer.start(max(1,min(20,interval//2)))
        else:
            self.status='仿真副本已编译并启动。实际帧请在 Trace 或“CRC 校验”中复核。'
            self.timer.start(800)
        if lab:
            self.win._on_log('TxBench 干扰已就绪。请选择 BenchStatus 或 BenchDetail 报文行，使用校验和干扰或计数器干扰。')
        self.win._on_log(f'发送端启用 {len(streams)} 条报文 / {len(self.rules)} 个保护块。{self.status}')
        self._notify()

    def _tick(self):
        try:
            client=self.win._client
            if not client:
                return
            if self.workspace:
                client._ensure_connected()
                if not client._thread_app().Measurement.Running:
                    self.stop()
                return
            if not client.is_measurement_running():
                self.stop()
                return
            if self.publisher:
                active=[dict(fault_type=a.fault_type.value,message=a.message_name,signal=a.signal_name,
                             bus=a.bus,value=a.value,raw=a.value_kind.value=='raw')
                        for a in self.win._service.list_active()]
                self.publisher.tick(int((monotonic()-self.origin)*1000),active)
        except Exception as exc:
            self.timer.stop()
            self.status=f'发送端状态异常，{exc}。请停止测量并检查日志。'
            self.win._on_log(self.status)
            self._notify()

    def stop(self):
        self.timer.stop()
        if self.publisher:
            self.publisher.close()
            self.status='离线记录已保存  '+str(self.publisher.path)
            self.publisher=None
            self.win._on_log(self.status)
        if self.workspace:
            try:
                self.workspace.restore()
                self.workspace=None
                self.status='测量已停止，发送节点的工作副本已还原。'
                self.win._on_log(self.status)
            except Exception as exc:
                self.status=f'工作副本恢复失败，{exc}'
                self.win._on_log(self.status)
                self._notify()
                raise CanoeError(self.status) from exc
        if self.win._client is not None:
            lab=getattr(self.win._client,'bench_lab',None)
            if lab is not None:
                lab.close()
                self.win._client.bench_lab=None
            self.win._client.tx_fields=set()
        self._notify()

    def shutdown(self):
        if self.busy:
            try:
                if self.workspace:
                    client=self.win._client
                    client._ensure_connected()
                    if client._thread_app().Measurement.Running:
                        client.stop_measurement()
                self.stop()
            except Exception as exc:
                self.win._on_log(f'关闭时无法确认发送节点副本已还原，{exc}')
        if self.dialog:
            self.dialog.hide()
