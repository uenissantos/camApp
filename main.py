#!/usr/bin/env python3
"""Cameras: grade de 1 a 10 cameras ao vivo, com gravacao, movimento e PTZ.

Base: YooFree (GPL-3.0). As cameras ficam salvas (senha no cofre do sistema):
configurou uma vez, nas proximas o app abre e conecta sozinho.
"""

import logging
import math
import os
import sys

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QGridLayout, QInputDialog, QLabel, QMainWindow, QMessageBox,
    QPlainTextEdit, QToolBar, QWidget,
)

from app.add_dialog import AddCameraDialog
from app.diag_dialog import DiagnosticDialog
from app.paths import config_dir, records_dir
from app.probe import ScanThread, match_moved
from app.store import MAX_CAMERAS, CameraStore
from app.tile import CameraTile

log = logging.getLogger("cameras")

START_STAGGER_MS = 350      # abre as cameras em sequencia, nao todas de uma vez
RELINK_AFTER_MS = 25_000    # se alguma nao conectar, procura se o IP mudou


class QtLogHandler(QObject, logging.Handler):
    line = Signal(str)

    def __init__(self):
        QObject.__init__(self)
        logging.Handler.__init__(self)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.line.emit(self.format(record))
        except RuntimeError:
            pass


def grid_columns(n):
    """1 -> 1x1, 2 -> 2x1, 3-4 -> 2x2, 5-6 -> 3x2, 7-9 -> 3x3, 10 -> 4x3."""
    return max(1, math.ceil(math.sqrt(n)))


class MainWindow(QMainWindow):
    def __init__(self, store=None, records=None, auto_open_dialog=True):
        super().__init__()
        self.setWindowTitle("Câmeras")
        self.resize(1280, 760)
        self.store = store or CameraStore()
        self.records = records or records_dir()
        self.tiles = []
        self._focus = None
        self._scan = None

        # grade
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(4, 4, 4, 4)
        self.grid.setSpacing(4)
        self.empty = QLabel("Nenhuma câmera ainda.\nClique em “Conectar nova câmera”.")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setStyleSheet("font-size:18px;color:#888;")
        self.grid.addWidget(self.empty, 0, 0)
        self.setCentralWidget(self.grid_host)

        # barra
        bar = QToolBar("Principal")
        bar.setMovable(False)
        self.addToolBar(bar)
        self.act_add = QAction("➕ Conectar nova câmera", self)
        self.act_add.triggered.connect(self.add_camera)
        self.act_relink = QAction("🔍 Reencontrar câmeras", self)
        self.act_relink.setToolTip("Procura na rede câmeras salvas que mudaram de IP")
        self.act_relink.triggered.connect(lambda: self.relink(auto=False))
        self.act_folder = QAction("📁 Gravações", self)
        self.act_folder.triggered.connect(self.open_records)
        self.act_diag = QAction("🩺 Diagnóstico da câmera", self)
        self.act_diag.setToolTip("Descobre quais portas/serviços a câmera oferece (ONVIF, DVRIP…)")
        self.act_diag.triggered.connect(self.diagnostic)
        self.act_log = QAction("📋 Registro", self)
        self.act_log.setCheckable(True)
        for a in (self.act_add, self.act_relink, self.act_diag, self.act_folder, self.act_log):
            bar.addAction(a)

        # registro
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(1000)
        self.dock = QDockWidget("Registro", self)
        self.dock.setWidget(self.logbox)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.dock)
        self.dock.hide()
        self.act_log.toggled.connect(self.dock.setVisible)
        self.dock.visibilityChanged.connect(self.act_log.setChecked)
        self.handler = QtLogHandler()
        self.handler.line.connect(self.logbox.appendPlainText)
        log.addHandler(self.handler)

        # status
        self.summary = QLabel("")
        self.statusBar().addPermanentWidget(self.summary)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_summary)
        self.timer.start(2000)

        # conecta sozinho nas cameras salvas
        for i, cam in enumerate(self.store.cameras):
            tile = self._make_tile(cam)
            QTimer.singleShot(i * START_STAGGER_MS, tile.start)
        owners = [t for t in self.tiles if t.cam.audio_on]
        for extra in owners[1:]:        # no arranque so a primeira camera com som continua com som
            extra.force_audio(False)
        self._relayout()
        if self.store.cameras:
            QTimer.singleShot(RELINK_AFTER_MS, lambda: self.relink(auto=True))
        elif auto_open_dialog:
            QTimer.singleShot(300, self.add_camera)

    # --- grade ---
    def _make_tile(self, cam):
        tile = CameraTile(cam, self.store, self.records)
        tile.focusRequested.connect(self.toggle_focus)
        tile.removeRequested.connect(self.remove_camera)
        tile.configChanged.connect(lambda _t: self.store.save())
        tile.audioToggled.connect(self._audio_owner)
        self.tiles.append(tile)
        return tile

    def _relayout(self):
        while self.grid.count():
            self.grid.takeAt(0)
        for i in range(12):
            self.grid.setColumnStretch(i, 0)
            self.grid.setRowStretch(i, 0)
        self.empty.setVisible(not self.tiles)
        if not self.tiles:
            self.grid.addWidget(self.empty, 0, 0)
            self.grid.setColumnStretch(0, 1)
            self.grid.setRowStretch(0, 1)
            return
        shown = [self._focus] if self._focus else self.tiles
        cols = grid_columns(len(shown))
        rows = math.ceil(len(shown) / cols)
        for t in self.tiles:
            t.setVisible(t in shown)
        for i, t in enumerate(shown):
            self.grid.addWidget(t, i // cols, i % cols)
            # sozinha na tela: resolucao original; poucas cameras: escala suave
            t.set_render(full=len(shown) == 1, smooth=True)
        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
        for r in range(rows):
            self.grid.setRowStretch(r, 1)

    def _audio_owner(self, tile, on):
        """So uma camera toca por vez: ligar o som numa desliga as outras."""
        if on:
            for t in self.tiles:
                if t is not tile and t.cam.audio_on:
                    t.force_audio(False)
            self.store.save()

    def toggle_focus(self, tile):
        self._focus = None if self._focus is tile else tile
        self._relayout()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self._focus is not None:
            self._focus = None
            self._relayout()
        else:
            super().keyPressEvent(e)

    # --- adicionar / remover ---
    def add_camera(self):
        if len(self.store.cameras) >= MAX_CAMERAS:
            QMessageBox.information(self, "Limite", f"A grade comporta até {MAX_CAMERAS} câmeras.")
            return
        dlg = AddCameraDialog(self.store, self)
        if dlg.exec() != AddCameraDialog.Accepted or dlg.camera is None:
            return
        try:
            persisted = self.store.add(dlg.camera, dlg.password)
        except ValueError as e:
            QMessageBox.warning(self, "Limite", str(e))
            return
        tile = self._make_tile(dlg.camera)
        self._relayout()
        tile.start()
        if dlg.password and not persisted:
            self.statusBar().showMessage(
                "Sem cofre de senhas no sistema: a senha não será lembrada ao fechar o app.", 8000)

    def remove_camera(self, tile):
        if QMessageBox.question(
                self, "Remover", f"Remover “{tile.cam.name}” da grade?\n"
                "(As gravações já salvas não são apagadas.)") != QMessageBox.Yes:
            return
        tile.shutdown()
        self.tiles.remove(tile)
        if self._focus is tile:
            self._focus = None
        self.store.remove(tile.cam)
        self.grid.removeWidget(tile)
        tile.deleteLater()
        self._relayout()

    # --- IP mudou? ---
    def relink(self, auto):
        if self._scan is not None or not self.tiles:
            return
        waiting = [t for t in self.tiles if not t.live and not t.cam.auth_failed]
        if auto and not waiting:
            return
        self.statusBar().showMessage("Procurando câmeras na rede…", 5000)
        t = ScanThread()
        t.found.connect(lambda devs, a=auto: self._relink_done(devs, a))
        t.finished.connect(t.deleteLater)
        self._scan = t
        t.start()

    def _relink_done(self, devices, auto):
        self._scan = None
        live = {t.cam.id for t in self.tiles if t.live}
        by_id = {t.cam.id: t for t in self.tiles}
        cams = [t.cam for t in self.tiles]
        moves = match_moved(cams, devices, live)
        if not moves:
            if not auto:
                self.statusBar().showMessage("Nenhuma câmera mudou de IP.", 6000)
            return
        for cam, dev, sure in moves:
            if not sure:
                if auto:
                    self.statusBar().showMessage(
                        f"“{cam.name}” não responde; há uma câmera nova em {dev.ip}. "
                        "Use “Reencontrar câmeras” para confirmar.", 10000)
                    continue
                if QMessageBox.question(
                        self, "IP mudou?",
                        f"“{cam.name}” ({cam.host}) não responde, e apareceu uma câmera nova em "
                        f"{dev.ip}.\nÉ a mesma câmera?") != QMessageBox.Yes:
                    continue
            log.info("[%s] novo IP: %s -> %s", cam.name, cam.host, dev.ip)
            cam.host = dev.ip
            cam.mac = cam.mac or dev.mac or ""
            cam.serial = cam.serial or dev.serial or ""
            self.store.save()
            tile = by_id[cam.id]
            tile.stop()
            tile.start()

    # --- utilidades ---
    def diagnostic(self):
        if not self.tiles:
            self.statusBar().showMessage("Adicione uma câmera primeiro.", 5000)
            return
        cam = self.tiles[0].cam
        if len(self.tiles) > 1:
            names = [f"{t.cam.name} ({t.cam.host})" for t in self.tiles]
            choice, ok = QInputDialog.getItem(self, "Diagnóstico", "Qual câmera?", names, 0, False)
            if not ok:
                return
            cam = self.tiles[names.index(choice)].cam
        DiagnosticDialog(cam.host, cam.port, self).show()

    def open_records(self):
        self.records.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.records)))

    def _update_summary(self):
        live = sum(1 for t in self.tiles if t.live)
        rec = sum(1 for t in self.tiles if t.session.recording)
        self.summary.setText(f"{len(self.tiles)}/{MAX_CAMERAS} câmeras · {live} ao vivo · {rec} gravando")

    def closeEvent(self, e):
        if self._scan is not None:
            self._scan.cancel()
            self._scan.wait(3000)
        for t in self.tiles:
            t.shutdown()  # fecha as gravacoes em andamento
        log.removeHandler(self.handler)
        super().closeEvent(e)


def apply_dark(app):
    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.Window, QColor(32, 33, 36))
    p.setColor(QPalette.WindowText, QColor(230, 230, 230))
    p.setColor(QPalette.Base, QColor(24, 25, 27))
    p.setColor(QPalette.AlternateBase, QColor(40, 41, 44))
    p.setColor(QPalette.Text, QColor(230, 230, 230))
    p.setColor(QPalette.Button, QColor(52, 54, 58))
    p.setColor(QPalette.ButtonText, QColor(230, 230, 230))
    p.setColor(QPalette.Highlight, QColor(66, 133, 244))
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    p.setColor(QPalette.ToolTipBase, QColor(50, 50, 50))
    p.setColor(QPalette.ToolTipText, QColor(230, 230, 230))
    app.setPalette(p)


def main():
    config_dir().mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(config_dir() / "cameras.log"),
        level=logging.INFO, format="%(asctime)s %(message)s", encoding="utf-8")
    app = QApplication(sys.argv)
    _base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    _icon = os.path.join(_base, "icone.ico")
    if os.path.exists(_icon):
        app.setWindowIcon(QIcon(_icon))
    apply_dark(app)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
