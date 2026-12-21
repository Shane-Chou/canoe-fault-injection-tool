"""主窗口：组装各面板并编排交互。"""
from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from datetime import datetime

from PyQt6.QtCore import QObject, Qt, pyqtSignal, QSettings, QTimer
from PyQt6.QtGui import QIcon
from app.ui.layout import PaneSplitter, THEME, ICON, H, V
from PyQt6.QtWidgets import (
    QInputDialog,
    QPlainTextEdit,
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QTabWidget,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.core.canoe_client import CanoeError, create_client
from app.core.case_manager import CaseManager
from app.core.manual_queue import manual_steps
from app.ui.case_editor import CaseEditor
from app.ui.number_input import ask_duration
from app.core.case_library import CaseLibrary
from app.core.write_log import WriteReader,load_log_tail
from app.ui.dialogs.case_library import LibraryDialog
from app.core.dbc_model import DbcModel
from app.core.fault_service import FaultError, FaultService
from app.core.models import FAULT_TYPE_LABELS, FaultRequest, FaultType
from app.core.case_plan import make_plan
from app.core.models import TriggerMode, DISTURBANCE_MODES
from app.core.canoe_client import DEMO_CFG
from app.ui.panels.active_fault_table import ActiveFaultTable
from app.ui.panels.connection_panel import ConnectionPanel
from app.ui.panels.fault_config_panel import FaultConfigPanel
from app.ui.panels.injection_tree import InjectionTree
from app.utils.logger import QtLogBridge


class StateBridge(QObject):
    """线程安全的状态桥：FaultService 后台线程 emit 后投递到 UI 线程。"""

    state_changed = pyqtSignal(object)  # ServiceState


class MainWindow(QMainWindow,CaseEditor):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"CANoe 故障注入工具 v{__version__}")
        self.setWindowIcon(QIcon(ICON))
        self.setStyleSheet(THEME)
        self._layout_settings=QSettings("FaultBench","Layout270")
        self.setMinimumSize(580,400)
        screen=self.screen().availableGeometry()
        self.resize(min(1220,screen.width()-40),min(800,screen.height()-66))

        self._client = None
        self._service: FaultService | None = None
        self._dbc_model: DbcModel | None = None
        self._case_manager = CaseManager()
        self._last_logged_msg: str | None = None

        self._reader=None
        self._library=CaseLibrary()
        self._batch=[]
        self._batch_pos=0
        self._batch_advancing=False
        self._batch_cancelled=False
        self._log_bridge = QtLogBridge()
        self._log_bridge.canoe.connect(self._on_write_message)
        self._log_bridge.message.connect(self._on_log)
        self._log_bridge.technical.connect(self._on_technical_log)

        self._state_bridge = StateBridge()
        self._state_bridge.state_changed.connect(self._on_service_state)

        self._run = None
        self._queued = []
        self._parked = []
        self._stop_after = False
        self._close_after = False
        self._close_recovery_failed = False
        self._connected_cfg = None
        self._crc = None
        self._build_ui()
        self._connect_signals()
        self._setup_editor()
        from .tx_controller import TxController
        self.tx = TxController(self)
        self._project_dbc(str(DEMO_CFG))
        self._on_log("默认使用真实 CANoe。可先导入用例核对信号，连接并启动测量后点击“开始用例”。")

    # ---- UI 构建 ----
    def _build_ui(self) -> None:
        central=QWidget()
        central.setObjectName("workspace")
        self.setCentralWidget(central)
        layout=QVBoxLayout(central)
        layout.setContentsMargins(8,7,8,7)
        layout.setSpacing(7)
        self.connection_panel=ConnectionPanel()
        layout.addWidget(self.connection_panel)
        self.body_splitter=PaneSplitter(V,"bodySplitter",[427,390,183])
        self.top_splitter=PaneSplitter(H,"topSplitter",[350,650])
        self.injection_tree=InjectionTree()
        self.fault_config=FaultConfigPanel()
        self.top_splitter.addWidget(self.injection_tree)
        self.top_splitter.addWidget(self.fault_config)
        self.body_splitter.addWidget(self.top_splitter)
        self.active_table=ActiveFaultTable()
        self.body_splitter.addWidget(self.active_table)
        self.log_tabs=QTabWidget()
        self.log_tabs.setMinimumHeight(32)
        self._log_size=QPushButton("展开日志")
        self._log_size.setProperty("plain",True)
        self._log_size.setToolTip("展开或收起日志，也可拖动上方分隔条")
        self._log_size.clicked.connect(self._toggle_log)
        self.log_tabs.tabBarClicked.connect(self._expand_log_tab)
        self.log_tabs.setCornerWidget(self._log_size)
        self.log_tabs.installEventFilter(self)
        self.log_tabs.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Ignored)
        self.log_view=QTextEdit()
        self.tech_log_view=QTextEdit()
        for view,title in ((self.log_view,"操作日志"),(self.tech_log_view,"技术日志")):
            view.setReadOnly(True)
            view.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
            self.log_tabs.addTab(view,title)
        self.canoe_log_view=QPlainTextEdit()
        self.canoe_log_view.setReadOnly(True)
        self.canoe_log_view.setMaximumBlockCount(5000)
        self.canoe_log_view.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
        self.canoe_log_view.setPlaceholderText("连接真实 CANoe 后显示 Write 窗口内容。也可从“日志”菜单读取日志文件。")
        self.log_tabs.addTab(self.canoe_log_view,"CANoe 日志")
        self.body_splitter.addWidget(self.log_tabs)
        layout.addWidget(self.body_splitter,1)
        for pane in (self.connection_panel,self.injection_tree,self.fault_config,self.active_table):
            pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
        self._build_menu()
        self._arranged=False
        self._compact=False

    def _expand_log_tab(self,index):
        if self.log_tabs.height()<47:
            self._toggle_log()

    def _toggle_log(self):
        if self.log_tabs.height()<47:
            self.active_table.fit_log(self.height()<500)
            available=self.body_splitter.height()-2*self.body_splitter.handleWidth()
            height=max(74,round(available*.23))
            upper=round((available-height)*.55)
            self.body_splitter.setSizes([upper,available-height-upper,height])
        else:
            self._fold_log()

    def _fold_log(self):
        self.active_table.fit_log(False)
        space=self.body_splitter.height()-2*self.body_splitter.handleWidth()-32
        self.body_splitter.setSizes([round(space*.58),round(space*.42),32])

    def eventFilter(self,obj,event):
        if obj is getattr(self,"log_tabs",None) and event.type()==event.Type.Resize:
            self._log_size.setText("展开日志" if obj.height()<47 else "收起日志")
            self._log_size.setToolTip(obj.tabToolTip(0) if obj.height()<47 else "收起日志，也可拖动上方分隔条")
        return super().eventFilter(obj,event)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,"_arranged",False):
            small=self.height()<500
            if small!=self._compact:
                self._compact=small
                self.active_table.fit_log(False)
                if small:
                    self._normal_sizes=self.body_splitter.sizes()
                    self._fold_log()
                elif getattr(self,"_normal_sizes",None):
                    self.body_splitter.setSizes(self._normal_sizes)
                else:
                    self.body_splitter.reset_ratio()

    def showEvent(self,event):
        super().showEvent(event)
        if not self._arranged:
            self._arranged=True
            self._restore_layout()
            if self.height()<500:
                self._compact=True
                self._fold_log()

    def _restore_layout(self):
        for split in (self.top_splitter,self.body_splitter):
            state=self._layout_settings.value(split.objectName())
            if not state or not split.restoreState(state):
                split.reset_ratio()
            split.setChildrenCollapsible(False)
            split.setHandleWidth(12)

    def _reset_layout(self):
        self._show_log.setChecked(True)
        self._all_columns.setChecked(False)
        self.top_splitter.reset_ratio()
        self.body_splitter.reset_ratio()
        if self.height()<500:
            self._normal_sizes=self.body_splitter.ratio
            self._fold_log()
        self.active_table.reset_columns()
        self.fault_config.scroll.verticalScrollBar().setValue(0)

    def _save_layout(self):
        for split in (self.top_splitter,self.body_splitter):
            if split is self.body_splitter and (self.log_tabs.isHidden() or self._compact):
                continue
            self._layout_settings.setValue(split.objectName(),split.saveState())
        self._layout_settings.sync()

    def _connect_signals(self) -> None:
        self.connection_panel.connect_clicked.connect(self._on_connect)
        self.connection_panel.project_selected.connect(self._project_dbc)
        self.connection_panel.start_clicked.connect(self._on_start)
        self.connection_panel.stop_clicked.connect(self._on_stop)

        self.injection_tree.dbc_loaded.connect(self._on_load_dbc)
        self.injection_tree.item_selected.connect(self._on_item_selected)

        self.fault_config.inject_requested.connect(self._on_inject)
        self.fault_config.enqueue_requested.connect(self._add_request)
        self.active_table.update_btn.clicked.connect(self._update_queued)
        self.active_table.remove_btn.clicked.connect(self._remove_queued)
        self.active_table._table.move_requested.connect(self._move_queued)
        self.active_table._table.delete_requested.connect(lambda:self._remove_queued() if self._queued else self._edit_plan("remove"))
        self.fault_config.stop_requested.connect(self._on_stop_selected)
        self.fault_config.recover_all_requested.connect(self._on_recover_all)
        self.fault_config.save_case_requested.connect(self._on_save_case)
        self.fault_config.load_case_requested.connect(self._on_load_case)

        self.active_table.import_btn.clicked.connect(self._on_import_cases)
        self.active_table.paste_btn.clicked.connect(self._paste)
        self.active_table.run_btn.clicked.connect(lambda:self._start_plan())
        self.active_table.next_btn.clicked.connect(self._next_case)
        self.active_table.end_btn.clicked.connect(self._end_plan)
        self.active_table.clear_btn.clicked.connect(self._clear_plan)
        self.active_table.inspect_requested.connect(self._inspect_step)
        self.active_table.stop_requested.connect(self._on_stop_fault)
        self.active_table.replay_requested.connect(self._on_replay_fault)

    def _build_menu(self) -> None:
        case_menu = self.menuBar().addMenu("用例")
        case_menu.addAction("按时长重算全部开始时间",self._calculate_starts)
        case_menu.addAction("撤销上次表格编辑",self._undo_table).setShortcut("Ctrl+Z")
        case_menu.addAction("批量导出到新表…",self._batch_export).setShortcut("Ctrl+Shift+E")
        case_menu.addAction("另建手动队列",lambda:self._enqueue(self.fault_config.build_request()))
        case_menu.addAction("导出 CSV…", lambda: self._export_cases("CSV", "csv"))
        case_menu.addAction("导出 Excel…", lambda: self._export_cases("Excel", "xlsx"))
        case_menu.addAction("批量导入用例…", self._on_import_cases)
        self._library_action=self.menuBar().addAction("用例库 (0)")
        self._library_action.triggered.connect(lambda:self._open_library())
        self._library_action.setShortcut("Ctrl+L")
        case_menu.addAction("从用例库选择…",lambda:self._open_library())
        case_menu.addAction("粘贴用例步骤…", self._paste)

        self.crc_action = self.menuBar().addAction("CRC 校验")
        self.crc_action.setShortcut("Ctrl+Shift+C")
        self.crc_action.triggered.connect(self._open_crc)
        self.tx_action=self.menuBar().addAction("发送端 CRC")
        self.tx_action.setShortcut("Ctrl+Shift+T")
        self.tx_action.triggered.connect(lambda:self.tx.open())
        view_menu=self.menuBar().addMenu("视图")
        self._show_log=view_menu.addAction("显示日志")
        self._show_log.setCheckable(True)
        self._show_log.setChecked(True)
        self._show_log.setShortcut("F6")
        self._show_log.toggled.connect(self.log_tabs.setVisible)
        self._show_log.toggled.connect(lambda visible:self.active_table.fit_log(visible and self.height()<500 and self.log_tabs.height()>=47))
        self._all_columns=view_menu.addAction("显示活动故障全部列")
        self._all_columns.setCheckable(True)
        self._all_columns.toggled.connect(self.active_table.show_all_columns)
        reset=view_menu.addAction("恢复默认布局")
        reset.setShortcut("Ctrl+Shift+R")
        reset.triggered.connect(self._reset_layout)
        log_menu = self.menuBar().addMenu("日志")
        log_menu.addAction("导出日志…", self._on_export_log)
        log_menu.addAction("查看 CANoe 日志文件…",self._open_log_file)

    def _open_crc(self):
        if self._crc is None:
            from .dialogs.crc_monitor import Monitor
            self._crc = Monitor(self)
        self._crc.showNormal()
        self._crc.raise_()
        self._crc.activateWindow()

    def _reset_crc(self):
        self.tx.reset(self._dbc_model)
        if self._crc is not None:
            if self._crc.timer.isActive():
                self._on_log("DBC 已切换，停止原日志的 CRC 检查")
            self._crc.restore()
        if self._dbc_model:
            from ..core.protection import candidates
            count = sum(any(candidates(m)) for m in self._dbc_model.messages)
            if count:
                self._on_log(f"识别到 {count} 条候选报文，请在“CRC 校验”中核对项目规则")
            else:
                self._on_log("当前 DBC 未识别到 CRC 或计数器字段，可在“CRC 校验”中手动指定")

    def _shutdown_crc(self):
        self.tx.shutdown()
        if self._crc is not None:
            self._crc.shutdown()
            self._crc.hide()

    # ---- 连接 / 测量 ----
    def _on_connect(self, cfg_path: str, mode: str) -> None:
        if self.tx.busy:
            self._on_log("请停止当前发送端测量后再切换工程")
            return
        if self._connected_cfg and self._connected_cfg != (cfg_path,mode) and self.tx.armed:
            self.tx.armed=False
            self.tx._notify()
            self._on_log("连接目标已改变，请重新核对发送端规则")
        if self._service and (self._service.pending_work or self._service.list_active()):
            self._on_log("请先结束用例并恢复活动故障，再切换工程")
            return
        try:
            client = create_client(mode)
            client.connect(cfg_path)
            service = FaultService(client, self._dbc_model, self._log_technical_threadsafe)
            service.set_state_callback(lambda state: self._state_bridge.state_changed.emit((service,state)))
            service.start_worker()
        except CanoeError as exc:
            self._connected_cfg=None
            self._on_log(f"连接失败：{exc}")
            self.connection_panel.set_status("● 连接失败", "red")
            QMessageBox.warning(self, "连接失败", str(exc))
            return

        if self._service:
            self._service.stop_worker()
        self._client = client
        self._service = service
        self._connected_cfg = (cfg_path,mode)
        if mode=="real":
            self._project_dbc(cfg_path)
        self._start_write_reader(client,mode)
        version = self._client.get_canoe_version()
        self.connection_panel.set_status("● 已连接", "green")
        self._on_log(f"连接成功（{version}），工程：{cfg_path or '(模拟)'}")
        self._log_technical_threadsafe(f"连接模式 {mode}，版本 {version}，工程 {cfg_path}")
        working_cfg = getattr(client, "working_cfg_path", "")
        if working_cfg:
            self._on_log(f"CANoe 已打开工作副本：{working_cfg}")

    def _project_dbc(self, cfg_path):
        if self.tx.busy:
            return
        if self._service and self._service.plan_running:
            return
        cfg=Path(cfg_path)
        if not cfg.is_file():
            return
        choices=list(cfg.parent.glob("*.dbc"))
        if len(choices)>1:
            data=cfg.read_bytes().lower()
            choices=[p for p in choices if p.name.lower().encode("utf-8") in data or
                     p.name.lower().encode("gb18030") in data]
        if len(choices)==1:
            if not self._dbc_model or Path(self._dbc_model.path).resolve()!=choices[0].resolve():
                self._on_load_dbc(str(choices[0]))
        elif not self._dbc_model or Path(self._dbc_model.path).parent.resolve()!=cfg.parent.resolve():
            self._parked=[]
            self._clear_plan()
            self._dbc_model=None
            self._reset_crc()
            self.injection_tree.load_model(None)
            if self._service:
                self._service.set_dbc_model(None)
            self._on_log("未找到唯一 DBC，请在左侧加载对应的 DBC 文件")

    def _on_start(self) -> None:
        if not self._client:
            self._on_log("请先连接 CANoe")
            return
        if not self._matches_connection():
            return
        try:
            self.tx.start(self._client)
            self.connection_panel.set_status("● 测量中","green")
            self._on_log("测量已启动")
            self._log_technical_threadsafe("测量已启动")
        except CanoeError as exc:
            self._on_log(f"启动测量失败：{exc}")

    def _on_stop(self) -> None:
        self._batch_cancelled=True
        if not self._client:
            return
        if self._stop_after:
            return
        if self._service and (self._service.pending_work or self._service.list_active()):
            self._log_technical_threadsafe("用户请求停止测量，等待恢复完成")
            self._stop_after=True
            self._on_log("停止测量请求已收到，先等待注入和恢复操作完成")
            try:
                self._service.recover_all("停止测量")
            except FaultError as exc:
                self._stop_after=False
                self._on_log(f"停止测量失败：{exc}")
            return
        try:
            self._client.stop_measurement()
            if self.tx.busy:
                self.tx.stop()
        except CanoeError as exc:
            self._on_log(f"停止测量失败：{exc}")
            return
        if self._service:
            self._service.reset()
        self.active_table.refresh([])
        self.connection_panel.set_status("● 已连接","green")
        self._on_log("测量已停止，活动故障表已清空")
        self._log_technical_threadsafe("停止测量请求已完成")

    # ---- DBC / 注入点 ----
    def _on_load_dbc(self, path: str) -> None:
        if self.tx.busy:
            self._on_log("请先停止发送端测量，再切换 DBC")
            return
        if self._service and self._service.plan_running:
            self._on_log("请先结束用例，再切换 DBC")
            return
        try:
            self._dbc_model = DbcModel(path)
        except Exception as exc:
            self._on_log(f"DBC 加载失败：{exc}")
            QMessageBox.warning(self, "DBC 加载失败", str(exc))
            return
        if self.active_table.steps:
            self._parked=[]
            self._clear_plan()
            self._on_log("DBC 已切换，请重新选择队列信号或导入用例")
        self.injection_tree.load_model(self._dbc_model)
        self._reset_crc()
        self.fault_config.set_target("","")
        self._show_encoding_hint("","")
        if self._service:
            self._service.set_dbc_model(self._dbc_model)
        buses = [g["bus"] for g in self._dbc_model.build_bus_tree()]
        self.fault_config.set_available_buses(buses)
        self._on_log(f"DBC 加载成功：{path}，报文数 {self._dbc_model.message_count}")

    def _on_item_selected(self, message_name: str, signal_name: str, bus: str) -> None:
        self.fault_config.set_target(message_name, signal_name, bus)
        self._show_encoding_hint(message_name,signal_name)

    def _show_encoding_hint(self,message,signal_name):
        signal=self._dbc_model.get_signal(message,signal_name) if self._dbc_model and signal_name else None
        binary=bool(signal and signal.length==1 and not signal.is_signed and signal.scale==1 and signal.offset==0)
        self.fault_config._value_edit.setPlaceholderText("1 位信号，可编码 0 或 1" if binary else "输入故障值")
        self.fault_config._value_edit.setToolTip("此 DBC 信号只有 1 位，无法发送 2 等其他值" if binary else "")
        if binary:
            self.fault_config._target_label.setText(f"{message} / {signal_name}  ·  1 位，0 或 1")

    # ---- 故障注入 ----
    def _add_request(self, req):
        if self.active_table.busy:
            if not self._run or self._stop_after or self._close_after:
                self._on_log("正在切换或恢复计划，未追加")
                return
            self._on_inject(req, append_to=self._run)
        elif self.fault_config.case_add:
            self._edit_plan("add")
        else:
            self._enqueue(req)

    def _on_inject(self, req: FaultRequest, *, append_to=None) -> None:
        if not self._service:
            self._on_log("请先连接 CANoe")
            return
        if not self._matches_connection():
            return
        if not self._confirm_without_dbc([req]):
            return
        if self.fault_config.confirm_enabled():
            if not self._confirm_inject(req, append_to is not None):
                return
        try:
            if append_to is not None:
                fid = self._service.submit(req, append_to=append_to)
                self._on_log(f"已提交追加请求 {fid}，仅本次执行，可在活动故障表单独停止")
                return
            fid = self._service.inject(req)
            if req.dry_run:
                self._on_log(f"已提交预演请求：{fid}，不会写入")
            else:
                detail=f"确认后 {req.duration_ms} ms 自动恢复" if req.trigger_mode==TriggerMode.TIMED else "保持至停止或更新"
                if req.protection_request and getattr(self._client,'bench_lab',None):
                    count = req.disturbance_count
                    if count > 0:
                        detail = f'处理 {count} 帧后恢复' + (f'，最长 {req.duration_ms} ms' if req.trigger_mode==TriggerMode.TIMED else '')
                self._on_log(f"已提交单条注入 {fid}，{detail}。"+("整组执行请点击活动故障栏的执行按钮。" if self.active_table.steps else ""))
            self.injection_tree.record_recent(
                req.message_name or "", req.signal_name or "", req.bus or "CAN1"
            )
        except (FaultError,ValueError) as exc:
            self._on_log(f"注入失败：{exc}")
            QMessageBox.warning(self, "注入失败", str(exc))

    def _confirm_inject(self, req: FaultRequest, append=False) -> bool:
        target = req.message_name or ""
        if req.signal_name:
            target = f"{target} / {req.signal_name}"
        msg = (
            f"故障类型：{FAULT_TYPE_LABELS.get(req.fault_type, req.fault_type.value)}\n"
            f"目标：{target}\n"
            f"故障值：{req.value or '-'}\n"
            f"触发方式：{req.trigger_mode.value}"
        )
        if req.protection_request:
            count = req.disturbance_count
            msg+=f"\n干扰模式：{DISTURBANCE_MODES[req.disturbance_mode]}    次数：{count if count>0 else '无限'}"
            if req.dry_run:
                msg+="\n仅预演，不写入"
            elif getattr(self._client,'bench_lab',None):
                msg+="\nTxBench 仿真示例，结束后自动恢复正常规则。"
        if req.trigger_mode==TriggerMode.TIMED:
            msg+=f"\n定时上限：{req.duration_ms} ms"
        if append:
            msg+="\n立即追加到当前执行，不写回原用例。结束并恢复时一起停止。"
        elif self.active_table.steps:
            msg+="\n本次只执行右侧单条配置。整组执行请使用活动故障栏的按钮。"
        return (
            QMessageBox.question(self, "确认注入", msg)
            == QMessageBox.StandardButton.Yes
        )

    def _confirm_without_dbc(self, reqs: list[FaultRequest]) -> bool:
        """存在信号篡改用例且未加载 DBC 时，提醒将跳过校验与范围告警。"""
        if self._dbc_model is not None:
            return True
        if not any(r.fault_type == FaultType.SIGNAL_OVERRIDE for r in reqs):
            return True
        return (
            QMessageBox.question(
                self,
                "未加载 DBC",
                "检测到信号篡改用例，但当前未加载 DBC 文件。\n"
                "将跳过信号存在性校验与范围告警，若信号名有误可能静默失败。\n\n"
                "是否继续注入？",
            )
            == QMessageBox.StandardButton.Yes
        )

    def _on_stop_selected(self) -> None:
        fid = self.active_table.selected_fault_id()
        if not fid:
            self._on_log("整组正在执行，请使用“结束并恢复”" if self.active_table.busy else "请先在活动故障表中选择已注入的单条故障")
            return
        self._on_stop_fault(fid)

    def _on_stop_fault(self, fault_id: str) -> None:
        if not self._service:
            return
        try:
            if self._service.stop(fault_id):
                self._on_log(f"已提交停止请求：{fault_id}")
            else:
                self._on_log("该故障正在恢复，无需重复提交")
        except FaultError as exc:
            self._on_log(str(exc))

    def _on_replay_fault(self, fault_id: str) -> None:
        if not self._service:
            return
        try:
            new_id = self._service.replay(fault_id)
            self._on_log(f"已重放故障 {fault_id} → 新故障 ID {new_id}")
        except FaultError as exc:
            self._on_log(str(exc))

    def _on_recover_all(self) -> None:
        self._batch_cancelled=True
        if not self._service:
            return
        if not self._client or not self._client.is_connected():
            self._on_log("未连接，全部恢复已禁用")
            return
        try:
            if self._service.recover_all():
                self._on_log("已提交全部恢复请求")
            else:
                self._on_log("全部恢复正在执行，无需重复提交")
        except FaultError as exc:
            self._on_log(str(exc))

    # ---- 用例 ----
    def _on_save_case(self, req: FaultRequest) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "保存用例", "configs/cases/", "YAML (*.yaml *.yml)",options=QFileDialog.Option.DontConfirmOverwrite
        )
        if not path:
            return
        try:
            self._check_output(path)
            self._case_manager.save(req, path)
            self._on_log(f"用例已保存：{path}")
        except Exception as exc:
            self._on_log(f"保存用例失败：{exc}")

    def _on_load_case(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "加载用例", "configs/cases/", "用例文件 (*.csv *.xlsx *.txt *.yaml *.yml)"
        )
        if not path:
            return
        try:
            if Path(path).suffix.casefold() not in (".yaml",".yml"):
                self._import_path(path)
                return
            req = self._case_manager.load(path)
        except Exception as exc:
            self._on_log(f"加载用例失败：{exc}")
            return
        self.fault_config.apply_case(req)
        self._show_encoding_hint(req.message_name,req.signal_name)
        self._on_log(f"用例已加载：{path}")

    def _export_cases(self, title, extension):
        path, _ = QFileDialog.getSaveFileName(
            self, f"导出用例 {title}", "configs/cases/", f"{title} (*.{extension})",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        try:
            self._check_output(path)
            reqs = self._requests_to_export()
            export = self._case_manager.export_csv if extension == "csv" else self._case_manager.export_excel
            export(reqs, path, manual=bool(self._queued))
            self._on_log(f"用例已导出（共 {len(reqs)} 条）：{path}")
        except Exception as exc:
            self._on_log(f"导出用例失败：{exc}")

    def _requests_to_export(self) -> list[FaultRequest]:
        """导出用例：依次选择手动队列、当前计划、历史请求或表单。"""
        if self._queued:
            return [replace(req) for req in self._queued]
        if self.active_table.steps:
            return [replace(s.req,duration_ms=s.duration_ms,
                            trigger_mode=TriggerMode.TIMED if s.duration_ms else TriggerMode.MANUAL,
                            start_ms=s.start_ms) for s in self.active_table.steps]
        if self._service:
            reqs = self._service.list_requests()
            if reqs:
                return reqs
        return [self.fault_config.build_request()]

    def _on_import_cases(self):
        paths,_=QFileDialog.getOpenFileNames(self,"批量导入用例（可同时选择多个文件）",
                    "configs/cases/","用例文件 (*.csv *.xlsx *.txt *.yaml *.yml)")
        if paths:
            self._import_paths(paths)

    def _import_path(self,path):
        self._import_paths([path])

    def _import_paths(self,paths):
        added,failures=self._library.add(paths)
        for entry in added:
            for drafts in self._copies.values():
                drafts.pop(entry.identity,None)
        self._library_action.setText(f"用例库 ({len(self._library.entries)})")
        for error in failures:
            self._on_log(f"导入失败：{error}")
        if not added:
            self._import_error("没有可用的用例。"+("；".join(failures[:3])))
            return
        self._on_log(f"已从 {len(paths)} 个文件读取 {len(added)} 条用例。可从用例库再次选择")
        if self.active_table.busy or self._queued or self._dbc_model is None:
            self._on_log("用例已保存到本次会话的用例库，请在结束当前任务并加载 DBC 后选择")
            return
        if len(added)==1 and not failures:
            self._load_entries(added)
        else:
            self._open_library()

    def _open_library(self):
        if not self._library.entries:
            self._on_import_cases()
            return
        if self.active_table.busy or self._queued:
            self._on_log("请先结束执行或清空手动队列，再选择其他用例")
            return
        if self._dbc_model is None:
            self._on_log("请先在左侧加载 DBC，再从用例库选择")
            return
        dialog=LibraryDialog(self._library,self,edited=self._drafts)
        if dialog.exec():
            self._load_entries(dialog.picked)
        dialog.deleteLater()

    def _load_entries(self,entries):
        if not entries or self.active_table.busy or self._queued:
            return
        try:
            prepared=self._prepare_entries(entries)
        except Exception as exc:
            self._import_error(f"{exc}。所选批次未载入，原计划保持不变")
            return
        if not prepared:
            return
        self._batch_cancelled=False
        self._batch_advancing=False
        if len(prepared)==1 and prepared[0][2]:
            self._queue_source=entries[0]
            self._show_queued([s.req for s in prepared[0][1]],0,initial=True)
            self._on_log(f"已载入可编辑的手动队列 {entries[0].label}")
            return
        self._batch=prepared
        self._batch_pos=0
        self._preview_batch()
        self._on_log(f"已载入 {len(prepared)} 条用例，点击“开始用例”执行。保持到结束的步骤需手动切换")
        for i,(entry,steps,_) in enumerate(prepared,1):
            self._log_technical_threadsafe(f"待执行 {i}/{len(prepared)} {entry.label}，{len(steps)} 项")

    def _batch_label(self):
        if not self._batch:
            self.active_table.batch_label("")
            return
        entry=self._batch[self._batch_pos][0]
        count=len(self._batch)
        label=entry.case_id or entry.sheet or entry.path.stem
        rows=self.active_table.steps
        can_next=bool(count>1 and self._batch_pos+1<count and self._run and not self._run.done
                      and rows and all(s.status in ("已完成","保持中") for s in rows)
                      and any(s.status=="保持中" for s in rows))
        self.active_table.batch_label(f"{self._batch_pos+1}/{count}  {label}",count>1,can_next)
        self.active_table.info.setToolTip(entry.label+"  "+entry.title)

    def _preview_batch(self):
        entry,steps,_=self._batch[self._batch_pos]
        self.active_table.set_plan(steps)
        self._batch_label()
        self._sync_editor()
        self._focus_step(0)
        self._on_log(f"当前用例 {self._batch_pos+1}/{len(self._batch)}  {entry.label}，共 {len(steps)} 项")

    def _next_case(self):
        if self._run and self.active_table.next_btn.isEnabled() and self._service.plan_running:
            self.active_table.next_btn.setEnabled(False)
            self._service.cancel_plan("结束本条并继续")

    def _advance_batch(self):
        if not self._batch_advancing:
            return
        self._batch_advancing=False
        self.fault_config._add_btn.setEnabled(True)
        if self._batch_cancelled or not self._batch or self._close_after or self._stop_after:
            self.active_table.set_plan(self.active_table.steps)
            self._batch_label()
            return
        if self._service.pending_work:
            self._on_log("还有未完成的命令，已暂停后续用例")
            self.active_table.set_plan(self.active_table.steps)
            return
        self._batch_pos+=1
        self._preview_batch()
        self._start_plan(advance=True)

    def _paste(self):
        text,ok = QInputDialog.getMultiLineText(self,"粘贴用例步骤",
                    "例如  车速为200，持续10秒，然后车速降为50，持续1秒，然后车速为零持续到结束")
        if ok and text.strip():
            try:
                self._load_rows([["测试步骤"],[text]],"粘贴的用例")
            except Exception as exc:
                self._import_error(exc)

    def _choose(self,label,options):
        picked,ok=QInputDialog.getItem(self,"用例识别",label,options,0,False)
        return picked if ok else None

    def _import_error(self,exc):
        self._on_log(f"导入未完成：{exc}")
        if "已取消" not in str(exc):
            QMessageBox.warning(self,"导入未完成",str(exc))

    def _load_rows(self, rows, name):
        if self._service and self._service.plan_running:
            raise ValueError("请先结束正在执行的用例")
        if self._dbc_model is None:
            raise ValueError("请先在左侧加载 DBC")
        if self._queued:
            raise ValueError("手动队列仍有内容，可先导出保存，再清空队列后导入")
        queued=self._case_manager.read_manual_queue(rows)
        if queued:
            self._show_queued(queued,0)
            self._on_log(f"已导入手动队列 {name}，共 {len(queued)} 项，可拖动排序")
            return
        steps=self._prepare_rows(rows,{})
        if not steps:
            return
        self._batch=[]
        self._batch_label()
        self._run=None
        self.active_table.set_plan(steps)
        self._sync_editor()
        self._focus_step(0)
        self._log_technical_threadsafe(f"已导入 {name}，用例 {steps[0].req.related_case_id or '-'}，{len(steps)} 条")
        self._on_log(f"已导入 {name} {steps[0].req.related_case_id or ''}，共 {len(steps)} 条，"
                     f"{len({s.target for s in steps})} 个目标。请核对活动故障后点击“开始用例”。")

    def _prepare_rows(self,rows,defaults):
        mappings={}
        def choose(label,options):
            k=(label,tuple(options))
            if k not in mappings:
                mappings[k]=self._choose(label,options)
            return mappings[k]
        try:
            return make_plan(rows,self._dbc_model,choose,defaults.get("ms"))
        except ValueError as exc:
            if "缺少持续时间" not in str(exc):
                raise
            ms,ok=ask_duration(self)
            if not ok:
                return None
            defaults["ms"]=ms
            return make_plan(rows,self._dbc_model,choose,ms)

    def _can_edit(self):
        if self.active_table.busy or self._stop_after or self._close_after or self._batch_advancing:
            self._on_log("执行或恢复期间队列已锁定")
            return False
        return True

    def _show_queued(self,requests,index,initial=False):
        cleaned=[replace(r,parallel_group="") if r.parallel_group and
                       (i==0 or requests[i-1].parallel_group!=r.parallel_group) and
                       (i+1==len(requests) or requests[i+1].parallel_group!=r.parallel_group)
                       else r for i,r in enumerate(requests)]
        preview=manual_steps(cleaned,self._dbc_model)
        if not self._queued:
            self._parked=list(self.active_table.steps)
        self._queued=cleaned
        self._run=None
        self.active_table.set_plan(preview,manual=True)
        if self._queue_source and not initial:
            self._drafts[self._queue_source.identity]=(preview,True)
        self._sync_editor()
        table=self.active_table._table
        table.setCurrentCell(index,2)
        table.scrollToItem(table.item(index,2))
        self._inspect_step(preview[index])

    def _enqueue(self,req):
        if not self._can_edit():
            return
        try:
            self._show_queued([*self._queued,replace(req)],len(self._queued))
            self._on_log(f"已加入第 {len(self._queued)} 项：{req.message_name}.{req.signal_name or req.fault_type.value} "
                         f"{req.value or ''}。可拖动排序，点击“执行队列”统一下发")
        except ValueError as exc:
            self._on_log(f"入队失败：{exc}")

    def _selected_queued(self):
        row=self.active_table._table.currentRow()
        if not 0<=row<len(self._queued):
            self._on_log("请先在活动故障中选择手动队列项")
            return -1
        return row

    def _update_queued(self):
        if not self._can_edit():
            return
        index=self._selected_queued()
        if index>=0:
            reqs=list(self._queued)
            reqs[index]=replace(self.fault_config.build_request(),parallel_group=reqs[index].parallel_group,start_ms=reqs[index].start_ms)
            try:
                self._show_queued(reqs,index)
                self._on_log(f"已更新手动队列第 {index+1} 项")
            except ValueError as exc:
                self._on_log(f"更新失败：{exc}")

    def _remove_queued(self):
        if not self._can_edit():
            return
        i=self._selected_queued()
        if i<0:
            return
        reqs=self._queued[:i]+self._queued[i+1:]
        if reqs:
            self._show_queued(reqs,min(i,len(reqs)-1))
        else:
            self._clear_plan()
        self._on_log(f"已移除手动队列第 {i+1} 项")

    def _move_queued(self,old,new):
        self._move_table(old,new)

    def _inspect_step(self,s):
        self.active_table.time_box.setValue(s.start_ms)
        self.injection_tree.reveal(s.req)
        if self._queued and self.active_table.manual_mode:
            index=next((i for i,row in enumerate(self.active_table.steps) if row is s),None)
            if index is not None and index<len(self._queued):
                preview=self.fault_config._dry_run_check.isChecked()
                self.fault_config.apply_case(self._queued[index])
                self._show_encoding_hint(s.req.message_name,s.req.signal_name)
                self.fault_config._dry_run_check.setChecked(preview)
                return
        self.fault_config.apply_case(replace(s.req,duration_ms=s.duration_ms,
            trigger_mode=TriggerMode.TIMED if s.duration_ms else TriggerMode.MANUAL))

        self._show_encoding_hint(s.req.message_name,s.req.signal_name)

    def _matches_connection(self):
        selected=(self.connection_panel.cfg_path(),self.connection_panel._mode_combo.currentData())
        if selected!=self._connected_cfg:
            self._on_log("模式或工程已更改，请重新连接后再执行")
            return False
        return True

    def _start_plan(self,advance=False):
        if not self._service or not self._client.is_measurement_running():
            self._on_log("请先连接并启动测量，再开始用例")
            return
        if not self._matches_connection():
            return
        try:
            manual=bool(self._queued)
            if not advance:
                self._batch_cancelled=False
                if self._batch and not manual and self._batch_pos:
                    self._batch_pos=0
                    self._preview_batch()
            ordered=manual or bool(self._batch and self._batch[self._batch_pos][2])
            steps=manual_steps(self._queued,self._dbc_model) if manual else self.active_table.steps
            if manual and self.fault_config._dry_run_check.isChecked():
                raise ValueError("仅预演已开启，手动队列未执行")
            if manual and self.fault_config.confirm_enabled():
                answer=QMessageBox.question(self,"确认执行队列",
                    f"按时间轴执行共 {len(steps)} 项？只确认这一次。\n"
                    "指定开始时间的项目独立执行，自动项等待前序定时完成。各项独立恢复。")
                if answer!=QMessageBox.StandardButton.Yes:
                    return
            if not manual and self._batch:
                entry=self._batch[self._batch_pos][0]
                self._log_technical_threadsafe(f"执行 {self._batch_pos+1}/{len(self._batch)} {entry.label}")
            self._run=self._service.start_plan(steps,manual=ordered)
            self.fault_config.live_add=True
            self.fault_config.show_case_add(self.fault_config.case_add)
            self.active_table.set_plan(self._run.steps,True,manual=manual)
            self._on_log(f"开始执行 {len(steps)} 条计划，"+("按独立时间轴下发" if manual else "按相对开始时间下发"))
        except (ValueError,FaultError) as exc:
            self._on_log(f"无法开始：{exc}")
            QMessageBox.warning(self,"无法开始用例",str(exc))

    def _end_plan(self):
        self._batch_cancelled=True
        if self._service and self._service.plan_running:
            self._service.cancel_plan()
            self._on_log("正在结束用例并恢复初始输入")

    def _clear_plan(self):
        if self._service and self._service.plan_running:
            return
        self._run=None
        self._queued=[]
        self._queue_source=None
        parked,self._parked=self._parked,[]
        self._batch_advancing=False
        if not parked:
            self._batch=[]
            self._batch_pos=0
        self.active_table.set_plan(parked)
        self._batch_label()
        self._sync_editor()
        if parked:
            self._focus_step(0)
            self._on_log("已清空手动队列，重新显示原导入计划")

    def closeEvent(self,event):
        self._batch_cancelled=True
        if (self._service and self._close_recovery_failed and self._service.list_active()
                and not self._service.pending_work):
            answer=QMessageBox.question(self,"恢复尚未确认",
                "上次恢复未成功，退出可能留下未恢复的仿真输入。仍要关闭窗口吗？\n选择“否”可继续检查并重试。",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            if answer==QMessageBox.StandardButton.Yes:
                self._on_log("用户确认退出，仍有输入未确认恢复")
                self._stop_write_reader()
                self._service.stop_worker()
                self._shutdown_crc()
                self._save_layout()
                event.accept()
            else:
                self._close_recovery_failed=False
                event.ignore()
            return
        if self._service and (self._service.pending_work or self._service.list_active()):
            event.ignore()
            if not self._close_after:
                self._close_after=True
                try:
                    self._service.recover_all("关闭窗口")
                except FaultError as exc:
                    self._close_after=False
                    self._on_log(f"关闭前恢复失败：{exc}")
            return
        self._stop_write_reader()
        if self._service:
            self._service.stop_worker()
        self._shutdown_crc()
        self._save_layout()
        event.accept()

    def _stop_write_reader(self):
        if self._reader:
            self._reader.stop()
            self._reader=None

    def _start_write_reader(self,client,mode):
        self._stop_write_reader()
        if mode!="real":
            self._append_write("〔离线模拟未连接 CANoe Write，下面不会生成仿真日志〕")
            return
        self._append_write("〔连接 CANoe Write，首次同步包含窗口已有内容〕")
        try:
            self._reader=WriteReader(client,self._log_bridge.canoe.emit)
            self._reader.start()
        except Exception as exc:
            self._stop_write_reader()
            self._append_write(f"〔无法启动 Write 读取〕{exc}")

    def _on_write_message(self,reader,text):
        if reader is self._reader:
            self._append_write(text)

    def _append_write(self,text):
        logging.getLogger("fi_panel.canoe").info(text)
        self.canoe_log_view.appendPlainText(f"[{datetime.now():%H:%M:%S}] {text}")

    def _open_log_file(self):
        path,_=QFileDialog.getOpenFileName(self,"查看 CANoe 文本日志","","CANoe 文本日志 (*.log *.asc *.txt)")
        if not path:
            return
        try:
            data=load_log_tail(path)
            # A local snapshot is displayed separately from the live Write file.
            self.canoe_log_view.appendPlainText(f"〔文件快照 {Path(path).name}〕\n{data}\n〔文件快照结束〕")
            self._show_log.setChecked(True)
            self._expand_log_tab(2)
            self.log_tabs.setCurrentIndex(2)
        except Exception as exc:
            self._on_log(f"读取日志文件失败：{exc}")

    def _on_export_log(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出日志", "logs/", "文本 (*.txt)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("=== 操作日志 ===\n")
                f.write(self.log_view.toPlainText())
                f.write("\n=== 技术日志 ===\n")
                f.write(self.tech_log_view.toPlainText())
                f.write("\n=== CANoe 日志 ===\n")
                f.write(self.canoe_log_view.toPlainText())
            self._on_log(f"日志已导出：{path}")
        except Exception as exc:
            self._on_log(f"导出日志失败：{exc}")

    # ---- 服务状态回调（后台线程 -> UI 线程）----
    def _on_service_state(self, payload):
        service,state=payload
        if service is not self._service:
            return
        if not state.active:
            self._close_recovery_failed=False
        if self._run is not None and state.plan is self._run:
            self.active_table.set_plan(state.rows,state.plan_running,state.plan_origin,state.active,
                                       manual=bool(self._queued))
            if not self._queued:
                self._batch_label()
            if not state.plan_running:
                run=self._run
                self._run=None
                self.fault_config.live_add=False
                self._sync_editor()
                self.fault_config._add_btn.setEnabled(True)
                if (not self._queued and not self._batch_cancelled and not run.error
                        and run.stop_reason in ("计划执行完毕","结束本条并继续")
                        and self._batch_pos+1<len(self._batch)):
                    self._batch_advancing=True
                    self.active_table.set_plan(state.rows,True,state.plan_origin,state.active)
                    self.fault_config._add_btn.setEnabled(False)
                    QTimer.singleShot(80,self._advance_batch)
        else:
            self.active_table.refresh(state.active)
        if (self._stop_after or self._close_after) and not service.pending_work:
            close,stop=self._close_after,self._stop_after
            self._close_after=self._stop_after=False
            if service.list_active():
                self._close_recovery_failed=close
                self._on_log("恢复失败，保留测量和活动故障，请核对技术日志后再次恢复")
            else:
                if stop:
                    self._on_stop()
                if close:
                    self.close()
        if state.last_message and state.last_message != self._last_logged_msg:
            self._last_logged_msg = state.last_message
            self._on_log(state.last_message)

    # ---- 日志 ----
    def _log_technical_threadsafe(self, msg: str) -> None:
        """FaultService 技术日志（系统变量 / Ack / 错误细节）→ 技术日志视图。"""
        logging.getLogger("fi_panel.technical").info(msg)
        self._log_bridge.technical.emit(msg)

    def _on_technical_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.tech_log_view.append(f"[{ts}] {msg}")

    def _on_log(self, msg: str) -> None:
        if any(term in msg for term in ("失败","中止","无法","未连接","请先","未确认","未完成","已更改")):
            self._show_log.setChecked(True)
            self.log_tabs.setCurrentIndex(0)
            if self.log_tabs.height()<47:
                self._toggle_log()
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_view.append(f"[{ts}] {msg}")
        self.log_tabs.setTabToolTip(0,msg)
        if self.log_tabs.height()<47:
            self._log_size.setToolTip(msg)
        logging.getLogger("fi_panel").info(msg)