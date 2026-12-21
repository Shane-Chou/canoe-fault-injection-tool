"""Local tests use a virtual clock or a private fixture. No live CANoe calls."""
from pathlib import Path
from types import SimpleNamespace as Obj
from dataclasses import replace
from xml.etree import ElementTree
import shutil
import pytest
from app.core.bench_lab import BenchLab, trial
from app.core.bench_fixture import (SAMPLE, NAMES, matches, stage_fixture, attach_fixture,
                                    ENGINE, digest, CFG)
from app.core.dbc_model import DbcModel
from app.core.canoe_client import CanoeError
from app.core.models import FaultRequest, FaultType, TriggerMode
from app.core.tx_protection import VirtualPublisher, read_profile, compile_tx
from app.core.tx_simulation import WorkspaceTx
from app.core.crc_trace import Scan
from app.core.project_workspace import stage_project
from app.core.manual_queue import manual_steps
from tests.test_ui21 import app, win, process

CRC = FaultType.CHECKSUM_DISTURB
RC = FaultType.COUNTER_DISTURB


def request(name=NAMES[0],ft=CRC,mode=3,value='1',limit=1):
    return FaultRequest(message_name=name,fault_type=ft,disturbance_mode=mode,
                        value=value,disturbance_count=limit)


@pytest.fixture
def fixture():
    m=DbcModel(str(SAMPLE/'testTFS.dbc'))
    return m,read_profile(SAMPLE/'rules.json',m)


@pytest.mark.parametrize('name',NAMES)
@pytest.mark.parametrize('ft',[CRC,RC])
@pytest.mark.parametrize('mode',[0,1,2,3])
def test_counted_trial_and_recovery(tmp_path,fixture,name,ft,mode):
    m,rules=fixture
    v=VirtualPublisher(m,rules,tmp_path/'sample.asc')
    lab=v.lab=BenchLab()
    v.tick(0,[])
    v.tick(100,[])
    job=lab.begin(request(name,ft,mode,'0x07',3))
    with pytest.raises(CanoeError):
        lab.begin(request(name,ft))
    for i in range(2,5):
        v.tick(i*100,[])
        result=v.messages[name].last_checks[0]
        other=v.messages[NAMES[1-NAMES.index(name)]]
        assert other.failed==0
        if ft==RC:
            assert result.crc_state=='通过'
            if mode==1:
                assert result.rc_state=='重复'
            if mode==0:
                assert int(result.actual_rc)==7
        else:
            assert result.rc_state=='通过'
            if mode in (2,3):
                assert result.crc_state=='不匹配'
            if mode==0:
                assert int(result.actual_crc,16)==7
    assert job.done and job.frames==3
    for i in (5,6):
        v.tick(i*100,[])
        assert v.messages[name].last_checks[0].status=='通过'
    assert lab.progress(name).done and not lab.jobs
    v.close()


@pytest.mark.parametrize('req',[request(value=''),request(value='0'),request(limit=0),
    request('BenchDetail',RC,0,'15'),request('BenchStatus',RC,0,'16'),request(mode=0,value='256'),
    request(mode=4),request('EngineStatus'),replace(request(),bus='CAN2'),replace(request(),signal_name='x')])
def test_invalid(req):
    with pytest.raises(ValueError):
        trial(req)


def test_only_fixture_and_disposable_copy(tmp_path,fixture):
    m,rules=fixture
    assert matches(m,rules) and not matches(m,rules[:1])
    other=tmp_path/'same.dbc'
    shutil.copyfile(m.path,other)
    assert not matches(DbcModel(str(other)),rules)
    src=SAMPLE/'Configuration2.cfg'
    cfg=stage_project(src,runtime_root=tmp_path)
    before=cfg.read_bytes()
    assert not stage_fixture(cfg,cfg) and cfg.read_bytes()==before
    assert stage_fixture(src,cfg)
    raw=cfg.read_bytes()
    i=raw.index(b'\xef\xbb\xbf<?xml',4000)
    xml=raw[i:raw.index(b'</systemvariables>',i)+18]
    assert len(xml.replace(b'\r\n',b'\n'))==int(raw[:i].splitlines()[-1])
    assert len(ElementTree.fromstring(xml).findall('./namespace/namespace[@name="TxBenchLab"]/variable'))==28
    assert digest(src)==CFG
    w=WorkspaceTx(cfg,tmp_path)
    p=cfg.parent/'engine.can'
    w.prepare(compile_tx(m,rules),{1:[p]})
    attach_fixture(w)
    w.install()
    data=p.read_text('latin1')
    assert data.count('output(')==3
    for slot in (0,1):
        a=data.index(f'labBegin({slot});')
        b=data.index(f'labSample({slot+2}, 2,')
        c=data.index(f'labSample({slot}, 1,')
        d=data.index(f'labEmitted({slot});')
        assert a<b<c<d and 'output(' in data[c:d]
        assert f'labEmitted({slot+2});' in data[d:]
    w.restore()
    assert digest(p)==ENGINE and digest(SAMPLE/'engine.can')==ENGINE
    assert (cfg.parent/'testPanel.xvp').read_bytes()==(SAMPLE/'testPanel.xvp').read_bytes()


def test_commit_and_matching_echo():
    values={}
    app=Obj(Measurement=Obj(Running=True),Configuration=Obj(OnlineSetup=Obj(WorkingMode=1)))
    def write(key,value):
        values[key]=value
        if key.endswith('Ticket0') and values['TxBenchLab::Kind0']==0:
            values['TxBenchLab::Echo0']=value
    client=Obj(bench_copy=True,_thread_app=lambda:app,_ensure_connected=lambda:None,
               read_sysvar=lambda k:values.get(k,0),write_sysvar=write)
    lab=BenchLab(client)
    j=lab.begin(request())
    assert list(values)[-1]=='TxBenchLab::Ticket0'
    values['TxBenchLab::Frames0']=11
    assert lab.progress(NAMES[0]).frames==0
    values.update({'TxBenchLab::Echo0':j.ticket,'TxBenchLab::Frames0':1})
    assert lab.progress(NAMES[0]).done
    lab.begin(request(limit=-1))
    lab.stop(NAMES[0])
    assert not lab.jobs
    app.Configuration.OnlineSetup.WorkingMode=9
    with pytest.raises(CanoeError):
        lab.begin(request())


@pytest.fixture
def running(win,tmp_path,monkeypatch):
    from app.ui import tx_controller as tc
    from app.ui.dialogs import tx_dialog as td
    from PyQt6.QtCore import Qt
    monkeypatch.setattr(tc,'ROOT',tmp_path)
    d=win.tx.dialog=td.TxDialog(win.tx)
    d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.tx_action.trigger()
    d.lab.click()
    assert win.tx.armed and win._client is None and not win.active_table.steps
    win.fault_config._confirm_check.setChecked(False)
    win.connection_panel._connect_btn.click()
    win.connection_panel._start_btn.click()
    assert win._client.bench_lab
    yield win
    if win.tx.busy:
        win.connection_panel._stop_btn.click()
        process(250)


def test_form_to_asc_and_replay(running,tmp_path):
    w=running
    f=w.fault_config
    f._dry_run_check.setChecked(True)
    f._inject_btn.click()
    process(200)
    assert not w._client.bench_lab.jobs and 'dry-run' in w.log_view.toPlainText()
    f._dry_run_check.setChecked(False)
    f._inject_btn.click()
    process(440)
    assert not w._service.list_active()
    f._type_combo.setCurrentIndex(f._type_combo.findData(RC))
    f._mode_combo.setCurrentIndex(1)
    f._count_spin.setValue(3)
    f._inject_btn.click()
    process(710)
    assert not w._service.list_active()
    w.connection_panel._stop_btn.click()
    process(120)
    scan=Scan(w.tx.model,w.tx.rules,w.tx.last.path,tmp_path/'review')
    scan.run()
    assert scan.counts['异常']==4 and scan.counts['CRC 错']==1 and scan.counts['计数错']==3


def test_manual_and_timed_stop(running):
    s=running._service
    fid=s.submit(request(limit=-1))
    s.submit(replace(request(NAMES[1],RC,1,None,-1),trigger_mode=TriggerMode.TIMED,duration_ms=460))
    process(245)
    assert len(s.list_active())==2
    s.stop(fid)
    process(110)
    assert len(s.list_active())==1
    process(420)
    assert not s.list_active() and not running._client.bench_lab.jobs
    s.submit(request(limit=-1))
    process(180)
    s.recover_all()
    process(250)
    assert not s.list_active() and not running._client.bench_lab.jobs


def test_queue_counts(running):
    s=running._service
    rows=manual_steps([request(limit=2),request(ft=RC,mode=1,limit=2)],running.tx.model)
    plan=s.start_plan(rows,manual=True)
    process(1120)
    assert plan.done and not plan.error and not s.list_active()
    assert running.tx.publisher.messages['BenchStatus'].failed==4


def test_mediated_simulated_bus_fixture(tmp_path,monkeypatch,fixture,win):
    from tests.test_tx26 import Collection
    from app.core.canoe_client import RealCanoeClient
    from app.core import project_workspace
    monkeypatch.setattr(project_workspace,'project_runtime_root',lambda:tmp_path)
    m,rules=fixture
    t=win.tx
    client=RealCanoeClient()
    original=SAMPLE/'Configuration2.cfg'
    cfg=stage_project(original,runtime_root=tmp_path)
    client.bench_copy=stage_fixture(original,cfg)
    source=cfg.parent/'engine.can'
    database=Obj(FullName=str(cfg.parent/'testTFS.dbc'),Channel=1)
    node=Obj(FullName=str(source),Active=True)
    bus=Obj(Nodes=Collection([node]),Databases=Collection([database]))
    setup=Obj(Buses=Collection([bus]))
    config=Obj(SimulationSetup=setup,OnlineSetup=Obj(WorkingMode=1),FullName=str(cfg))
    measurement=Obj(Running=False)
    measurement.Start=lambda:setattr(measurement,'Running',True)
    measurement.Stop=lambda:setattr(measurement,'Running',False)
    result=Obj(Result=0)
    def compiled():
        assert b'labEmitted(0);' in source.read_bytes()
    vs={}
    def ns(name):
        assert name=='TxBenchLab'
        return Obj(Variables=lambda field:vs.setdefault(field,Obj(Value=0)))
    client._app=Obj(Configuration=config,Measurement=measurement,System=Obj(Namespaces=ns),
                    CAPL=Obj(Compile=compiled,CompileResult=result))
    client._cfg_path=str(cfg)
    client._connected=True
    win._dbc_model=t.model=m
    win._client=client
    t.rules=rules
    t.armed=True
    t.start(client)
    assert t.busy and measurement.Running
    j=client.bench_lab.begin(request())
    assert vs['Ticket0'].Value==j.ticket and vs['Kind0'].Value==1
    assert vs['Mode0'].Value==3 and vs['Limit0'].Value==1
    vs['Frames0'].Value=1
    vs['Echo0'].Value=j.ticket
    assert client.bench_lab.progress('BenchStatus').done
    client.stop_measurement()
    t.stop()
    assert digest(source)==ENGINE and not t.busy and client.bench_lab is None
    win._client=None
