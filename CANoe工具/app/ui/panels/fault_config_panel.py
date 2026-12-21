"""故障配置面板：故障类型、目标、故障值、触发方式、干扰参数与操作按钮。"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QEvent, pyqtSignal
from app.ui.layout import ShortLabel
from app.ui.number_input import IntegerInput
from PyQt6.QtWidgets import (
    QGridLayout,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.models import (
    DISTURBANCE_MODES,
    FAULT_TYPE_LABELS,
    TRIGGER_MODE_LABELS,
    VALUE_KIND_LABELS,
    FaultRequest,
    FaultType,
    TriggerMode,
    ValueKind,
)


class FaultConfigPanel(QWidget):
    enqueue_requested = pyqtSignal(object)
    inject_requested = pyqtSignal(object)  # FaultRequest
    stop_requested = pyqtSignal()          # 停止当前选中的活动故障
    recover_all_requested = pyqtSignal()
    save_case_requested = pyqtSignal(object)  # FaultRequest
    load_case_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._message_name: str | None = None
        self._signal_name: str | None = None
        self._build_ui()

    def _build_ui(self):
        self.setProperty("card",True)
        self.setMinimumSize(292,126)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10,7,10,8)
        layout.setSpacing(6)
        top=QHBoxLayout()
        title=QLabel("故障配置")
        title.setProperty("title",True)
        top.addWidget(title)
        self._target_label=ShortLabel("请从左侧选择目标")
        self._target_label.setStyleSheet("color:#1b6098;")
        top.addWidget(self._target_label,1)
        for attr,label,callback in (("_load_btn","加载用例",self.load_case_requested.emit),
                                    ("_save_btn","保存用例",self._on_save_case)):
            btn=QPushButton(label)
            btn.setProperty("plain",True)
            btn.clicked.connect(callback)
            setattr(self,attr,btn)
            top.addWidget(btn)
        layout.addLayout(top)
        self.scroll=QScrollArea()
        self.scroll.setObjectName("faultConfigScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
        self.scroll.setMinimumHeight(38)
        self.fields=QWidget()
        self.fields.setObjectName("fields")
        self.grid=QGridLayout(self.fields)
        self.grid.setContentsMargins(0,2,5,3)
        self.grid.setVerticalSpacing(6)
        self.grid.setHorizontalSpacing(8)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.fields)
        layout.addWidget(self.scroll,1)

        def combo(options):
            box=QComboBox()
            for data,label in options.items():
                box.addItem(label,data)
            box.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
            return box

        self._bus_combo=combo({"CAN1":"CAN1"})
        self._type_combo=combo(FAULT_TYPE_LABELS)
        self._value_edit=QLineEdit()
        self._value_edit.setPlaceholderText("输入故障值")
        self._value_kind_combo=combo(VALUE_KIND_LABELS)
        self._trigger_combo=combo(TRIGGER_MODE_LABELS)
        self._duration_edit=QLineEdit()
        self._duration_edit.setPlaceholderText("定时触发时填写")
        self._mode_combo=combo(DISTURBANCE_MODES)
        self._count_spin=IntegerInput(-1, 1_000_000)
        self._count_spin.setSpecialValueText("无限")
        self._count_spin.setValue(-1)
        self._note_edit=QLineEdit()
        self._note_edit.setPlaceholderText("选填")
        self._confirm_check=QCheckBox("注入前确认")
        self._confirm_check.setChecked(True)
        self._dry_run_check=QCheckBox("仅预演")
        self._dry_run_check.setToolTip("手动注入时仅生成指令，不写入 CANoe")
        self._checks=QWidget()
        checks=QHBoxLayout(self._checks)
        checks.setContentsMargins(0,0,0,0)
        checks.setSpacing(10)
        checks.addWidget(self._confirm_check)
        checks.addWidget(self._dry_run_check)
        checks.addStretch(1)
        self._fields=[]
        for text,widget in [("总线",self._bus_combo),("故障类型",self._type_combo),
                            ("故障值",self._value_edit),("值类型",self._value_kind_combo),
                            ("触发方式",self._trigger_combo),("时长 (ms)",self._duration_edit),
                            ("干扰模式",self._mode_combo),("干扰次数",self._count_spin),
                            ("备注",self._note_edit)]:
            label=QLabel(text)
            label.setBuddy(widget)
            label.setProperty("muted",True)
            widget.setAccessibleName(text)
            self._fields.append((label,widget))
        self._layout_key=None
        self._type_combo.currentIndexChanged.connect(self._reflow)
        self._mode_combo.currentIndexChanged.connect(self._reflow)
        self._count_spin.setToolTip("输入帧数，-1 表示无限。定时和帧数同时设置时先到先停")
        self._trigger_combo.currentIndexChanged.connect(self._trigger_changed)
        self.scroll.viewport().installEventFilter(self)
        self._trigger_changed()
        self._reflow()
        footer=QHBoxLayout()
        footer.setSpacing(6)
        self._inject_btn=QPushButton("单条注入")
        self._inject_btn.setProperty("primary",True)
        self._inject_btn.setToolTip("只执行当前配置。整组故障请使用下方的开始用例或执行队列。")
        self._inject_btn.clicked.connect(self._on_inject)
        self.case_add=False
        self._add_btn=QPushButton("加入队列")
        self._add_btn.setToolTip("把当前设置加入活动故障，拖动调整顺序后统一执行（Ctrl+Enter）")
        self._add_btn.setShortcut("Ctrl+Return")
        self._add_btn.clicked.connect(lambda:self.enqueue_requested.emit(self.build_request()))
        self._stop_btn=QPushButton("停止选中")
        self._stop_btn.clicked.connect(self.stop_requested.emit)
        self._recover_btn=QPushButton("全部恢复")
        self._recover_btn.clicked.connect(self.recover_all_requested.emit)
        for btn in (self._inject_btn,self._add_btn,self._stop_btn,self._recover_btn):
            footer.addWidget(btn,1)
        layout.addLayout(footer)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        compact=self.width()<362
        self._inject_btn.setText("单条" if compact else "单条注入")
        self.show_case_add(getattr(self,"case_add",False))
        self._stop_btn.setText("停止" if compact else "停止选中")
        self._recover_btn.setText("全恢复" if compact else "全部恢复")

    def show_case_add(self,enabled):
        self.case_add=enabled
        compact=self.width()<362
        if getattr(self,"live_add",False):
            self._add_btn.setText("追加" if compact else "运行中追加")
            self._add_btn.setToolTip("立即执行右侧故障，可单独停止。仅本次有效，结束并恢复时一并清理（Ctrl+Enter）")
            return
        self._add_btn.setText(("加用例" if compact else "加入用例") if enabled else
                              ("入队" if compact else "加入队列"))
        self._add_btn.setToolTip("加入当前用例副本，开始时间见活动故障栏（Ctrl+Enter）" if enabled else
                                 "把当前设置加入活动故障，拖动调整顺序后统一执行（Ctrl+Enter）")

    def _trigger_changed(self):
        timed=self._selected_trigger_mode()==TriggerMode.TIMED
        self._duration_edit.setEnabled(timed)
        if not timed:
            self._duration_edit.clear()

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Resize and obj is self.scroll.viewport():
            self._reflow()
        return super().eventFilter(obj,event)

    def _reflow(self):
        typ=self._selected_fault_type()
        disturb=typ in (FaultType.CHECKSUM_DISTURB,FaultType.COUNTER_DISTURB)
        self._value_edit.setPlaceholderText("新周期 (ms)" if typ==FaultType.CYCLE_TIME_CHANGE else "输入故障值")
        self._type_combo.setToolTip("TxBench 手动干扰示例支持逐帧测试。其他工程需专用执行器，回执不能证明帧已改变。" if disturb else "")
        if disturb:
            self._value_edit.setPlaceholderText(("整数或 0x 十六进制","沿用上一帧","自动生成","非零整数，如 1")[self._mode_combo.currentIndex()])
        self._value_edit.setEnabled(typ!=FaultType.MESSAGE_DROP and not (disturb and self._mode_combo.currentIndex() in (1,2)))
        self._value_kind_combo.setEnabled(typ==FaultType.SIGNAL_OVERRIDE)
        pairs=2 if self.scroll.width()>=367 else 1
        separate=self.scroll.width()<485
        if self._layout_key==(pairs,disturb,separate,typ):
            return
        self._layout_key=(pairs,disturb,separate,typ)
        while self.grid.count():
            self.grid.takeAt(0)
        self.grid.setColumnStretch(1,1)
        self.grid.setColumnStretch(3,1 if pairs==2 else 0)
        i=0
        order=(2,3,4,5,0,1,6,7,8) if typ==FaultType.SIGNAL_OVERRIDE else (0,1,2,3,4,5,6,7,8)
        for index in order:
            label,widget=self._fields[index]
            visible=disturb or index not in (6,7)
            label.setVisible(visible)
            widget.setVisible(visible)
            if visible:
                row,col=divmod(i,pairs)
                self.grid.addWidget(label,row,2*col)
                self.grid.addWidget(widget,row,2*col+1,1,3 if pairs==2 and separate and index==8 else 1)
                i+=1
        row,col=divmod(i,pairs)
        if pairs==2 and separate:
            self.grid.addWidget(self._checks,row+1,0,1,4)
        else:
            self.grid.addWidget(self._checks,row,2*col,1,2)

    # ---- 外部接口 ----
    def set_target(self, message_name: str, signal_name: str, bus: str | None = None) -> None:
        self._message_name = message_name or None
        self._signal_name = signal_name or None
        if bus:
            self._set_bus(bus)
        if self._signal_name:
            self._target_label.setText(f"{message_name} / {signal_name}")
        else:
            self._target_label.setText(message_name or "请从左侧选择目标")
        self._update_type_enabled()

    def _set_bus(self, bus: str) -> None:
        """选中总线；若下拉中不存在则先加入。"""
        if not bus:
            return
        if self._bus_combo.findText(bus) < 0:
            self._bus_combo.addItem(bus)
        self._bus_combo.setCurrentText(bus)

    def set_available_buses(self, buses: list[str]) -> None:
        """用 DBC 实际总线列表替换下拉内容（保留当前选择）。"""
        current = self._bus_combo.currentText()
        self._bus_combo.clear()
        self._bus_combo.addItems(buses or ["CAN1"])
        idx = self._bus_combo.findText(current)
        self._bus_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def confirm_enabled(self) -> bool:
        return self._confirm_check.isChecked()

    def build_request(self) -> FaultRequest:
        duration = self._parse_int(self._duration_edit.text()) if self._selected_trigger_mode()==TriggerMode.TIMED else None
        return FaultRequest(
            fault_type=self._selected_fault_type(),
            bus=self._bus_combo.currentText(),
            message_name=self._message_name,
            signal_name=self._signal_name,
            value=(self._value_edit.text().strip() or None) if self._value_edit.isEnabled() else None,
            value_kind=ValueKind(self._value_kind_combo.currentData()),
            duration_ms=duration,
            trigger_mode=self._selected_trigger_mode(),
            disturbance_mode=self._mode_combo.currentData(),
            disturbance_count=self._count_spin.value(),
            dry_run=self._dry_run_check.isChecked(),
            note=self._note_edit.text().strip(),
        )

    def apply_case(self, req: FaultRequest) -> None:
        """将用例回填到配置面板（含目标与总线）。"""
        self.set_target(req.message_name or "", req.signal_name or "", req.bus or "")
        self._set_bus(req.bus or "CAN1")
        self._type_combo.setCurrentIndex(self._type_combo.findData(req.fault_type))
        self._value_edit.setText(req.value or "")
        idx = self._value_kind_combo.findData(req.value_kind)
        self._value_kind_combo.setCurrentIndex(max(0, idx))
        self._duration_edit.setText(str(req.duration_ms) if req.duration_ms else "")
        self._trigger_combo.setCurrentIndex(self._trigger_combo.findData(req.trigger_mode))
        self._mode_combo.setCurrentIndex(max(0, self._mode_combo.findData(req.disturbance_mode)))
        self._count_spin.setValue(req.disturbance_count)
        self._dry_run_check.setChecked(req.dry_run)
        self._note_edit.setText(req.note or "")

    # ---- 内部 ----
    def _update_type_enabled(self):
        has_signal=bool(self._signal_name)
        box=self._type_combo
        for i in range(box.count()):
            is_signal=box.itemData(i)==FaultType.SIGNAL_OVERRIDE
            box.model().item(i).setEnabled(not self._message_name or has_signal==is_signal)
        if not box.model().item(box.currentIndex()).isEnabled():
            box.setCurrentIndex(0 if has_signal else 1)

    def _selected_fault_type(self):
        return FaultType(self._type_combo.currentData())

    def _selected_trigger_mode(self):
        return TriggerMode(self._trigger_combo.currentData())

    @staticmethod
    def _parse_int(text: str) -> int | None:
        text = text.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None

    def _on_inject(self) -> None:
        self.inject_requested.emit(self.build_request())

    def _on_save_case(self) -> None:
        self.save_case_requested.emit(self.build_request())