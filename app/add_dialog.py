"""Janela "Conectar nova camera": procura na rede, testa o video ao vivo e roda
os diagnosticos (sondagem RTSP/portas/ONVIF) para cameras de qualquer marca."""

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

from yoofree.dvrip import DEFAULT_PORT as DVRIP_PORT, PROFILE_DVRIP
from yoofree.rtsp import PROFILE_RTSP, PROFILE_YOOSEE

from .probe import ScanThread, probe_all
from .session import Session
from .store import MAX_CAMERAS, Camera
from .urlreader import PROFILE_URL

COMMON_PATHS = [
    "/stream1", "/live/ch0", "/Streaming/Channels/101", "/h264Preview_01_main",
    "/cam/realmonitor?channel=1&subtype=0", "/onvif1", "/11", "/ch0_0.264", "/",
]


class AddCameraDialog(QDialog):
    probeLine = Signal(str)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Conectar nova câmera")
        self.resize(1000, 640)
        self.session = Session()
        self.session.frameAvailable.connect(self._show_frame)
        self.session.state.connect(self._on_state)
        self.probeLine.connect(self._say)
        self.scan_thread = None
        self.found = []
        self.picked = None
        self.camera = None
        self.password = ""
        self._last = None
        self._testing = False
        self._live = False

        # --- esquerda: procurar + formulario ---
        self.btn_scan = QPushButton("Procurar câmeras na rede")
        self.btn_scan.clicked.connect(self._scan)
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        self.devices = QListWidget()
        self.devices.setMaximumHeight(120)
        self.devices.itemClicked.connect(self._pick_device)

        self.name = QLineEdit()
        self.name.setPlaceholderText("Ex.: Sala")
        self.ip = QLineEdit()
        self.ip.setPlaceholderText("192.168.0.2")
        self.profile = QComboBox()
        self.profile.addItem("Yoosee / GW", PROFILE_YOOSEE)
        self.profile.addItem("RTSP (padrão XM)", PROFILE_RTSP)
        self.profile.addItem("XMEye / iCSee (DVRIP)", PROFILE_DVRIP)
        self.profile.addItem("RTSP por URL (genérico, qualquer marca)", PROFILE_URL)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.user = QLineEdit("admin")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.path = QComboBox()
        self.path.setEditable(True)
        self.path.addItems(COMMON_PATHS)
        self.no_pass = QCheckBox("Câmera sem senha")

        form = QFormLayout()
        form.addRow("Nome", self.name)
        form.addRow("IP", self.ip)
        form.addRow("Tipo", self.profile)
        form.addRow("Porta", self.port)
        form.addRow("Usuário", self.user)
        form.addRow("Senha", self.password_edit)
        self.path_label = QLabel("Caminho")
        form.addRow(self.path_label, self.path)
        form.addRow("", self.no_pass)

        self.btn_probe = QPushButton("Sondar câmera (RTSP + portas)")
        self.btn_probe.setToolTip("Pergunta à câmera o que ela aceita (só leitura, sem senha)")
        self.btn_probe.clicked.connect(self._probe)
        self.btn_test = QPushButton("Testar conexão")
        self.btn_test.clicked.connect(self._toggle_test)
        self.btn_add = QPushButton("Adicionar à grade")
        self.btn_add.setDefault(True)
        self.btn_add.clicked.connect(self._add)
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.clicked.connect(self.reject)

        left = QVBoxLayout()
        left.addWidget(self.btn_scan)
        left.addWidget(self.bar)
        left.addWidget(QLabel("Encontradas:"))
        left.addWidget(self.devices)
        left.addLayout(form)
        left.addWidget(self.btn_probe)
        left.addWidget(self.btn_test)
        left.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(self.btn_cancel)
        row.addWidget(self.btn_add)
        left.addLayout(row)
        left_w = QWidget()
        left_w.setLayout(left)
        left_w.setFixedWidth(340)

        # --- direita: previa + registro ---
        self.video = QLabel("Sem vídeo")
        self.video.setAlignment(Qt.AlignCenter)
        self.video.setMinimumSize(420, 236)
        self.video.setStyleSheet("background:#000;color:#888;")
        self.status = QLabel("Procure a câmera na rede ou digite o IP.")
        self.status.setWordWrap(True)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(500)
        right = QVBoxLayout()
        right.addWidget(self.video, 3)
        right.addWidget(self.status)
        right.addWidget(self.logbox, 2)
        right_w = QWidget()
        right_w.setLayout(right)

        root = QHBoxLayout(self)
        root.addWidget(left_w)
        root.addWidget(right_w, 1)
        self._profile_changed()

    # --- procurar ---
    def _scan(self):
        if self.scan_thread is not None:
            return
        self.devices.clear()
        self.btn_scan.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        self.status.setText("Procurando câmeras na rede…")
        t = ScanThread()
        t.progress.connect(lambda d, n: (self.bar.setMaximum(n), self.bar.setValue(d)))
        t.found.connect(self._scan_done)
        t.finished.connect(t.deleteLater)
        self.scan_thread = t
        t.start()

    def _scan_done(self, devices):
        self.scan_thread = None
        self.found = devices
        self.btn_scan.setEnabled(True)
        self.bar.setVisible(False)
        for d in devices:
            portas = ", ".join(p for p, on in (("RTSP 554", d.rtsp), (f"DVRIP {d.dvrip_port}", d.dvrip)) if on)
            tag = " — já adicionada" if self.store.host_in_use(d.ip) else ""
            self.devices.addItem(f"{d.ip} {d.name} [{d.profile}] ({portas or 'só anúncio'}){tag}")
            self._say(f"achou: {d.ip} [{d.profile}] ({portas}) {d.server}")
        self.status.setText(
            f"{len(devices)} câmera(s) encontrada(s). Clique em uma para preencher." if devices
            else "Nenhuma câmera encontrada (mesma rede Wi-Fi/cabo?). Digite o IP.")

    def _pick_device(self, item):
        d = self.found[self.devices.row(item)]
        self.picked = d
        self.ip.setText(d.ip)
        self.profile.setCurrentIndex(self.profile.findData(d.profile))
        self.port.setValue(d.port)
        if not self.name.text().strip():
            self.name.setText(d.name or f"Câmera {d.ip.rsplit('.', 1)[-1]}")

    def _profile_changed(self):
        p = self.profile.currentData()
        self.port.setValue(DVRIP_PORT if p == PROFILE_DVRIP else 554)
        self.no_pass.setVisible(p == PROFILE_DVRIP)
        self.path.setVisible(p == PROFILE_URL)
        self.path_label.setVisible(p == PROFILE_URL)

    # --- diagnostico ---
    def _say(self, text):
        self.logbox.appendPlainText(text)

    def _probe(self):
        ip = self.ip.text().strip()
        if not ip:
            self.status.setText("Informe o IP da câmera para sondar.")
            return
        self.status.setText(f"Sondando {ip}… (resultado no registro abaixo)")
        threading.Thread(target=probe_all, args=(ip, self.port.value(), self.probeLine.emit),
                         daemon=True).start()

    # --- teste de video ---
    def _toggle_test(self):
        if self._testing:
            self._stop_test("Teste parado.")
            return
        ip = self.ip.text().strip()
        if not ip:
            self.status.setText("Informe o IP da câmera.")
            return
        p = self.profile.currentData()
        pw = self.password_edit.text()
        if p in (PROFILE_RTSP, PROFILE_DVRIP) and not pw and not self.no_pass.isChecked():
            self.status.setText("Esse tipo exige senha (ou marque “Câmera sem senha”).")
            return
        self._live = False
        self._testing = True
        self.btn_test.setText("Parar teste")
        self.status.setText(f"Conectando a {ip}…")
        self.session.start(ip, self.port.value(), p, pw, self.no_pass.isChecked(),
                           user=self.user.text().strip() or "admin", path=self.path.currentText().strip())

    def _stop_test(self, msg):
        self.session.stop()
        self._testing = False
        self._live = False
        self.btn_test.setText("Testar conexão")
        self.video.setPixmap(QPixmap())
        self.video.setText("Sem vídeo")
        self._last = None
        self.status.setText(msg)

    def _on_state(self, kind, msg):
        self._say(f"{kind}: {msg}")
        if kind == "error" and self._live:
            return
        if kind in ("need_password", "auth_failed", "not_found", "fatal") or "codigo 405" in (msg or ""):
            hint = " Use “Sondar câmera” para ver o que ela aceita." if "codigo 405" in (msg or "") else ""
            self._stop_test((msg or kind) + hint)
        else:
            self.status.setText(msg or kind)

    def _show_frame(self):
        img = self.session.take_frame()
        if img is None:
            return
        if not self._live:
            self._live = True
            self.status.setText("✔ Vídeo ao vivo funcionando. Pode adicionar à grade.")
        self._last = img
        self.video.setPixmap(QPixmap.fromImage(img).scaled(
            self.video.size(), Qt.KeepAspectRatio, Qt.FastTransformation))

    # --- adicionar ---
    def _add(self):
        ip = self.ip.text().strip()
        if not ip:
            self.status.setText("Informe o IP da câmera.")
            return
        if len(self.store.cameras) >= MAX_CAMERAS:
            QMessageBox.warning(self, "Limite", f"A grade comporta até {MAX_CAMERAS} câmeras.")
            return
        if self.store.host_in_use(ip):
            QMessageBox.information(self, "Já adicionada", f"{ip} já está na grade.")
            return
        p = self.profile.currentData()
        pw = self.password_edit.text()
        if p in (PROFILE_RTSP, PROFILE_DVRIP) and not pw and not self.no_pass.isChecked():
            self.status.setText("Esse tipo exige senha (ou marque “Câmera sem senha”).")
            return
        mac = serial = ""
        if self.picked is not None and self.picked.ip == ip:
            mac, serial = self.picked.mac or "", self.picked.serial or ""
        self.camera = Camera(
            name=self.name.text().strip() or f"Câmera {ip.rsplit('.', 1)[-1]}",
            host=ip, port=self.port.value(), profile=p,
            user=self.user.text().strip() or "admin",
            path=self.path.currentText().strip() if p == PROFILE_URL else "",
            no_password=self.no_pass.isChecked(), mac=mac, serial=serial)
        self.password = pw
        self.accept()

    def done(self, result):
        if self.scan_thread is not None:
            self.scan_thread.cancel()
            self.scan_thread.wait(3000)
        self.session.stop()
        super().done(result)
