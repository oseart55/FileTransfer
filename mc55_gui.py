#!/usr/bin/env python3
"""MC55 File Manager - drag-and-drop GUI for MC55FileServer.

Requires:  pip install PySide6
Keep mc55.py in the same folder as this file.

- Left: device folder tree.  Right: contents of the selected folder.
- Drag files/folders from your desktop or file manager onto the file list
  (or onto a folder) to copy them to the device.
- Drag files/folders from the file list out to your desktop to copy them off.
- Remote… shows the device's screen (click to tap), running programs,
  registry and status (needs File Server 1.1+ on the device).
"""
import os
import shutil
import sys
import tempfile

from PySide6.QtCore import QEventLoop, QMimeData, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDrag, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar,
    QProgressDialog, QPushButton, QSplitter, QStyle, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from mc55 import PORT, Device, KeyRejected
from mc55_remote import RemoteWindow

PATH_ROLE = Qt.UserRole
KIND_ROLE = Qt.UserRole + 1
SIZE_ROLE = Qt.UserRole + 2
LOADED_ROLE = Qt.UserRole + 3


class Cancelled(Exception):
    pass


def dev_join(parent, name):
    return parent.rstrip("\\") + "\\" + name


def dev_parent(path):
    path = path.rstrip("\\")
    if not path:
        return "\\"
    parent = path.rsplit("\\", 1)[0]
    return parent or "\\"


def dev_name(path):
    return path.rstrip("\\").rsplit("\\", 1)[-1]


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


# ---------------------------------------------------------------- widgets

class DropTree(QTreeWidget):
    """A QTreeWidget that accepts files dropped from outside the app."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)

    def _external_paths(self, event):
        if event.source() is not None:  # a drag that started inside this app
            return None
        md = event.mimeData()
        if not md.hasUrls():
            return None
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        return paths or None

    def dragEnterEvent(self, e):
        if self.win.dev and self._external_paths(e):
            e.setDropAction(Qt.CopyAction)
            e.accept()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        self.dragEnterEvent(e)

    def dropEvent(self, e):
        paths = self._external_paths(e)
        if not paths or not self.win.dev:
            e.ignore()
            return
        target = self.drop_folder(e.position().toPoint())
        e.setDropAction(Qt.CopyAction)
        e.accept()
        # Return from the drop first so the source app (Explorer/Finder) isn't left hanging.
        QTimer.singleShot(0, lambda: self.win.upload(paths, target))

    def drop_folder(self, pos):
        raise NotImplementedError


class FolderTree(DropTree):
    def __init__(self, win):
        super().__init__(win)
        self.setHeaderHidden(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)

    def drop_folder(self, pos):
        item = self.itemAt(pos)
        return item.data(0, PATH_ROLE) if item else self.win.current_path


class FileList(DropTree):
    def __init__(self, win):
        super().__init__(win)
        self.setColumnCount(2)
        self.setHeaderLabels(["Name", "Size"])
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.header().setStretchLastSection(False)

    def drop_folder(self, pos):
        item = self.itemAt(pos)
        if item and item.data(0, KIND_ROLE) == "D":
            return item.data(0, PATH_ROLE)
        return self.win.current_path

    def startDrag(self, supported_actions):
        items = self.selectedItems()
        if not items or not self.win.dev:
            return
        local_paths = self.win.download_to_temp(items)
        if not local_paths:
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p) for p in local_paths])
        drag = QDrag(self)
        drag.setMimeData(md)
        drag.exec(Qt.CopyAction)


# ---------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MC55 File Manager")
        self.resize(900, 560)

        self.dev = None
        self.host = ""
        self.pin = ""
        self.current_path = "\\"
        self.temp_dirs = []
        self.settings = QSettings("MC55Tools", "FileManager")

        st = self.style()
        self.icon_dir = st.standardIcon(QStyle.SP_DirIcon)
        self.icon_file = st.standardIcon(QStyle.SP_FileIcon)
        self.icon_drive = st.standardIcon(QStyle.SP_DriveHDIcon)

        # --- connection bar
        self.host_edit = QLineEdit(self.settings.value("host", ""))
        self.host_edit.setPlaceholderText("Device IP (e.g. 192.168.1.50)")
        self.pin_edit = QLineEdit()
        self.pin_edit.setPlaceholderText("PIN")
        self.pin_edit.setMaximumWidth(80)
        self.pin_edit.returnPressed.connect(self.toggle_connection)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self.toggle_connection)

        conn_bar = QHBoxLayout()
        conn_bar.addWidget(QLabel("Device:"))
        conn_bar.addWidget(self.host_edit, 1)
        conn_bar.addWidget(QLabel("PIN:"))
        conn_bar.addWidget(self.pin_edit)
        conn_bar.addWidget(self.connect_btn)

        # --- action bar
        def btn(text, icon, slot):
            b = QPushButton(st.standardIcon(icon), text)
            b.clicked.connect(slot)
            return b

        self.up_btn = btn("Up", QStyle.SP_FileDialogToParent, self.go_up)
        self.refresh_btn = btn("Refresh", QStyle.SP_BrowserReload, self.refresh)
        self.upload_btn = btn("Upload…", QStyle.SP_ArrowUp, self.upload_dialog)
        self.download_btn = btn("Download…", QStyle.SP_ArrowDown, self.download_dialog)
        self.mkdir_btn = btn("New Folder", QStyle.SP_FileDialogNewFolder, self.new_folder)
        self.delete_btn = btn("Delete", QStyle.SP_TrashIcon, self.delete_selected)
        self.remote_btn = btn("Remote…", QStyle.SP_ComputerIcon, self.open_remote)
        self.remote_win = None
        self.path_label = QLabel("")
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        action_bar = QHBoxLayout()
        for b in (self.up_btn, self.refresh_btn, self.upload_btn,
                  self.download_btn, self.mkdir_btn, self.delete_btn, self.remote_btn):
            action_bar.addWidget(b)
        action_bar.addSpacing(12)
        action_bar.addWidget(self.path_label, 1)

        # --- tree + list
        self.tree = FolderTree(self)
        self.tree.itemExpanded.connect(self.on_tree_expanded)
        self.tree.currentItemChanged.connect(self.on_tree_selected)

        self.files = FileList(self)
        self.files.itemDoubleClicked.connect(self.on_file_double_clicked)
        self.files.itemSelectionChanged.connect(self.update_buttons)
        QShortcut(QKeySequence.Delete, self.files, self.delete_selected)
        QShortcut(QKeySequence.Refresh, self, self.refresh)

        splitter = QSplitter()
        splitter.addWidget(self.tree)
        splitter.addWidget(self.files)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 640])

        hint = QLabel("Tip: drag files onto the list (or a folder) to copy them to the device; "
                      "drag files out of the list to copy them to your computer.")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addLayout(conn_bar)
        layout.addLayout(action_bar)
        layout.addWidget(splitter, 1)
        layout.addWidget(hint)
        self.setCentralWidget(central)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setMaximumWidth(220)
        self.progress_bar.hide()
        self.statusBar().addPermanentWidget(self.progress_bar)

        self.busy = False  # True while a transfer is streaming
        self.keepalive = QTimer(self)
        self.keepalive.setInterval(60_000)
        self.keepalive.timeout.connect(self.send_keepalive)

        self.set_connected(False)

    # ------------------------------------------------ connection

    def send_keepalive(self):
        """Ping the device so it doesn't drop an idle connection (it times out after 5 min)."""
        if not self.dev or self.busy:
            return
        try:
            self.dev.ping()
        except RuntimeError:
            pass  # older device app without PING; the connection is still alive
        except (OSError, ConnectionError):
            self.reconnect()

    def toggle_connection(self):
        if self.dev:
            self.disconnect_device()
            return
        host = self.host_edit.text().strip()
        pin = self.pin_edit.text().strip()
        if not host or not pin:
            QMessageBox.information(self, "Connect", "Enter the IP address and PIN shown on the device.")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.dev = Device(host, pin, PORT, confirm=self.confirm_key)
        except KeyRejected as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Connect", f"Not connected to {host}:\n{e}")
            return
        except (OSError, RuntimeError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Connect", f"Could not connect to {host}:\n{e}")
            return
        QApplication.restoreOverrideCursor()
        self.host, self.pin = host, pin
        self.settings.setValue("host", host)
        self.set_connected(True)
        self.statusBar().showMessage(f"Connected to {host}", 4000)
        self.populate_root()

    def confirm_key(self, host, short, full, old_short):
        """Asked the first time the PC meets a device key (see mc55.check_key)."""
        busy = QApplication.overrideCursor() is not None
        if busy:
            QApplication.restoreOverrideCursor()
        try:
            box = QMessageBox(self)
            box.setWindowTitle("Device key")
            if old_short:
                box.setIcon(QMessageBox.Warning)
                box.setText(f"The key of {host} has changed.\n\n"
                            f"Remembered:  {old_short}\nNow:  {short}\n\n"
                            "That's expected only if File Server was reinstalled on the device. "
                            "Otherwise something on the network may be pretending to be it; don't connect.")
                yes = box.addButton("Trust the new key", QMessageBox.AcceptRole)
            else:
                box.setIcon(QMessageBox.Question)
                box.setText(f"First connection to {host}.\n\nDevice key:  {short}\n\n"
                            "Does this match the Key: line on the device screen?")
                yes = box.addButton("It matches", QMessageBox.AcceptRole)
            box.setInformativeText(f"SHA-256: {full}")
            no = box.addButton("Cancel", QMessageBox.RejectRole)
            box.setDefaultButton(no)
            box.exec()
            return box.clickedButton() is yes
        finally:
            if busy:
                QApplication.setOverrideCursor(Qt.WaitCursor)

    def disconnect_device(self):
        if self.dev:
            try:
                self.dev.close()
            except OSError:
                pass
        self.dev = None
        self.tree.clear()
        self.files.clear()
        self.set_connected(False)

    def reconnect(self):
        """Re-open the connection after an error or a cancelled transfer."""
        if self.dev:
            self.dev.abort()
        try:
            self.dev = Device(self.host, self.pin, PORT, confirm=self.confirm_key)
            return True
        except (OSError, RuntimeError) as e:
            self.dev = None
            self.tree.clear()
            self.files.clear()
            self.set_connected(False)
            QMessageBox.warning(self, "Connection lost", f"Lost connection to the device:\n{e}")
            return False

    def set_connected(self, on):
        self.connect_btn.setText("Disconnect" if on else "Connect")
        self.host_edit.setEnabled(not on)
        self.pin_edit.setEnabled(not on)
        for b in (self.up_btn, self.refresh_btn, self.upload_btn, self.mkdir_btn, self.remote_btn):
            b.setEnabled(on)
        if not on and getattr(self, "remote_win", None):
            self.remote_win.close()
        self.path_label.setText(self.current_path if on else "Not connected")
        if on:
            self.keepalive.start()
        else:
            self.keepalive.stop()
        self.update_buttons()

    def update_buttons(self):
        has_sel = bool(self.dev) and bool(self.files.selectedItems())
        self.download_btn.setEnabled(has_sel)
        self.delete_btn.setEnabled(has_sel)

    def safe_ls(self, path):
        try:
            return self.dev.ls(path)
        except RuntimeError as e:
            QMessageBox.warning(self, "Error", f"Couldn't open {path}:\n{e}")
        except (OSError, ConnectionError):
            if self.reconnect():
                try:
                    return self.dev.ls(path)
                except (OSError, RuntimeError, ConnectionError) as e:
                    QMessageBox.warning(self, "Error", str(e))
        return None

    # ------------------------------------------------ tree

    def populate_root(self):
        self.tree.clear()
        root = QTreeWidgetItem(["Device"])
        root.setIcon(0, self.icon_drive)
        root.setData(0, PATH_ROLE, "\\")
        root.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        self.tree.addTopLevelItem(root)
        self.load_children(root)
        root.setExpanded(True)
        self.tree.setCurrentItem(root)

    def load_children(self, item):
        entries = self.safe_ls(item.data(0, PATH_ROLE))
        if entries is None:
            return
        item.takeChildren()
        dirs = sorted((n for k, _, n in entries if k == "D"), key=str.lower)
        for name in dirs:
            child = QTreeWidgetItem([name])
            child.setIcon(0, self.icon_dir)
            child.setData(0, PATH_ROLE, dev_join(item.data(0, PATH_ROLE), name))
            child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            item.addChild(child)
        item.setData(0, LOADED_ROLE, True)
        item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)

    def on_tree_expanded(self, item):
        if not item.data(0, LOADED_ROLE):
            self.load_children(item)

    def on_tree_selected(self, item, _prev):
        if item and self.dev:
            self.show_folder(item.data(0, PATH_ROLE))

    def find_tree_item(self, path, load=False):
        item = self.tree.topLevelItem(0)
        if item is None:
            return None
        for part in [p for p in path.split("\\") if p]:
            if load and not item.data(0, LOADED_ROLE):
                self.load_children(item)
            match = None
            for i in range(item.childCount()):
                if item.child(i).text(0).lower() == part.lower():
                    match = item.child(i)
                    break
            if match is None:
                return item if load else None
            if load:
                item.setExpanded(True)
            item = match
        return item

    def navigate(self, path):
        item = self.find_tree_item(path, load=True)
        if item is None:
            return
        if self.tree.currentItem() is item:
            self.show_folder(path)
        else:
            self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)

    def invalidate_tree(self, path):
        """Reload the subfolders of `path` in the tree (after uploads/mkdir/delete)."""
        item = self.find_tree_item(path)
        if item is None:
            return
        if item.isExpanded() or item is self.tree.currentItem():
            self.load_children(item)
        else:
            item.takeChildren()
            item.setData(0, LOADED_ROLE, False)
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

    # ------------------------------------------------ file list

    def show_folder(self, path):
        entries = self.safe_ls(path)
        if entries is None:
            return
        self.current_path = path
        self.path_label.setText(path)
        self.files.clear()
        dirs = sorted((e for e in entries if e[0] == "D"), key=lambda e: e[2].lower())
        files = sorted((e for e in entries if e[0] == "F"), key=lambda e: e[2].lower())
        for kind, size, name in dirs + files:
            it = QTreeWidgetItem([name, "" if kind == "D" else human(size)])
            it.setIcon(0, self.icon_dir if kind == "D" else self.icon_file)
            it.setData(0, PATH_ROLE, dev_join(path, name))
            it.setData(0, KIND_ROLE, kind)
            it.setData(0, SIZE_ROLE, size)
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.files.addTopLevelItem(it)
        self.update_buttons()
        self.statusBar().showMessage(f"{len(dirs)} folders, {len(files)} files", 3000)

    def on_file_double_clicked(self, item, _col):
        if item.data(0, KIND_ROLE) == "D":
            self.navigate(item.data(0, PATH_ROLE))

    def go_up(self):
        if self.dev and self.current_path != "\\":
            self.navigate(dev_parent(self.current_path))

    def refresh(self):
        if not self.dev:
            return
        self.invalidate_tree(self.current_path)
        self.show_folder(self.current_path)

    def after_change(self, folder):
        self.invalidate_tree(folder)
        if folder.rstrip("\\").lower() == self.current_path.rstrip("\\").lower():
            self.show_folder(self.current_path)

    def selected_entries(self):
        return [(it.data(0, PATH_ROLE), it.data(0, KIND_ROLE), it.data(0, SIZE_ROLE) or 0)
                for it in self.files.selectedItems()]

    # ------------------------------------------------ transfers

    def execute(self, ops, total, title, modal=True):
        """Run a list of operations with a progress display.

        ops: ('put', local, remote, size) | ('mkdir', remote) |
             ('get', remote, local, size) | ('lmkdir', local)
        Returns True on success.
        """
        dlg = None
        if modal:
            dlg = QProgressDialog(title, "Cancel", 0, 1000, self)
            dlg.setWindowTitle(title)
            dlg.setWindowModality(Qt.WindowModal)
            dlg.setMinimumDuration(400)
            dlg.setAutoClose(False)
            dlg.setAutoReset(False)
            dlg.setValue(0)
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.show()

        state = {"before": 0}

        def make_cb(name):
            def cb(done, _size):
                frac = (state["before"] + done) / total if total else 1.0
                if dlg:
                    dlg.setLabelText(f"{title}\n{name}")
                    dlg.setValue(int(frac * 1000))
                    QApplication.processEvents()
                    if dlg.wasCanceled():
                        raise Cancelled()
                else:
                    self.progress_bar.setValue(int(frac * 1000))
                    self.statusBar().showMessage(f"{title}: {name}")
                    # Don't process mouse events: the user is mid-drag.
                    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
            return cb

        ok = False
        self.busy = True
        try:
            for op in ops:
                kind = op[0]
                if kind == "put":
                    _, local, remote, size = op
                    self.dev.put(local, remote, make_cb(os.path.basename(local)))
                    state["before"] += size
                elif kind == "get":
                    _, remote, local, size = op
                    self.dev.get(remote, local, make_cb(dev_name(remote)))
                    state["before"] += size
                elif kind == "mkdir":
                    self.dev.command(f"MKDIR {op[1]}")
                elif kind == "lmkdir":
                    os.makedirs(op[1], exist_ok=True)
                if dlg and dlg.wasCanceled():
                    raise Cancelled()
            ok = True
        except Cancelled:
            self.statusBar().showMessage("Cancelled", 4000)
            self.reconnect()  # the stream is mid-transfer, so start a fresh connection
        except RuntimeError as e:  # device reported an error; connection is still fine
            QMessageBox.warning(self, title, f"The device reported an error:\n{e}")
        except (OSError, ConnectionError) as e:
            QMessageBox.warning(self, title, f"Transfer failed:\n{e}")
            self.reconnect()
        finally:
            self.busy = False
            if dlg:
                dlg.close()
                dlg.deleteLater()
            self.progress_bar.hide()
        if ok:
            self.statusBar().showMessage(f"{title}: done", 4000)
        return ok

    # --- upload

    def plan_upload(self, paths, target):
        ops, total, names = [], 0, []
        for p in paths:
            p = os.path.normpath(p)
            name = os.path.basename(p)
            remote = dev_join(target, name)
            if os.path.isdir(p):
                names.append(name)
                ops.append(("mkdir", remote))
                for root, dirs, files in os.walk(p):
                    rel = os.path.relpath(root, p)
                    rroot = remote if rel == "." else dev_join(remote, rel.replace(os.sep, "\\"))
                    for d in dirs:
                        ops.append(("mkdir", dev_join(rroot, d)))
                    for f in files:
                        lp = os.path.join(root, f)
                        size = os.path.getsize(lp)
                        ops.append(("put", lp, dev_join(rroot, f), size))
                        total += size
            elif os.path.isfile(p):
                names.append(name)
                size = os.path.getsize(p)
                ops.append(("put", p, remote, size))
                total += size
        return ops, total, names

    def upload(self, paths, target=None):
        if not self.dev:
            return
        target = target or self.current_path
        try:
            ops, total, names = self.plan_upload(paths, target)
        except OSError as e:
            QMessageBox.warning(self, "Upload", str(e))
            return
        if not ops:
            return

        existing = self.safe_ls(target)
        if existing is None:
            return
        existing_names = {n.lower() for _, _, n in existing}
        clashes = [n for n in names if n.lower() in existing_names]
        if clashes:
            shown = "\n".join(clashes[:10]) + ("\n…" if len(clashes) > 10 else "")
            if QMessageBox.question(
                    self, "Replace files?",
                    f"These already exist in {target} and will be replaced:\n\n{shown}"
            ) != QMessageBox.Yes:
                return

        self.execute(ops, total, f"Copying to {target}")
        if self.dev:
            self.after_change(target)

    def upload_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose files to copy to the device")
        if paths:
            self.upload(paths, self.current_path)

    # --- download

    def plan_download(self, entries, dest_dir):
        ops, total, tops = [], 0, []

        def add(remote, kind, size, local):
            nonlocal total
            if kind == "D":
                ops.append(("lmkdir", local))
                for k, s, n in self.dev.ls(remote):
                    add(dev_join(remote, n), k, s, os.path.join(local, n))
            else:
                ops.append(("get", remote, local, size))
                total += size

        for remote, kind, size in entries:
            local = os.path.join(dest_dir, dev_name(remote))
            tops.append(local)
            add(remote, kind, size, local)
        return ops, total, tops

    def download_dialog(self):
        entries = self.selected_entries()
        if not entries:
            return
        dest = QFileDialog.getExistingDirectory(
            self, "Copy to folder", self.settings.value("download_dir", os.path.expanduser("~")))
        if not dest:
            return
        self.settings.setValue("download_dir", dest)

        clashes = [dev_name(r) for r, _, _ in entries if os.path.exists(os.path.join(dest, dev_name(r)))]
        if clashes:
            shown = "\n".join(clashes[:10]) + ("\n…" if len(clashes) > 10 else "")
            if QMessageBox.question(
                    self, "Replace files?",
                    f"These already exist in {dest} and will be replaced:\n\n{shown}"
            ) != QMessageBox.Yes:
                return
        try:
            ops, total, _ = self.plan_download(entries, dest)
        except (OSError, RuntimeError, ConnectionError) as e:
            QMessageBox.warning(self, "Download", str(e))
            return
        self.execute(ops, total, f"Copying to {dest}")

    def download_to_temp(self, items):
        """Used when dragging out: fetch the files into a temp folder, return their paths."""
        entries = [(it.data(0, PATH_ROLE), it.data(0, KIND_ROLE), it.data(0, SIZE_ROLE) or 0)
                   for it in items]
        dest = tempfile.mkdtemp(prefix="mc55_")
        self.temp_dirs.append(dest)
        try:
            ops, total, tops = self.plan_download(entries, dest)
        except (OSError, RuntimeError, ConnectionError) as e:
            QMessageBox.warning(self, "Copy", str(e))
            return None
        if not self.execute(ops, total, "Fetching from device", modal=False):
            return None
        return tops

    # --- folder / delete

    def new_folder(self):
        if not self.dev:
            return
        name, ok = QInputDialog.getText(self, "New Folder", f"Folder name in {self.current_path}:")
        name = name.strip()
        if not ok or not name:
            return
        try:
            self.dev.command(f"MKDIR {dev_join(self.current_path, name)}")
        except RuntimeError as e:
            QMessageBox.warning(self, "New Folder", str(e))
        except (OSError, ConnectionError) as e:
            QMessageBox.warning(self, "New Folder", str(e))
            self.reconnect()
        if self.dev:
            self.after_change(self.current_path)

    def delete_remote(self, path, kind):
        if kind == "D":
            for k, _, n in self.dev.ls(path):
                self.delete_remote(dev_join(path, n), k)
        self.dev.command(f"DEL {path}")

    def delete_selected(self):
        entries = self.selected_entries()
        if not self.dev or not entries:
            return
        names = "\n".join(dev_name(r) + ("  (folder and everything in it)" if k == "D" else "")
                          for r, k, _ in entries[:10])
        if len(entries) > 10:
            names += "\n…"
        if QMessageBox.question(self, "Delete from device",
                                f"Permanently delete from the device?\n\n{names}") != QMessageBox.Yes:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for remote, kind, _ in entries:
                self.delete_remote(remote, kind)
        except RuntimeError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Delete", f"Couldn't delete:\n{e}")
        except (OSError, ConnectionError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Delete", str(e))
            self.reconnect()
        else:
            QApplication.restoreOverrideCursor()
        if self.dev:
            self.after_change(self.current_path)

    # ------------------------------------------------ remote

    def open_remote(self):
        if not self.dev:
            return
        if self.remote_win is None:
            self.remote_win = RemoteWindow(self)
        self.remote_win.show()
        self.remote_win.raise_()
        self.remote_win.activateWindow()
        if self.remote_win.screen.image is None:
            self.remote_win.refresh_screen()

    # ------------------------------------------------ shutdown

    def closeEvent(self, event):
        if self.dev:
            try:
                self.dev.close()
            except OSError:
                pass
        for d in self.temp_dirs:
            shutil.rmtree(d, ignore_errors=True)
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("MC55 File Manager")
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
