"""Remote window for the MC55 File Manager: the device's screen, programs,
registry and status, over the File Manager's connection (File Server 1.1+)."""
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy,
    QStyle, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from mc55 import KEYS

REG_TYPES = ["sz", "dword", "multi", "binary"]


class ScreenLabel(QLabel):
    """Shows the device screen scaled to fit; a click becomes a tap."""

    def __init__(self, on_tap):
        super().__init__("Press Refresh to see the device screen.")
        self.on_tap = on_tap
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(240, 320)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.image = None
        self.setCursor(Qt.PointingHandCursor)

    def set_image(self, img):
        self.image = img
        self._rescale()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._rescale()

    def _rescale(self):
        if self.image is None:
            return
        pm = QPixmap.fromImage(self.image)
        if pm.width() > self.width() or pm.height() > self.height():
            pm = pm.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.setPixmap(pm)

    def mousePressEvent(self, e):
        pm = self.pixmap()
        if self.image is None or pm is None or pm.isNull():
            return
        # Where the pixmap sits inside the (centred) label
        ox = (self.width() - pm.width()) / 2
        oy = (self.height() - pm.height()) / 2
        p = e.position() if hasattr(e, "position") else QPoint(e.x(), e.y())
        x = (p.x() - ox) * self.image.width() / pm.width()
        y = (p.y() - oy) * self.image.height() / pm.height()
        if 0 <= x < self.image.width() and 0 <= y < self.image.height():
            self.on_tap(int(x), int(y))


class RemoteWindow(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("MC55 Remote")
        self.resize(640, 760)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        st = self.style()

        tabs = QTabWidget()
        tabs.addTab(self._screen_tab(), "Screen")
        tabs.addTab(self._programs_tab(st), "Programs")
        tabs.addTab(self._registry_tab(st), "Registry")
        tabs.addTab(self._info_tab(), "Device")
        tabs.currentChanged.connect(self._tab_changed)
        self.tabs = tabs

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)

        self.live_timer = QTimer(self)
        self.live_timer.setSingleShot(True)
        self.live_timer.timeout.connect(self._live_tick)

    # ------------------------------------------------ plumbing

    def call(self, fn, *args):
        """Run a device call; on a connection error reconnect once.
        Returns the call's result (True when it has none), or None if it failed."""
        dev = self.win.dev
        if dev is None:
            self.live.setChecked(False)
            QMessageBox.information(self, "Remote", "Not connected.")
            return None
        self.win.busy = True
        try:
            r = getattr(dev, fn)(*args)
            return True if r is None else r
        except RuntimeError as e:
            self.live.setChecked(False)
            msg = str(e)
            if "unknown command" in msg:
                msg = "This needs File Server 1.1 or newer on the device (update it in App Store)."
            QMessageBox.warning(self, "Remote", msg)
        except (OSError, ConnectionError):
            self.live.setChecked(False)
            self.win.reconnect()
        finally:
            self.win.busy = False
        return None

    def _tab_changed(self, i):
        w = self.tabs.widget(i)
        if w is self.programs_tab and self.procs.topLevelItemCount() == 0:
            self.refresh_programs()
        elif w is self.registry_tab and self.reg_list.topLevelItemCount() == 0:
            self.load_key()
        elif w is self.info_tab:
            self.refresh_info()

    def done(self, r):
        self.live.setChecked(False)
        super().done(r)

    # ------------------------------------------------ screen

    def _screen_tab(self):
        w = QWidget()
        self.screen = ScreenLabel(self.tap)
        self.screen.setStyleSheet("background: #202020; color: #aaa;")

        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_screen)
        self.live = QCheckBox("Live")
        self.live.toggled.connect(lambda on: on and self._live_tick())
        save = QPushButton("Save…")
        save.clicked.connect(self.save_screen)

        top = QHBoxLayout()
        top.addWidget(refresh)
        top.addWidget(self.live)
        top.addWidget(save)
        top.addStretch(1)
        self.screen_info = QLabel("")
        self.screen_info.setStyleSheet("color: gray;")
        top.addWidget(self.screen_info)

        keys = QHBoxLayout()
        for label, name in (("◀ Soft", "softleft"), ("Soft ▶", "softright"), ("Start", "start"),
                            ("Esc", "esc"), ("⌫", "back"), ("Tab", "tab"), ("←", "left"),
                            ("↑", "up"), ("↓", "down"), ("→", "right"), ("Enter", "enter")):
            b = QPushButton(label)
            b.setMaximumWidth(64)
            b.clicked.connect(lambda _=False, n=name: self.press(n))
            keys.addWidget(b)

        self.type_edit = QLineEdit()
        self.type_edit.setPlaceholderText("Type text here and press Enter to send it to the device")
        self.type_edit.returnPressed.connect(self.send_text)

        layout = QVBoxLayout(w)
        layout.addLayout(top)
        layout.addWidget(self.screen, 1)
        layout.addLayout(keys)
        layout.addWidget(self.type_edit)
        hint = QLabel("Click the picture to tap the device.")
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)
        return w

    def refresh_screen(self):
        r = self.call("shot")
        if r is None:
            return False
        width, height, pixels = r
        img = QImage(pixels, width, height, width * 2, QImage.Format_RGB16).copy()
        self.screen.set_image(img)
        self.screen_info.setText(f"{width}×{height}")
        return True

    def _live_tick(self):
        if not self.live.isChecked() or not self.isVisible():
            return
        if self.win.busy:          # a file transfer is running
            self.live_timer.start(1000)
            return
        if self.refresh_screen() and self.live.isChecked():
            self.live_timer.start(250)

    def _after_input(self):
        # Show the result of a tap or key press soon, without waiting for Live.
        if not self.live.isChecked():
            QTimer.singleShot(400, self.refresh_screen)

    def tap(self, x, y):
        if self.call("tap", x, y) is not None:
            self._after_input()

    def press(self, name):
        if self.call("key", KEYS[name]) is not None:
            self._after_input()

    def send_text(self):
        t = self.type_edit.text()
        if not t:
            return
        if self.call("text", t) is not None:
            self.type_edit.clear()
            self._after_input()

    def save_screen(self):
        if self.screen.image is None:
            return
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, "Save screenshot", "mc55-screen.png",
                                              "Images (*.png *.bmp *.jpg)")
        if path and not self.screen.image.save(path):
            QMessageBox.warning(self, "Save", f"Couldn't save {path}")

    # ------------------------------------------------ programs

    def _programs_tab(self, st):
        w = QWidget()
        self.programs_tab = w
        self.procs = QTreeWidget()
        self.procs.setHeaderLabels(["Program", "Process ID", "Threads"])
        self.procs.setRootIsDecorated(False)
        self.procs.setSortingEnabled(True)
        self.procs.sortByColumn(0, Qt.AscendingOrder)
        self.procs.header().setSectionResizeMode(0, QHeaderView.Stretch)

        refresh = QPushButton(st.standardIcon(QStyle.SP_BrowserReload), "Refresh")
        refresh.clicked.connect(self.refresh_programs)
        kill = QPushButton(st.standardIcon(QStyle.SP_DialogCancelButton), "End program")
        kill.clicked.connect(self.kill_program)
        run = QPushButton(st.standardIcon(QStyle.SP_MediaPlay), "Run…")
        run.clicked.connect(self.run_program)

        bar = QHBoxLayout()
        for b in (refresh, kill, run):
            bar.addWidget(b)
        bar.addStretch(1)
        layout = QVBoxLayout(w)
        layout.addLayout(bar)
        layout.addWidget(self.procs)
        return w

    def refresh_programs(self):
        procs = self.call("ps")
        if procs is None:
            return
        self.procs.setSortingEnabled(False)
        self.procs.clear()
        for pid, threads, exe in procs:
            it = QTreeWidgetItem([exe, f"{pid:#010x}", str(threads)])
            it.setData(0, Qt.UserRole, pid)
            it.setTextAlignment(2, Qt.AlignRight)
            self.procs.addTopLevelItem(it)
        self.procs.setSortingEnabled(True)

    def kill_program(self):
        it = self.procs.currentItem()
        if it is None:
            return
        name = it.text(0)
        extra = ""
        if name.lower() in ("nk.exe", "filesys.exe", "device.exe", "gwes.exe", "services.exe",
                            "shell32.exe", "connmgr.exe"):
            extra = "\n\nThis is part of Windows Mobile: ending it will probably freeze or reset the device."
        elif name.lower() == "fileserver.exe":
            extra = "\n\nThis is File Server itself: you'll be disconnected."
        if QMessageBox.question(self, "End program", f"End {name}?{extra}") != QMessageBox.Yes:
            return
        if self.call("kill", it.data(0, Qt.UserRole)) is not None:
            QTimer.singleShot(300, self.refresh_programs)

    def run_program(self):
        cmd, ok = QInputDialog.getText(
            self, "Run", "Program or document on the device, optionally followed by a tab and arguments\n"
                         "(e.g. \\Windows\\iexplore.exe   or   \\Program Files\\BookScout\\BookScannerApp.exe):",
            text=r"\Windows\iexplore.exe")
        if not ok or not cmd.strip():
            return
        path, _, args = cmd.strip().partition("\t")
        if self.call("run", path.replace("/", "\\"), args) is not None:
            QTimer.singleShot(800, self.refresh_programs)

    # ------------------------------------------------ registry

    def _registry_tab(self, st):
        w = QWidget()
        self.registry_tab = w
        self.icon_key = st.standardIcon(QStyle.SP_DirIcon)
        self.icon_value = st.standardIcon(QStyle.SP_FileIcon)

        self.reg_path = QLineEdit(self.win.settings.value("regpath", "HKLM\\Software"))
        self.reg_path.returnPressed.connect(self.load_key)
        go = QPushButton("Go")
        go.clicked.connect(self.load_key)
        up = QPushButton(st.standardIcon(QStyle.SP_FileDialogToParent), "Up")
        up.clicked.connect(self.key_up)

        path_bar = QHBoxLayout()
        path_bar.addWidget(up)
        path_bar.addWidget(self.reg_path, 1)
        path_bar.addWidget(go)
        for hive in ("HKLM", "HKCU", "HKCR"):
            b = QPushButton(hive)
            b.setMaximumWidth(56)
            b.clicked.connect(lambda _=False, h=hive: self.goto_key(h))
            path_bar.addWidget(b)

        self.reg_list = QTreeWidget()
        self.reg_list.setHeaderLabels(["Name", "Type", "Data"])
        self.reg_list.setRootIsDecorated(False)
        self.reg_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.reg_list.header().setSectionResizeMode(2, QHeaderView.Stretch)
        self.reg_list.setColumnWidth(0, 220)
        self.reg_list.itemDoubleClicked.connect(self.reg_open)

        new_val = QPushButton("New value…")
        new_val.clicked.connect(self.reg_new_value)
        edit = QPushButton("Edit…")
        edit.clicked.connect(lambda: self.reg_open(self.reg_list.currentItem()))
        delete = QPushButton(st.standardIcon(QStyle.SP_TrashIcon), "Delete")
        delete.clicked.connect(self.reg_delete)

        bar = QHBoxLayout()
        for b in (new_val, edit, delete):
            bar.addWidget(b)
        bar.addStretch(1)
        note = QLabel("Changes are saved on the device right away. Some settings only take effect after a reset.")
        note.setStyleSheet("color: gray;")
        note.setWordWrap(True)

        layout = QVBoxLayout(w)
        layout.addLayout(path_bar)
        layout.addWidget(self.reg_list, 1)
        layout.addLayout(bar)
        layout.addWidget(note)
        return w

    def current_key(self):
        return self.reg_path.text().strip().replace("/", "\\").strip("\\")

    def goto_key(self, key):
        self.reg_path.setText(key)
        self.load_key()

    def key_up(self):
        key = self.current_key()
        if "\\" in key:
            self.goto_key(key.rsplit("\\", 1)[0])

    def load_key(self):
        key = self.current_key()
        r = self.call("reg_list", key)
        if r is None:
            return
        self.win.settings.setValue("regpath", key)
        keys, values = r
        self.reg_list.clear()
        for k in keys:
            it = QTreeWidgetItem([k, "key", ""])
            it.setIcon(0, self.icon_key)
            it.setData(0, Qt.UserRole, ("key", k, None))
            self.reg_list.addTopLevelItem(it)
        for kind, name, value in values:
            it = QTreeWidgetItem([name or "(Default)", kind, self._show(kind, value)])
            it.setIcon(0, self.icon_value)
            it.setData(0, Qt.UserRole, (kind, name, value))
            self.reg_list.addTopLevelItem(it)

    @staticmethod
    def _show(kind, value):
        if kind == "dword":
            return f"{value:#010x} ({value})"
        if kind == "multi":
            return " ; ".join(value)
        if kind == "binary":
            return value.hex(" ")
        return str(value)

    @staticmethod
    def _edit_text(kind, value):
        if kind == "multi":
            return ";".join(value)
        if kind == "binary":
            return value.hex(" ")
        return str(value)

    def _ask_value(self, title, name, kind, current):
        hint = {"sz": "Text:", "dword": "Number (decimal, or 0x… for hex):",
                "multi": "Items, separated by ;", "binary": "Hex bytes (e.g. 01 00 ff):"}[kind]
        text, ok = QInputDialog.getText(self, title, f"{name or '(Default)'}\n{hint}", text=current)
        if not ok:
            return None
        if kind == "dword":
            try:
                n = int(text.strip(), 0)
            except ValueError:
                QMessageBox.warning(self, title, "That isn't a number.")
                return None
            return str(n & 0xFFFFFFFF)
        if kind == "multi":
            return text.split(";") if text else []
        if kind == "binary":
            try:
                return bytes.fromhex(text.replace(",", " "))
            except ValueError:
                QMessageBox.warning(self, title, "That isn't hex.")
                return None
        return text

    def reg_open(self, it):
        if it is None:
            return
        kind, name, value = it.data(0, Qt.UserRole)
        if kind == "key":
            self.goto_key(self.current_key() + "\\" + name)
            return
        if kind not in REG_TYPES:
            QMessageBox.information(self, "Edit", f"Editing {kind} values isn't supported.")
            return
        new = self._ask_value("Edit value", name, kind, self._edit_text(kind, value))
        if new is None:
            return
        if self.call("reg_set", self.current_key(), name, kind, new) is not None:
            self.load_key()

    def reg_new_value(self):
        name, ok = QInputDialog.getText(self, "New value", "Name (leave empty for the default value):")
        if not ok:
            return
        kind, ok = QInputDialog.getItem(self, "New value", "Type:", REG_TYPES, 1, False)
        if not ok:
            return
        new = self._ask_value("New value", name, kind, "")
        if new is None:
            return
        if self.call("reg_set", self.current_key(), name, kind, new) is not None:
            self.load_key()

    def reg_delete(self):
        it = self.reg_list.currentItem()
        if it is None:
            return
        kind, name, _ = it.data(0, Qt.UserRole)
        key = self.current_key()
        if kind == "key":
            q = f"Delete the key {key}\\{name} and everything under it?\n\nThis can't be undone."
        else:
            q = f"Delete the value {name or '(Default)'} from {key}?"
        if QMessageBox.question(self, "Delete", q) != QMessageBox.Yes:
            return
        if kind == "key":
            r = self.call("reg_delete_key", key + "\\" + name)
        else:
            r = self.call("reg_delete", key, name)
        if r is not None:
            self.load_key()

    # ------------------------------------------------ device info

    def _info_tab(self):
        w = QWidget()
        self.info_tab = w
        self.info_text = QPlainTextEdit()
        self.info_text.setReadOnly(True)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_info)

        led_bar = QHBoxLayout()
        led_bar.addWidget(QLabel("Test LED:"))
        self.led_num = QLineEdit("0")
        self.led_num.setMaximumWidth(40)
        led_bar.addWidget(self.led_num)
        for label, state in (("Off", 0), ("On", 1), ("Blink", 2)):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, s=state: self.set_led(s))
            led_bar.addWidget(b)
        led_bar.addStretch(1)

        layout = QVBoxLayout(w)
        layout.addWidget(refresh, 0, Qt.AlignLeft)
        layout.addWidget(self.info_text, 1)
        layout.addLayout(led_bar)
        hint = QLabel("Use Test LED to find which number is which light (and the vibrator, on "
                      "devices that have one) for Book Scout's led= setting.")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return w

    def refresh_info(self):
        lines = self.call("info")
        if lines is not None:
            self.info_text.setPlainText("\n".join(lines))

    def set_led(self, state):
        try:
            n = int(self.led_num.text())
        except ValueError:
            return
        self.call("led", n, state)
