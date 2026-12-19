"""Leitor RTSP generico por URL (PyAV/FFmpeg): H.264/H.265, qualquer caminho."""

import re
import threading
import time
from urllib.parse import quote

from PySide6.QtGui import QImage

PROFILE_URL = "url"


class UrlReader(threading.Thread):
    """RTSP por URL via PyAV (H.264/H.265, qualquer caminho). Nao repete apos 401."""

    def __init__(self, url, password, on_frame, on_state):
        super().__init__(daemon=True, name="url-reader")
        self.url, self.password = url, password
        self.on_frame, self.on_state = on_frame, on_state
        self._running = False
        self.codec = None

    @property
    def alive(self):
        return self.is_alive()

    def start(self):
        self._running = True
        super().start()

    def stop(self):
        self._running = False

    def _mask(self, text):
        # esconde usuario:senha da URL (crua ou codificada) em qualquer mensagem
        text = re.sub(r"(rtsp://)[^@/\s]*@", r"\1***@", str(text))
        for variant in {self.password, quote(self.password, safe="")}:
            if variant:
                text = text.replace(variant, "***")
        return text

    def run(self):
        import av
        delay = 2
        while self._running:
            self.on_state("connecting", "Conectando (RTSP por URL)…")
            try:
                opts = {"rtsp_transport": "tcp", "fflags": "nobuffer", "flags": "low_delay"}
                with av.open(self.url, options=opts, timeout=(6.0, 6.0)) as box:
                    stream = box.streams.video[0]
                    self.codec = stream.codec_context.name
                    self.on_state("connecting", f"Aguardando vídeo ({self.codec})…")
                    for frame in box.decode(stream):
                        if not self._running:
                            return
                        arr = frame.to_ndarray(format="rgb24")
                        h, w = arr.shape[:2]
                        self.on_frame(QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy())
                        delay = 2
            except Exception as e:  # noqa: BLE001
                if not self._running:
                    return
                msg = self._mask(e)
                if "401" in msg or "nauthorized" in msg:
                    # nao repete: camera pode bloquear a conta por senha errada
                    self.on_state("auth_failed", "Usuário/senha recusados (não vou repetir)")
                    return
                if "404" in msg or "Not Found" in msg:
                    self.on_state("not_found", "Caminho RTSP não existe nesta câmera (404)")
                    return
                self.on_state("reconnecting", f"{msg[:120]} — nova tentativa em {delay}s")
            end = time.time() + delay
            while self._running and time.time() < end:
                time.sleep(0.2)
            delay = min(delay * 2, 30)
