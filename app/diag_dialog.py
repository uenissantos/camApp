"""Diagnostico de uma camera ja salva: sondagem RTSP/portas e varredura completa."""

import logging
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from .onvif import diagnose
from .probe import full_port_scan, probe_all


class DiagnosticDialog(QDialog):
    line = Signal(str)
    done = Signal()
    saved = Signal()

    def __init__(self, host, port, parent=None, onvif_port=5000, user="admin", password=""):
        super().__init__(parent)
        self.host, self.port, self.onvif_port = host, port, onvif_port
        self.setWindowTitle(f"Diagnóstico — {host}")
        self.resize(760, 520)
        self.line.connect(self._append)
        self.done.connect(self._enable)
        self.saved.connect(self._save_and_copy)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.btn_quick = QPushButton("Sondar RTSP + portas comuns")
        self.btn_quick.clicked.connect(lambda: self._run(lambda: probe_all(host, port, self.line.emit)))
        self.btn_full = QPushButton("Varredura completa de portas (1–65535)")
        self.btn_full.setToolTip("Procura qualquer porta aberta na câmera (só rede local). Pode levar um minuto.")
        self.btn_full.clicked.connect(lambda: self._run(lambda: full_port_scan(host, self.line.emit)))
        self.user_edit = QLineEdit(user)
        self.pass_edit = QLineEdit(password)
        self.pass_edit.setEchoMode(QLineEdit.Password)
        self.btn_onvif = QPushButton("Testar PTZ por ONVIF (move um pouco para a direita)")
        self.btn_onvif.setToolTip("Porta 5000 das câmeras Yoosee. Usa o usuário/senha acima.")
        self.btn_onvif.clicked.connect(lambda: self._run(lambda: self._onvif(True)))
        self.btn_all = QPushButton("▶ Diagnóstico completo (recomendado)")
        self.btn_all.setToolTip("Roda tudo em sequência, copia o resultado e salva em um arquivo .txt")
        self.btn_all.clicked.connect(self._run_all)
        self.btn_copy = QPushButton("Copiar resultado")
        self.btn_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.out.toPlainText()))
        row = QHBoxLayout()
        for b in (self.btn_all, self.btn_quick, self.btn_full, self.btn_copy):
            row.addWidget(b)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Câmera {host}. Só leitura, sem senha. O resultado também vai para o cameras.log."))
        creds = QFormLayout()
        creds.addRow("Usuário ONVIF", self.user_edit)
        creds.addRow("Senha da câmera", self.pass_edit)
        lay.addLayout(creds)
        lay.addLayout(row)
        lay.addWidget(self.btn_onvif)
        lay.addWidget(self.out)

    def _append(self, text):
        self.out.appendPlainText(text)
        logging.getLogger("cameras").info("diag %s", text)

    def _enable(self):
        for b in (self.btn_all, self.btn_quick, self.btn_full, self.btn_onvif):
            b.setEnabled(True)

    def _run(self, fn):
        for b in (self.btn_all, self.btn_quick, self.btn_full, self.btn_onvif):
            b.setEnabled(False)

        def work():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.line.emit(f"erro: {e}")
            finally:
                self.done.emit()
        threading.Thread(target=work, daemon=True).start()

    def _onvif(self, move):
        diagnose(self.host, self.onvif_port, self.user_edit.text().strip() or "admin",
                 self.pass_edit.text(), self.line.emit, move=move)

    def _run_all(self):
        """Sondagem + varredura completa; ao fim copia e salva em diagnostico_<ip>.txt."""
        def both():
            probe_all(self.host, self.port, self.line.emit)
            self._onvif(False)
            full_port_scan(self.host, self.line.emit)
            self.saved.emit()
        self._run(both)

    def _save_and_copy(self):
        text = self.out.toPlainText()
        QGuiApplication.clipboard().setText(text)
        path = Path(__file__).resolve().parent.parent / f"diagnostico_{self.host}.txt"
        try:
            path.write_text(f"Diagnóstico {self.host} — {datetime.now():%Y-%m-%d %H:%M}\n\n{text}\n", encoding="utf-8")
            self.out.appendPlainText(f"\n✔ Resultado copiado e salvo em: {path}")
        except OSError as e:
            self.out.appendPlainText(f"\n✔ Resultado copiado (não consegui salvar o arquivo: {e})")
