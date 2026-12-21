"""注入点选择树：按总线分组展示报文/信号，支持搜索过滤、收藏与最近使用。"""
from __future__ import annotations

from app.ui.layout import ShortLabel
from PyQt6.QtCore import QSettings, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QAbstractItemView,
    QHeaderView,
    QSizePolicy,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

_ROLE_KIND = Qt.ItemDataRole.UserRole
_ROLE_MSG = Qt.ItemDataRole.UserRole + 1
_ROLE_SIG = Qt.ItemDataRole.UserRole + 2
_ROLE_BUS = Qt.ItemDataRole.UserRole + 3

_FAVORITES_LABEL = "★ 收藏"
_RECENT_LABEL = "最近使用"


class InjectionTree(QWidget):
    # message_name, signal_name, bus（选中报文时 signal_name 为空字符串）
    item_selected = pyqtSignal(str, str, str)
    dbc_loaded = pyqtSignal(str)  # dbc 文件路径

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dbc_model = None
        self._settings = QSettings("fi_panel", "injection_tree_270")
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.setProperty("card",True)
        self.setMinimumSize(187,126)
        layout.setContentsMargins(10,7,10,6)
        layout.setSpacing(5)

        header = QHBoxLayout()
        title = QLabel("注入点")
        title.setProperty("title",True)
        header.addWidget(title)
        header.addStretch(1)
        self._load_btn = QPushButton("加载 DBC")
        self._load_btn.setProperty("plain",True)
        self._load_btn.clicked.connect(self._on_browse)
        header.addWidget(self._load_btn)
        layout.addLayout(header)

        # 搜索框
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("搜索报文 / 信号 / ID…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._on_search_changed)
        layout.addWidget(self._search_edit)

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.header().setStretchLastSection(False)
        self._tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self._tree.setIndentation(16)
        self._tree.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._tree.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
        self._tree.setMinimumHeight(32)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_context_menu)
        self._tree.currentItemChanged.connect(self._on_current_changed)
        layout.addWidget(self._tree, 1)

        self._path_label = ShortLabel("未加载 DBC")
        self._path_label.setProperty("muted",True)
        layout.addWidget(self._path_label)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._path_label.setVisible(self.height()>=176)
        self._load_btn.setToolTip(self._path_label.toolTip())

    # ---- 公开接口 ----
    def _on_browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 DBC 文件", "", "DBC 文件 (*.dbc);;所有文件 (*)"
        )
        if path:
            self.dbc_loaded.emit(path)

    def load_model(self, dbc_model) -> None:
        self._dbc_model = dbc_model
        self._rebuild_tree()
        if dbc_model:
            from pathlib import Path
            self._path_label.setText(f"已加载：{Path(dbc_model.path).name}")
            self._path_label.setToolTip(str(dbc_model.path))
        else:
            self._path_label.setText("未加载 DBC")
            self._path_label.setToolTip("")
        self._load_btn.setToolTip(self._path_label.toolTip())

    def reveal(self, req):
        self._search_edit.clear()
        for i in range(self._tree.topLevelItemCount()):
            group = self._tree.topLevelItem(i)
            if group.data(0,_ROLE_BUS)!=req.bus:
                continue
            for j in range(group.childCount()):
                msg=group.child(j)
                if msg.data(0,_ROLE_MSG)!=req.message_name:
                    continue
                item=msg
                for k in range(msg.childCount()):
                    if msg.child(k).data(0,_ROLE_SIG)==req.signal_name:
                        item=msg.child(k)
                        break
                group.setExpanded(True)
                msg.setExpanded(True)
                self._tree.setCurrentItem(item)
                self._tree.scrollToItem(item)
                return

    def record_recent(self, message_name: str, signal_name: str, bus: str = "CAN1") -> None:
        """记录最近注入的信号（最多 10 个），并记住所属总线。"""
        if not signal_name:
            return
        recent = self._read_list("recent")
        recent = [e for e in recent if not self._entry_matches(e, message_name, signal_name)]
        recent.insert(0, f"{message_name}|{signal_name}|{bus}")
        self._write_list("recent", recent[:10])
        self._rebuild_tree()

    # ---- 构建树 ----
    def _rebuild_tree(self) -> None:
        self._tree.clear()
        keyword = self._search_edit.text().strip() if hasattr(self, "_search_edit") else ""

        if self._dbc_model is None:
            return

        self._add_favorites()
        self._add_recent()

        if keyword:
            self._add_search_results(keyword)
        else:
            self._add_bus_groups()
        self._tree.expandToDepth(1)
        for i in range(self._tree.topLevelItemCount()):
            item=self._tree.topLevelItem(i)
            if item.data(0,_ROLE_KIND) in ("favorites","recent"):
                item.setExpanded(False)

    def _add_bus_groups(self) -> None:
        for group in self._dbc_model.build_bus_tree():
            bus = group["bus"]
            bus_item = QTreeWidgetItem([f"{bus}"])
            bus_item.setData(0, _ROLE_KIND, "bus")
            bus_item.setData(0, _ROLE_BUS, bus)
            for msg in group["messages"]:
                msg_item = self._make_message_item(msg, bus)
                bus_item.addChild(msg_item)
            self._tree.addTopLevelItem(bus_item)

    def _add_search_results(self, keyword: str) -> None:
        results = self._dbc_model.search(keyword)
        root = QTreeWidgetItem([f"搜索结果（{len(results)}）"])
        root.setData(0, _ROLE_KIND, "search")
        for info in results:
            msg_item = QTreeWidgetItem([f"{info.message_name}"])
            msg_item.setData(0, _ROLE_KIND, "message")
            msg_item.setData(0, _ROLE_MSG, info.message_name)
            msg_item.setData(0, _ROLE_SIG, "")
            msg_item.setData(0, _ROLE_BUS, "")
            sig_item = QTreeWidgetItem([info.name])
            sig_item.setData(0, _ROLE_KIND, "signal")
            sig_item.setData(0, _ROLE_MSG, info.message_name)
            sig_item.setData(0, _ROLE_SIG, info.name)
            sig_item.setData(0, _ROLE_BUS, "")
            msg_item.addChild(sig_item)
            root.addChild(msg_item)
        self._tree.addTopLevelItem(root)

    def _make_message_item(self, msg: dict, bus: str) -> QTreeWidgetItem:
        msg_item = QTreeWidgetItem(
            [f"{msg['message_name']} (0x{msg['message_id']:X})"]
        )
        msg_item.setData(0, _ROLE_KIND, "message")
        msg_item.setData(0, _ROLE_MSG, msg["message_name"])
        msg_item.setData(0, _ROLE_SIG, "")
        msg_item.setData(0, _ROLE_BUS, bus)
        for sig in msg["signals"]:
            child = QTreeWidgetItem([sig["name"]])
            child.setToolTip(0, f"{bus}   {msg['message_name']}.{sig['name']}")
            child.setData(0, _ROLE_KIND, "signal")
            child.setData(0, _ROLE_MSG, msg["message_name"])
            child.setData(0, _ROLE_SIG, sig["name"])
            child.setData(0, _ROLE_BUS, bus)
            msg_item.addChild(child)
        return msg_item

    # ---- 收藏 / 最近 ----
    def _add_favorites(self) -> None:
        favorites = self._read_list("favorites")
        if not favorites:
            return
        root = QTreeWidgetItem([_FAVORITES_LABEL])
        root.setData(0, _ROLE_KIND, "favorites")
        for entry in favorites:
            msg, sig, bus = self._split_entry(entry)
            root.addChild(self._make_leaf_item(msg, sig, bus))
        self._tree.insertTopLevelItem(0, root)

    def _add_recent(self) -> None:
        recent = self._read_list("recent")
        if not recent:
            return
        root = QTreeWidgetItem([_RECENT_LABEL])
        root.setData(0, _ROLE_KIND, "recent")
        for entry in recent:
            msg, sig, bus = self._split_entry(entry)
            root.addChild(self._make_leaf_item(msg, sig, bus))
        self._tree.insertTopLevelItem(0, root)

    def _make_leaf_item(self, message_name: str, signal_name: str, bus: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([f"{message_name} / {signal_name}"])
        item.setData(0, _ROLE_KIND, "signal")
        item.setData(0, _ROLE_MSG, message_name)
        item.setData(0, _ROLE_SIG, signal_name)
        item.setData(0, _ROLE_BUS, bus)
        return item

    @staticmethod
    def _split_entry(entry: str) -> tuple[str, str, str]:
        """解析 '消息|信号' 或 '消息|信号|总线'（旧数据缺总线默认 CAN1）。"""
        if "|" in entry:
            parts = entry.split("|", 2)
            msg, sig = parts[0], parts[1]
            bus = parts[2] if len(parts) > 2 else "CAN1"
            return msg, sig, bus
        return "", entry, "CAN1"

    @staticmethod
    def _entry_matches(entry: str, message_name: str, signal_name: str) -> bool:
        msg, sig, _ = InjectionTree._split_entry(entry)
        return msg == message_name and sig == signal_name

    def _read_list(self, key: str) -> list[str]:
        value = self._settings.value(key, [])
        if isinstance(value, str):
            return [value]
        return list(value or [])

    def _write_list(self, key: str, entries: list[str]) -> None:
        self._settings.setValue(key, entries)

    def _is_favorite(self, message_name: str, signal_name: str) -> bool:
        return any(
            self._entry_matches(e, message_name, signal_name)
            for e in self._read_list("favorites")
        )

    def _toggle_favorite(self, message_name: str, signal_name: str, bus: str = "CAN1") -> None:
        favorites = self._read_list("favorites")
        matched = [
            e for e in favorites
            if self._entry_matches(e, message_name, signal_name)
        ]
        if matched:
            for e in matched:
                favorites.remove(e)
        else:
            favorites.insert(0, f"{message_name}|{signal_name}|{bus}")
        self._write_list("favorites", favorites)
        self._rebuild_tree()

    # ---- 交互 ----
    def _on_search_changed(self, _text: str) -> None:
        if self._dbc_model is not None:
            self._rebuild_tree()

    def _on_context_menu(self, pos) -> None:
        item = self._tree.itemAt(pos)
        if item is None or item.data(0, _ROLE_KIND) != "signal":
            return
        msg = item.data(0, _ROLE_MSG) or ""
        sig = item.data(0, _ROLE_SIG) or ""
        bus = item.data(0, _ROLE_BUS) or "CAN1"
        menu = QMenu(self)
        label = "取消收藏" if self._is_favorite(msg, sig) else "收藏"
        action = menu.addAction(label)
        action.triggered.connect(lambda: self._toggle_favorite(msg, sig, bus))
        menu.exec(self._tree.viewport().mapToGlobal(pos))

    def _on_current_changed(self, current, previous) -> None:
        if current is None:
            return
        msg = current.data(0, _ROLE_MSG) or ""
        sig = current.data(0, _ROLE_SIG) or ""
        bus = current.data(0, _ROLE_BUS) or ""
        if msg:
            self.item_selected.emit(msg, sig, bus)