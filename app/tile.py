"""Quadro de uma camera na grade: video, gravacao, movimento e PTZ."""

import logging
import re
import shutil
import time
from datetime import datetime

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from yoofree.dvrip import PROFILE_DVRIP
from yoofree.rtsp import PROFILE_RTSP

from . import persondet
from .motion import SIZE, MotionDetector
from .ptz import PtzDriver
from .session import Session
from .tracker import PersonTracker
from .trackworker import TrackWorker

log = logging.getLogger("cameras")

POST_SECS = 20                   # so fecha o arquivo apos N s SEM movimento (video unico, sem fragmentos)
SEGMENT_SECS = 600               # arquivos de no maximo 10 min
MIN_FREE_BYTES = 500 * 1024 * 1024
SENS_LABELS = (("low", "Baixa"), ("medium", "Média"), ("high", "Alta"))
PTZ_STEPS = ((600, "Curto 0,6 s"), (1200, "Médio 1,2 s"), (2500, "Longo 2,5 s"), (4000, "Bem longo 4 s"))
PTZ_SPEEDS = ((0.5, "Fraca 0,5"), (1.0, "Média 1,0"), (2.0, "Forte 2,0"),
              (4.0, "Muito forte 4,0"), (8.0, "Turbo 8,0"),
              (16.0, "Máxima 16,0"))  # acima de 1,0 o passo cresce (v7: 4,0
                                      # ja ficou muito melhor; testar 8 e 16)
PTZ_INVERT = {"LEFT": "RIGHT", "RIGHT": "LEFT", "UP": "DOWN", "DOWN": "UP"}


TOGGLE_CSS = """
QPushButton { padding: 3px 9px; border: 1px solid #666; border-radius: 4px;
              background: #3a3c40; color: #ddd; }
QPushButton:hover { border-color: #999; }
QPushButton:checked { color: #fff; font-weight: 600; border-color: #fff; }
"""
CSS_REC_ON = "QPushButton { background:#c62828; color:#fff; font-weight:600; border:1px solid #fff; border-radius:4px; padding:3px 9px; }"
CSS_GREEN = TOGGLE_CSS + "QPushButton:checked { background: #2e7d32; }"
CSS_BLUE = TOGGLE_CSS + "QPushButton:checked { background: #1565c0; }"
CSS_ARROW = "QPushButton { padding: 4px 6px; border: 1px solid #666; border-radius: 4px; background:#3a3c40; color:#ddd; font-size:15px; } QPushButton:pressed { background:#1565c0; color:#fff; }"


class VideoLabel(QLabel):
    doubleClicked = Signal()

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()


def safe_name(name):
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .") or "camera"


class CameraTile(QFrame):
    focusRequested = Signal(object)
    removeRequested = Signal(object)
    configChanged = Signal(object)
    audioToggled = Signal(object, bool)

    def __init__(self, cam, store, records_dir, parent=None):
        super().__init__(parent)
        self.cam, self.store, self.records_dir = cam, store, records_dir
        self.session = Session()
        self.session.frameAvailable.connect(self._on_frame)
        self.session.state.connect(self._on_state)
        self.motion = MotionDetector(cam.motion_sens)
        self.live = False
        self.moving = False
        self.rec_reason = None   # "manual" | "motion"
        self.rec_path = None
        self._rec_t0 = 0.0
        self._last = None
        self._mt = 0.0
        self._disk_t = 0.0
        self.full_quality = False   # sozinha na tela: decodifica no tamanho original
        self.smooth = True          # escala suave (com poucas cameras)
        self._native = (0, 0)
        self.detector_factory = persondet.PersonDetector if persondet.available() else None
        self._worker = None
        self._overlay = None        # (caixas normalizadas, indice do alvo, instante)
        self._det_t = 0.0
        self.tracker = PersonTracker(self._track_drive)
        self._warn_t = -60.0
        self.setObjectName("tile")
        self.setFrameShape(QFrame.StyledPanel)

        # cabecalho
        self.title = QLabel(cam.name)
        self.title.setStyleSheet("font-weight:600;")
        self.status = QLabel("● Parada")
        self.badge = QLabel("")
        head = QHBoxLayout()
        head.setContentsMargins(6, 2, 6, 0)
        head.addWidget(self.title, 1)
        head.addWidget(self.badge)
        head.addWidget(self.status)

        # video
        self.video = VideoLabel("")
        self.video.setAlignment(Qt.AlignCenter)
        self.video.setMinimumSize(160, 90)
        self.video.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.video.setStyleSheet("background:#000;color:#aaa;")
        self.video.doubleClicked.connect(lambda: self.focusRequested.emit(self))

        # barra de controles
        self.btn_rec = QPushButton("● REC")
        self.btn_rec.setCheckable(True)
        self.btn_rec.setToolTip("Gravar esta câmera (vermelho = gravando)")
        self.btn_rec.setStyleSheet(TOGGLE_CSS)
        self.btn_rec.toggled.connect(self._rec_toggled)
        self.btn_auto = QPushButton()
        self.btn_auto.setCheckable(True)
        self.btn_auto.setStyleSheet(CSS_GREEN)
        self.btn_auto.setToolTip("Gravar automaticamente quando detectar movimento "
                                 "(verde = ligado, cinza = desligado)")
        self.btn_auto.toggled.connect(self._auto_toggled)
        self.btn_auto.setChecked(cam.auto_rec_motion)
        self._sync_auto_text(cam.auto_rec_motion)
        self.btn_ptz = QPushButton()
        self.btn_ptz.setCheckable(True)
        self.btn_ptz.setStyleSheet(CSS_BLUE)
        self.btn_ptz.setToolTip("Mostrar as setas para mover a câmera (azul = ligado)")
        self.btn_ptz.toggled.connect(self._ptz_toggled)
        self._sync_ptz_text(False)
        self.btn_audio = QPushButton()
        self.btn_audio.setCheckable(True)
        self.btn_audio.setStyleSheet(CSS_GREEN)
        self.btn_audio.setToolTip("Ouvir o áudio desta câmera (só uma câmera toca por vez)")
        self.btn_audio.toggled.connect(self._audio_toggled)
        self.btn_audio.setChecked(cam.audio_on)
        self._sync_audio_text(cam.audio_on)
        self.btn_track = QPushButton()
        self.btn_track.setCheckable(True)
        self.btn_track.setStyleSheet(CSS_GREEN)
        self.btn_track.setToolTip("A câmera vira sozinha para seguir uma pessoa (precisa do PTZ funcionando)")
        self.track_label = QLabel("")
        self.track_label.setStyleSheet("color:#9ad;font-size:11px;")
        self._sync_track_text(False)
        self.level_label = QLabel("")
        self.level_label.setStyleSheet("color:#999;font-size:11px;")
        self.level_label.setToolTip("Quanto da imagem mudou (medidor do detector de movimento)")
        self.btn_menu = QPushButton("⋯")
        self.btn_menu.setFixedWidth(34)
        self.btn_menu.clicked.connect(self._menu)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 0, 6, 4)
        bar.addWidget(self.btn_rec)
        bar.addWidget(self.btn_auto)
        bar.addWidget(self.btn_ptz)
        bar.addWidget(self.btn_audio)
        bar.addWidget(self.btn_track)
        bar.addWidget(self.track_label)
        bar.addWidget(self.level_label)
        bar.addStretch(1)
        bar.addWidget(self.btn_menu)

        # setas PTZ: um comando comeca o giro continuo, soltar para (STOP).
        # Segurando, o temporizador so manda sinal de vida ao PtzDriver --
        # repetir o comando na rede fazia a camera andar em passinhos.
        self.ptz_box = QWidget()
        ptz = QHBoxLayout(self.ptz_box)
        ptz.setContentsMargins(6, 0, 6, 4)
        ptz.addStretch(1)
        self.step_combo = QComboBox()
        self.step_combo.setToolTip("Quanto a câmera anda a cada toque. Segurar a seta continua o movimento.")
        for ms, label in PTZ_STEPS:
            self.step_combo.addItem(label, ms)
        i = self.step_combo.findData(cam.ptz_step_ms)
        self.step_combo.setCurrentIndex(i if i >= 0 else 2)
        self.step_combo.currentIndexChanged.connect(self._step_changed)
        self.ptz_info = QLabel("")
        self.ptz_info.setStyleSheet("color:#999;font-size:11px;")
        self.speed_combo = QComboBox()
        self.speed_combo.setToolTip("Velocidade enviada à câmera. Se ela ignorar, segure a seta ou use passo maior.")
        for v, label in PTZ_SPEEDS:
            self.speed_combo.addItem(label, v)
        j = self.speed_combo.findData(cam.ptz_speed)
        self.speed_combo.setCurrentIndex(j if j >= 0 else len(PTZ_SPEEDS) - 1)
        self.speed_combo.currentIndexChanged.connect(self._speed_changed)
        ptz.addWidget(self.ptz_info)
        ptz.addWidget(QLabel("Velocidade:"))
        ptz.addWidget(self.speed_combo)
        ptz.addWidget(QLabel("Passo:"))
        ptz.addWidget(self.step_combo)
        for label, cmd in (("←", "LEFT"), ("↑", "UP"), ("↓", "DOWN"), ("→", "RIGHT")):
            b = QPushButton(label)
            b.setFixedWidth(44)
            b.setStyleSheet(CSS_ARROW)
            b.setToolTip({"LEFT": "Esquerda", "UP": "Cima", "DOWN": "Baixo", "RIGHT": "Direita"}[cmd]
                         + " (segure para continuar)")
            # sem autoRepeat do Qt (ele intercala STOP entre as repeticoes): temporizador proprio
            timer = QTimer(b)
            timer.setInterval(500)   # sinal de vida segurando (nao repete comando na rede)
            timer.timeout.connect(lambda c=cmd, btn=b, tm=timer: self._ptz_hold(c, btn, tm))
            b.pressed.connect(lambda c=cmd, tm=timer: self._ptz_press(c, tm))
            b.released.connect(lambda tm=timer: self._ptz_release(tm))
            ptz.addWidget(b)
        ptz.addStretch(1)
        self.ptz_box.setVisible(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addLayout(head)
        lay.addWidget(self.video, 1)
        lay.addWidget(self.ptz_box)
        lay.addLayout(bar)

        self.ptz = PtzDriver(cam, lambda: self.store.password(cam), self.session.send_ptz, self)
        self.ptz.info.connect(self.ptz_info.setText)
        self.btn_ptz.setVisible(cam.profile == "yoosee")  # PTZ: ONVIF (porta 5000) ou RTSP
        self.btn_audio.setVisible(cam.profile == "yoosee" and self.session.audio.available)
        self.btn_track.setVisible(cam.profile == "yoosee" and self.detector_factory is not None)
        self.btn_track.toggled.connect(self._track_toggled)
        if cam.track_person and self.detector_factory is not None:
            self.btn_track.setChecked(True)
        self.session.audio.set_enabled(cam.audio_on)

        self.tick = QTimer(self)
        self.tick.timeout.connect(self._tick)
        self.tick.start(1000)

    # --- ciclo de vida ---
    def start(self):
        cam = self.cam
        if cam.auth_failed:
            self._fatal("Senha recusada — ⋯ > Alterar senha")
            return
        pw = self.store.password(cam)
        if cam.profile in (PROFILE_RTSP, PROFILE_DVRIP) and not pw and not cam.no_password:
            self._fatal("Senha necessária — ⋯ > Alterar senha")
            return
        self._set_status("connecting", "Conectando…")
        self.video.setText("Conectando…")
        self.session.start(cam.host, cam.port, cam.profile, pw, cam.no_password,
                           user=cam.user, path=cam.path)

    def stop(self):
        self._finish_recording()
        self.session.stop()
        self.live = False

    def shutdown(self):
        self.tick.stop()
        self.ptz.close()
        if self._worker is not None:
            self._worker.close()
        self.session.audio.shutdown()
        self.stop()

    def _fatal(self, msg):
        self.stop()
        self._set_status("fatal", msg)
        self.video.setPixmap(QPixmap())
        self.video.setText(msg)

    # --- estados ---
    def _set_status(self, kind, msg):
        color = {"live": "#3ecf5a", "fatal": "#e5534b"}.get(kind, "#e0a526")
        res = f" {self._native[0]}×{self._native[1]}" if self._native[0] else ""
        text = f"● Ao vivo{res}" if kind == "live" else ("● Offline" if kind == "fatal" else "● " + (msg or "")[:28])
        self.status.setText(text)
        self.status.setStyleSheet(f"color:{color};")
        self.status.setToolTip(msg or "")

    def _on_state(self, kind, msg):
        log.info("[%s] %s: %s", self.cam.name, kind, msg)
        if kind == "error" and self.live:
            return  # erro de decodificacao isolado com video rodando: so no log
        if "codigo 405" in (msg or ""):
            self._fatal("RTSP desligado nesta câmera (405)")
        elif kind in ("need_password", "auth_failed"):
            self.cam.auth_failed = True
            self.configChanged.emit(self)
            self._fatal("Senha recusada — ⋯ > Alterar senha")
        elif kind in ("not_found", "fatal"):
            self._fatal(msg or kind)
        elif kind != "live":
            self._set_status(kind, msg)

    # --- video + movimento ---
    def _on_frame(self):
        img = self.session.take_frame()
        if img is None:
            return
        if not self.live:
            self.live = True
            self._set_status("live", "Ao vivo")
        self._last = img
        if self.isVisible():
            self._paint()
        now = time.monotonic()
        if now - self._mt >= 0.25:  # ~4 analises por segundo bastam
            self._mt = now
            self._analyze(img, now)

    def _analyze(self, img, now):
        small = img.scaled(SIZE[0], SIZE[1], Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        small = small.convertToFormat(QImage.Format_Grayscale8)
        n = small.bytesPerLine() * small.height()
        arr = np.frombuffer(small.constBits(), dtype=np.uint8, count=n)
        gray = arr.reshape(small.height(), small.bytesPerLine())[:, :small.width()].copy()
        moving, started = self.motion.feed(gray, now)
        self.level_label.setText(f"mov {self.motion.level * 100:.1f}%")
        if moving != self.moving:
            self.moving = moving
            self.badge.setText("MOV" if moving else "")
            self.badge.setStyleSheet("color:#fff;background:#d33;padding:0 4px;border-radius:3px;")
            self.setStyleSheet("#tile{border:2px solid #d33;}" if moving else "")
            log.info("[%s] movimento %s (%.1f%% da imagem mudou)", self.cam.name,
                     "detectado" if moving else "parou", self.motion.level * 100)
        if self.btn_track.isChecked() and self.tracker.state in ("following", "centered") \
                and now - self.tracker.last_seen < 3.0:
            # pessoa na mira: e movimento em curso, mesmo com a deteccao de cena
            # suprimida enquanto a camera gira (era isso que cortava o video em ~20 s)
            self.motion.last_move = now
            moving = True
        # por nivel (nao so na borda): liga o modo com movimento em curso, ou tenta de novo
        # se o primeiro keyframe ainda nao tinha chegado
        self._track_tick(img, now)
        if moving and self.cam.auto_rec_motion and not self.session.recording:
            if not self._start_recording("motion") and now - self._warn_t > 30:
                self._warn_t = now
                log.info("[%s] movimento detectado mas a gravacao nao iniciou "
                         "(sem keyframe ainda, pouco disco ou tipo sem gravacao)", self.cam.name)

    def _paint(self):
        if self._last is not None:
            mode = Qt.SmoothTransformation   # sempre suave: a imagem ja vem perto do tamanho do quadro
            pm = QPixmap.fromImage(self._last).scaled(self.video.size(), Qt.KeepAspectRatio, mode)
            self._draw_overlay(pm)
            self.video.setPixmap(pm)

    def set_render(self, full, smooth):
        """full: sozinha na tela -> tamanho original. smooth: escala suave (poucas cameras)."""
        self.full_quality, self.smooth = full, smooth
        self._update_max_w()
        self._paint()

    def _update_max_w(self):
        if self.full_quality:
            self.session.player.max_w = 0     # resolucao original da camera
        else:
            # um pouco acima do tamanho do quadro: a reducao final fica suave e nitida
            dpr = self.devicePixelRatioF()
            self.session.player.max_w = max(854, int(self.video.width() * dpr * 1.25))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_max_w()
        self._paint()

    # --- gravacao ---
    def _rec_toggled(self, on):
        if on:
            if not self._start_recording("manual"):
                self.btn_rec.blockSignals(True)
                self.btn_rec.setChecked(False)
                self.btn_rec.blockSignals(False)
        else:
            self._finish_recording()

    def _start_recording(self, reason):
        if self.session.recording:
            if reason == "manual":
                self.rec_reason = "manual"  # vira gravacao manual: nao para sozinha
            return True
        if not self.session.can_record:
            self.status.setToolTip("Este tipo de conexão não permite gravar")
            return False
        if self._free_bytes() < MIN_FREE_BYTES:
            self.status.setToolTip("Pouco espaço em disco: gravação não iniciada")
            return False
        now = datetime.now()
        path = (self.records_dir / safe_name(self.cam.name) / now.strftime("%Y-%m-%d")
                / (now.strftime("%H%M%S") + ("_mov" if reason == "motion" else "") + ".mp4"))
        w, h = self.session.native_size
        if not self.session.start_recording(str(path), w, h):
            return False  # ainda sem keyframe/parametros
        self.rec_reason, self.rec_path, self._rec_t0 = reason, str(path), time.monotonic()
        self._sync_rec_button()
        log.info("[%s] gravando (%s): %s", self.cam.name, reason, path)
        return True

    def _free_bytes(self):
        p = self.records_dir
        while not p.exists() and p.parent != p:
            p = p.parent
        return shutil.disk_usage(p).free

    def _finish_recording(self):
        res = self.session.stop_recording()
        self.rec_reason = None
        self._sync_rec_button()
        if res:
            log.info("[%s] gravacao salva: %s (%d quadros, audio %s)", self.cam.name, res[0], res[1],
                     f"{res[2]:.1f} s" if res[2] else "NAO gravado")
        return res

    def _sync_rec_button(self):
        rec = self.session.recording
        self.btn_rec.blockSignals(True)
        self.btn_rec.setChecked(rec and self.rec_reason == "manual")
        self.btn_rec.blockSignals(False)
        if rec:
            tag = "GRAVANDO (mov.)" if self.rec_reason == "motion" else "GRAVANDO"
            snd = " 🔊" if self.session.recording_audio else " (só vídeo)"
            self.btn_rec.setText(f"● {tag} 00:00{snd}")
            self.btn_rec.setStyleSheet(CSS_REC_ON)
        else:
            self.btn_rec.setText("● REC")
            self.btn_rec.setStyleSheet(TOGGLE_CSS)

    def _tick(self):
        now = time.monotonic()
        nat = self.session.native_size
        if self.live and nat != self._native and nat[0]:
            self._native = nat
            self._set_status("live", "Ao vivo")
            self.status.setToolTip(f"{nat[0]}×{nat[1]} · {self.session.codec or ''}".strip(" ·"))
        if self.session.recording:
            el = int(now - self._rec_t0)
            tag = "GRAVANDO (mov.)" if self.rec_reason == "motion" else "GRAVANDO"
            snd = " 🔊" if self.session.recording_audio else " (só vídeo)"
            self.btn_rec.setText(f"● {tag} {el // 60:02d}:{el % 60:02d}{snd}")
            self.btn_rec.setStyleSheet(CSS_REC_ON)
            if self.rec_reason == "motion" and now - self.motion.last_move > self.motion.hold + POST_SECS:
                self._finish_recording()
            elif el >= SEGMENT_SECS:  # novo arquivo, sem perder o que esta gravando
                reason = self.rec_reason
                self._finish_recording()
                self._start_recording(reason)
                if reason == "manual":
                    self._sync_rec_button()
            elif now - self._disk_t > 15:
                self._disk_t = now
                if self._free_bytes() < MIN_FREE_BYTES:
                    self._finish_recording()
                    self.status.setToolTip("Gravação parada: pouco espaço em disco")

    PTZ_MAX_HOLD = 24  # x500 ms = ~12 s: seguranca se o "soltar" se perder

    def _ptz_cmd(self, cmd):
        return PTZ_INVERT.get(cmd, cmd) if self.cam.ptz_invert else cmd

    def _speed_changed(self, _i):
        self.cam.ptz_speed = float(self.speed_combo.currentData())
        self.configChanged.emit(self)

    def _step_changed(self, _i):
        self.cam.ptz_step_ms = int(self.step_combo.currentData())
        self.configChanged.emit(self)

    def _ptz_activity(self, secs):
        """Setas em uso: o rastreamento espera e a imagem andando nao conta como movimento."""
        now = time.monotonic()
        self.tracker.pause(now, 3.0)
        self.motion.suppress(now, secs)

    def _ptz_press(self, cmd, timer):
        self._ptz_activity(1.5)
        real = self._ptz_cmd(cmd)
        log.info("[%s] seta PTZ: %s%s", self.cam.name, cmd, f" (enviado {real})" if real != cmd else "")
        timer.ticks = 0
        timer.token = getattr(timer, "token", 0) + 1   # invalida um STOP atrasado de toque anterior
        timer.t0 = time.monotonic()
        self.ptz.send(real)
        timer.start()

    def _ptz_hold(self, cmd, btn, timer):
        timer.ticks = getattr(timer, "ticks", 0) + 1
        self._ptz_activity(1.2)
        if btn.isDown() and timer.ticks < self.PTZ_MAX_HOLD:
            self.ptz.send(self._ptz_cmd(cmd))
        else:
            self._ptz_release(timer)

    def _ptz_release(self, timer):
        self._ptz_activity(1.2)
        if timer.isActive():
            timer.stop()
        # um toque rapido duraria ~0,1 s e o motor nem sairia do lugar: mantem o comando
        # ativo ate completar o passo escolhido e so entao manda STOP
        remain = self.cam.ptz_step_ms / 1000 - (time.monotonic() - getattr(timer, "t0", 0))
        if remain > 0.02:
            token = getattr(timer, "token", 0)
            QTimer.singleShot(int(remain * 1000), lambda: self._ptz_stop_if(timer, token))
        else:
            self.ptz.send("STOP")

    def _ptz_stop_if(self, timer, token):
        if getattr(timer, "token", 0) == token and not timer.isActive():
            self.ptz.send("STOP")

    # --- rastreamento de pessoa ---
    def _sync_track_text(self, on):
        self.btn_track.setText("👤 Seguir: LIGADO" if on else "👤 Seguir: desligado")

    def _track_toggled(self, on):
        self._sync_track_text(on)
        if on:
            if self.detector_factory is None:
                self.btn_track.blockSignals(True)
                self.btn_track.setChecked(False)
                self.btn_track.blockSignals(False)
                self._sync_track_text(False)
                self.track_label.setText("indisponível: instale opencv-python-headless")
                return
            if self._worker is None:
                self._worker = TrackWorker(self.detector_factory, self)
                self._worker.result.connect(self._on_track_result)
                self._worker.failed.connect(self._on_track_failed)
            self.tracker.reset()
            self.track_label.setText("👤 procurando…")
        else:
            self._overlay = None
            self.tracker.stop()          # para o giro continuo, se estava girando
            self.track_label.setText("")
            self.ptz.send("STOP")
            self._paint()
        self.cam.track_person = on
        self.configChanged.emit(self)
        log.info("[%s] seguir pessoa: %s", self.cam.name, "ligado" if on else "desligado")

    def _to_bgr(self, img, maxw=480):
        img = img.convertToFormat(QImage.Format_RGB888)
        w, h = img.width(), img.height()
        arr = np.frombuffer(img.constBits(), np.uint8, count=img.bytesPerLine() * h)
        arr = arr.reshape(h, img.bytesPerLine())[:, :w * 3].reshape(h, w, 3)[:, :, ::-1]
        if w > maxw and persondet.cv2 is not None:
            arr = persondet.cv2.resize(arr, (maxw, int(h * maxw / w)), interpolation=persondet.cv2.INTER_AREA)
        return np.ascontiguousarray(arr)

    def _track_tick(self, img, now):
        if not self.btn_track.isChecked() or self._worker is None:
            return
        if now - self._det_t < 0.25 or self._worker.busy or now < self.tracker.busy_until:
            return   # detecta tambem com a camera girando: e o que mantem o giro continuo no alvo
        self._det_t = now
        self._worker.submit(self._to_bgr(img), now)

    def _on_track_result(self, boxes, w, h, t_frame, frame):
        if not self.btn_track.isChecked():
            return
        info = self.tracker.update(boxes, w, h, t_frame, time.monotonic(), frame=frame)
        shown = [(b[0] / w, b[1] / h, b[2] / w, b[3] / h) for b in boxes if b[4] >= self.tracker.p.min_score]
        self._overlay = (shown, info.get("box"), time.monotonic())
        text = {"following": "👤 seguindo", "centered": "👤 centralizado", "searching": "👤 procurando…",
                "limit": "👤 fim do giro"}.get(info["state"], "")
        self.track_label.setText(text)
        self.track_label.setToolTip(self.tracker.warn)
        if self.tracker.warn and "warn" not in getattr(self, "_logged_warn", ""):
            self._logged_warn = "warn"
            log.info("[%s] rastreamento: %s", self.cam.name, self.tracker.warn)
        if "cmd" in info and info["cmd"] != getattr(self, "_logged_cmd", None):
            self._logged_cmd = info["cmd"]
            log.info("[%s] seguindo: girando %s (velocidade x%.2f)", self.cam.name, info["cmd"], info["factor"])
        self._paint()

    def _on_track_failed(self, msg):
        log.info("[%s] rastreamento falhou: %s", self.cam.name, msg)
        self.btn_track.setChecked(False)
        self.track_label.setText("falhou (veja o Registro)")

    def _track_drive(self, cmd, factor):
        """Seguir pessoa: giro CONTINUO na direcao da pessoa (cmd None = parar).

        Um comando so mantem o motor girando (PtzDriver); o temporizador e
        so sinal de vida e supressao do detector de movimento de cena --
        repetir o comando na rede era o que picotava o movimento."""
        if cmd is None:
            if hasattr(self, "_drive_timer"):
                self._drive_timer.stop()
            self._drive_cmd = None
            self.ptz.send("STOP")
            return
        real = self._ptz_cmd(cmd)
        self._drive_cmd, self._drive_factor = real, factor
        self.ptz.send(real, factor)
        if not hasattr(self, "_drive_timer"):
            self._drive_timer = QTimer(self)
            self._drive_timer.setInterval(500)
            self._drive_timer.timeout.connect(self._drive_heartbeat)
        self._drive_timer.start()
        self.motion.suppress(time.monotonic(), 1.2)   # a camera andando nao e movimento de cena

    def _drive_heartbeat(self):
        if getattr(self, "_drive_cmd", None):
            self.ptz.send(self._drive_cmd, self._drive_factor)   # sinal de vida (deduplicado)
            self.motion.suppress(time.monotonic(), 1.2)

    def _draw_overlay(self, pm):
        ov = self._overlay
        if ov is None or not self.btn_track.isChecked() or time.monotonic() - ov[2] > 1.5:
            return
        boxes, target, _ = ov
        p = QPainter(pm)
        W, H = pm.width(), pm.height()
        p.setPen(QPen(QColor(150, 150, 150), 1))
        for b in boxes:
            p.drawRect(int(b[0] * W), int(b[1] * H), int((b[2] - b[0]) * W), int((b[3] - b[1]) * H))
        if target is not None:
            p.setPen(QPen(QColor(60, 220, 90), 3))
            p.drawRect(int(target[0] * W), int(target[1] * H), int((target[2] - target[0]) * W), int((target[3] - target[1]) * H))
        p.setPen(QPen(QColor(255, 255, 255, 140), 1))   # mira no centro do quadro
        p.drawLine(W // 2 - 10, H // 2, W // 2 + 10, H // 2)
        p.drawLine(W // 2, H // 2 - 10, W // 2, H // 2 + 10)
        p.end()

    def _sync_audio_text(self, on):
        self.btn_audio.setText("🔊 Áudio: LIGADO" if on else "🔇 Áudio: desligado")

    def _audio_toggled(self, on):
        self._sync_audio_text(on)
        self.cam.audio_on = on
        self.session.audio.set_enabled(on)
        self.configChanged.emit(self)
        self.audioToggled.emit(self, on)

    def force_audio(self, on):
        """Outra camera assumiu o som: desliga esta sem avisar de volta."""
        self.btn_audio.blockSignals(True)
        self.btn_audio.setChecked(on)
        self.btn_audio.blockSignals(False)
        self._sync_audio_text(on)
        self.cam.audio_on = on
        self.session.audio.set_enabled(on)

    def _sync_auto_text(self, on):
        self.btn_auto.setText("Mov.: LIGADO" if on else "Mov.: desligado")

    def _sync_ptz_text(self, on):
        self.btn_ptz.setText("PTZ: LIGADO" if on else "PTZ: desligado")

    def _ptz_toggled(self, on):
        self._sync_ptz_text(on)
        self.ptz_box.setVisible(on)

    def _auto_toggled(self, on):
        self._sync_auto_text(on)
        self.cam.auto_rec_motion = on
        self.configChanged.emit(self)
        log.info("[%s] gravar ao detectar movimento: %s", self.cam.name, "ligado" if on else "desligado")

    # --- menu ---
    def _menu(self):
        m = QMenu(self)
        m.addAction("Ampliar / voltar à grade", lambda: self.focusRequested.emit(self))
        m.addAction("Reconectar", self._reconnect)
        m.addAction("Diagnóstico da câmera…", self._diagnostic)
        m.addAction("Renomear…", self._rename)
        m.addAction("Alterar senha…", self._change_password)
        sens = m.addMenu("Sensibilidade ao movimento")
        for key, label in SENS_LABELS:
            a = sens.addAction(label, lambda k=key: self._set_sens(k))
            a.setCheckable(True)
            a.setChecked(self.cam.motion_sens == key)
        pm = m.addMenu("Endereço ONVIF do PTZ")
        for key, label in (("auto", "Automático"), ("deviceio", "deviceio_service"), ("ptz", "ptz_service")):
            a = pm.addAction(label, lambda k=key: self._set_ptz_path(k))
            a.setCheckable(True)
            a.setChecked(self.cam.onvif_ptz_path == key)
        rm = m.addMenu("Modo de movimento do PTZ")
        for key, label in (("onvif", "ONVIF contínuo — padrão (funciona)"),
                           ("absoluto", "ONVIF absoluto (ir até a borda)"),
                           ("relativo", "ONVIF relativo (deslocar uma tela)"),
                           ("rtsp_exp", "RTSP ptzCmd (experimental)")):
            a = rm.addAction(label, lambda k=key: self._set_ptz_route(k))
            a.setCheckable(True)
            a.setChecked(getattr(self.cam, "ptz_route", "onvif") == key)
        inv = m.addAction("Inverter setas (câmera de cabeça para baixo)", self._toggle_invert)
        inv.setCheckable(True)
        inv.setChecked(self.cam.ptz_invert)
        m.addSeparator()
        m.addAction("Remover da grade", lambda: self.removeRequested.emit(self))
        m.exec(self.btn_menu.mapToGlobal(self.btn_menu.rect().bottomLeft()))

    def _reconnect(self):
        self.stop()
        self.start()

    def _rename(self):
        name, ok = QInputDialog.getText(self, "Renomear", "Nome da câmera:", text=self.cam.name)
        if ok and name.strip():
            self.cam.name = name.strip()
            self.title.setText(self.cam.name)
            self.configChanged.emit(self)

    def _change_password(self):
        pw, ok = QInputDialog.getText(
            self, "Senha", f"Nova senha de {self.cam.name}:", QLineEdit.Password)
        if not ok:
            return
        self.store.set_password(self.cam, pw)
        self.ptz.reset()
        self.cam.auth_failed = False
        self.configChanged.emit(self)
        self._reconnect()

    def _diagnostic(self):
        from .diag_dialog import DiagnosticDialog
        DiagnosticDialog(self.cam.host, self.cam.port, self, self.cam.onvif_port,
                         self.cam.user, self.store.password(self.cam)).show()

    def _set_ptz_path(self, key):
        self.cam.onvif_ptz_path = key
        self.ptz.reset()
        self.configChanged.emit(self)

    def _set_ptz_route(self, key):
        self.cam.ptz_route = key
        self.ptz.reset()
        self.ptz_info.setText(f"modo PTZ: {key} — teste segurando a seta")
        self.configChanged.emit(self)

    def _toggle_invert(self):
        self.cam.ptz_invert = not self.cam.ptz_invert
        self.configChanged.emit(self)

    def _set_sens(self, key):
        self.cam.motion_sens = key
        self.motion.set_sensitivity(key)
        self.configChanged.emit(self)
