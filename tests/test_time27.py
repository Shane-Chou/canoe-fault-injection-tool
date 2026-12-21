"""Independent scheduling, additions and frame-scoped faults on the virtual TxBench."""
from dataclasses import replace

import pytest

from app.core.fault_service import FaultError
from app.core.manual_queue import manual_steps, queue_start
from app.core.models import FaultRequest, TriggerMode
from tests.test_manual22 import DBC, req, fake_service, until, gui_until, add
from tests.test_tx261 import running, request, CRC, RC
from tests.test_ui21 import win, app, process


def test_out_of_order_explicit_start_and_auto():
    rows = [req(40, 750), replace(req(50, 150), start_ms=950), req(1, 90, "IgnitionStatus")]
    rows = queue_start(rows, 2, 100, DBC)
    assert [s.start_ms for s in manual_steps(rows, DBC)] == [0,950,100]
    assert manual_steps(queue_start(rows, 2, None, DBC), DBC)[2].start_ms == 1100
    service, _ = fake_service()
    try:
        run = service.start_plan(manual_steps(rows, DBC), manual=True)
        until(lambda: run.steps[2].status=="已完成")
        assert run.steps[0].status=="执行中" and run.steps[1].status=="待执行"
        until(lambda:run.done)
        assert not run.error and 95 <= run.steps[2].actual_ms < 350
        assert not service.list_active()
    finally:
        service.stop_worker()


def test_duplicate_anchor():
    row=replace(req(40,300),start_ms=100)
    with pytest.raises(ValueError,match="同一时刻"):
        manual_steps([row,row],DBC)


def test_latest_update_replaces_deadline():
    service, _=fake_service()
    try:
        rows=[replace(req(30,200),start_ms=0),replace(req(31,400),start_ms=80)]
        run=service.start_plan(manual_steps(rows,DBC),manual=True)
        until(lambda: run.elapsed()>300 if run.origin else False)
        assert run.steps[0].fid==run.steps[1].fid and len(service.list_active())==1
        until(lambda:run.done)
        assert not run.error and not service.list_active()
    finally:
        service.stop_worker()


@pytest.mark.parametrize("manual",[False,True])
def test_add_stop_and_cancel(manual):
    service,_=fake_service()
    try:
        run=service.start_plan(manual_steps([req(25)],DBC),manual=manual)
        until(lambda:bool(run.live))
        with pytest.raises(FaultError):
            service.submit(req(60),append_to=run)
        with pytest.raises(FaultError):
            service.submit(replace(req(1,sig="IgnitionStatus"),dry_run=True),append_to=run)
        fid=service.submit(req(1,sig="IgnitionStatus"),append_to=run)
        until(lambda:fid in run.appended)
        service.stop(fid)
        until(lambda:not run.appended)
        assert len(service.list_active())==1 and not run.done
        fid=service.submit(req(0,sig="IgnitionStatus"),append_to=run)
        until(lambda:fid in run.appended)
        service.cancel_plan()
        until(lambda:run.done)
        assert not service.list_active() and not run.appended
        with pytest.raises(FaultError):
            service.submit(req(20),append_to=run)
    finally:
        service.stop_worker()


def sample(ms):
    return FaultRequest(message_name="BenchStatus",signal_name="SampleValue",value="50",
                        duration_ms=ms,trigger_mode=TriggerMode.TIMED,start_ms=0)


def test_overlap_and_add_while_running(running):
    w=running
    crc=replace(request(ft=CRC,limit=-1),start_ms=120,duration_ms=880,trigger_mode=TriggerMode.TIMED)
    counter=replace(request(ft=RC,mode=1,limit=2),start_ms=1200)
    w._show_queued([sample(1800),crc,counter],0)
    w._start_plan()
    run=w._run
    gui_until(lambda:len(w._service.list_active())==2)
    assert w.fault_config.live_add and w.fault_config._add_btn.isEnabled()
    add(w, request(ft=RC,mode=1,limit=3))
    gui_until(lambda:len(w._service.list_active())==3)
    gui_until(lambda:not run.appended)
    assert run.steps[0].status==run.steps[1].status=="执行中"
    assert len(w._queued)==3
    gui_until(lambda:run.done)
    process(70)
    assert not run.error and not w._service.list_active() and not w.fault_config.live_add
    assert all(s.status=="已完成" for s in run.steps)


def test_scheduled_entry_takes_over_running_addition(running):
    w=running
    rows=[sample(1300),replace(request(ft=CRC,limit=2),start_ms=600)]
    run=w._service.start_plan(manual_steps(rows,w._dbc_model),manual=True)
    gui_until(lambda:bool(run.live))
    w._service.submit(request(ft=CRC,limit=-1),append_to=run)
    gui_until(lambda:bool(run.appended))
    gui_until(lambda:run.done)
    assert not run.error and not run.appended and not w._client.bench_lab.jobs
