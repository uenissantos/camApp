"""Player de video via PyAV (FFmpeg empacotado). Usado no Windows.

Decodifica os access units HEVC (ou H.264, perfil RTSP padrao) direto, sem
container, entao tambem nao precisa de DESCRIBE nem de GStreamer.
"""

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage


import numpy as _np


class VideoPlayer(QObject):
    frameReady = Signal(QImage)
    error = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._codec = None
        self._av = None
        self.max_w = 0              # largura maxima de saida (0 = original)
        self.native_size = (0, 0)   # tamanho real do video da camera
        self.pushed = 0   # AUs entregues ao decoder
        self.outputs = 0  # quadros que sairam dele
        self.errors = 0

    def start(self, codec="hevc"):
        if self._codec is not None:
            return
        try:
            import av  # import tardio: so carrega quando vai usar
        except ImportError as e:  # pragma: no cover
            self.error.emit(f"PyAV nao instalado: {e}")
            return
        self._av = av
        self._codec = av.CodecContext.create(codec, "r")
        try:
            # sem isso o FFmpeg decodifica HEVC/H.264 1080p numa thread so: no PC
            # fraco a fila enche, quadros sao descartados ate o proximo keyframe
            # e a imagem fica travando/quadriculada
            self._codec.thread_count = 0        # 0 = quantas o processador tiver
            self._codec.thread_type = "FRAME"
        except Exception:  # noqa: BLE001
            pass

    def stop(self):
        self._codec = None

    def push(self, annexb, pts_us):
        if self._codec is None or not annexb:
            return
        self.pushed += 1
        try:
            pkt = self._av.Packet(annexb)
            pkt.pts = pts_us
            pkt.dts = pts_us
            for frame in self._codec.decode(pkt):
                self.native_size = (frame.width, frame.height)
                mw = self.max_w
                if mw and frame.width > mw:
                    h = max(2, int(frame.height * mw / frame.width) // 2 * 2)
                    arr = frame.reformat(width=mw, height=h, format="rgb24", interpolation="AREA").to_ndarray()
                else:
                    arr = frame.to_ndarray(format="rgb24")
                arr = _np.ascontiguousarray(arr)  # reformat pode devolver linhas com padding
                h, w = arr.shape[0], arr.shape[1]
                img = QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy()
                self.outputs += 1
                self.frameReady.emit(img)
        except RuntimeError:
            return  # o player ja foi destruido (app fechando)
        except Exception as e:  # noqa: BLE001
            self.errors += 1
            try:
                self.error.emit(f"decode: {e}")
            except RuntimeError:
                pass
