"""Detecta pessoas numa thread propria (a inferencia leva dezenas de ms): a tela nunca trava."""

import queue
import threading

from PySide6.QtCore import QObject, Signal


class TrackWorker(QObject):
    result = Signal(list, int, int, float, object)   # caixas, largura, altura, instante do quadro, quadro BGR
    failed = Signal(str)

    def __init__(self, factory, parent=None):
        super().__init__(parent)
        self._factory = factory
        self._det = None
        self._q = queue.Queue(maxsize=1)
        self.busy = False
        threading.Thread(target=self._loop, daemon=True, name="track").start()

    def submit(self, bgr, t):
        if self.busy:
            return False
        self.busy = True
        self._q.put((bgr, t))
        return True

    def close(self):
        self._q.put(None)

    def _loop(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            bgr, t = item
            try:
                if self._det is None:
                    self._det = self._factory()
                boxes = self._det.detect(bgr)
            except Exception as e:  # noqa: BLE001
                self.busy = False
                self.failed.emit(f"{type(e).__name__}: {e}")
                continue
            self.busy = False
            try:
                self.result.emit(boxes, bgr.shape[1], bgr.shape[0], t, bgr)
            except RuntimeError:
                return  # a janela ja foi destruida
