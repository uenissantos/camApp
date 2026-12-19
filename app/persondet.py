"""Detector de pessoas offline: YOLOX-nano (ONNX, 3,6 MB, licenca Apache-2.0) via OpenCV DNN.

Devolve caixas (x0, y0, x1, y1, confianca) em pixels da imagem recebida. So a classe
"pessoa" (COCO 0). Roda em CPU; ~30-80 ms por quadro 416x416.
"""

import os
import sys

import numpy as np

try:
    import cv2
except ImportError:  # opcional: sem OpenCV o rastreamento fica indisponivel
    cv2 = None

_BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODEL_PATH = os.path.join(_BASE, "models", "yolox_nano.onnx")  # _MEIPASS = dentro do .exe
INPUT = 416
STRIDES = (8, 16, 32)


def available():
    return cv2 is not None and os.path.exists(MODEL_PATH)


def _grids():
    xs, ss = [], []
    for s in STRIDES:
        n = INPUT // s
        gy, gx = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        xs.append(np.stack((gx, gy), -1).reshape(-1, 2))
        ss.append(np.full((n * n, 1), s))
    return np.concatenate(xs).astype(np.float32), np.concatenate(ss).astype(np.float32)


class PersonDetector:
    def __init__(self, model_path=MODEL_PATH, conf=0.35, nms=0.45):
        if cv2 is None:
            raise RuntimeError("OpenCV não instalado (pip install opencv-python-headless)")
        self.net = cv2.dnn.readNetFromONNX(model_path)
        self.conf, self.nms = conf, nms
        self.grid, self.stride = _grids()

    def detect(self, bgr):
        """bgr: imagem HxWx3 uint8. Devolve [(x0, y0, x1, y1, score)] ordenado por score."""
        h, w = bgr.shape[:2]
        r = min(INPUT / h, INPUT / w)
        nh, nw = int(h * r), int(w * r)
        canvas = np.full((INPUT, INPUT, 3), 114, np.uint8)
        canvas[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = canvas.astype(np.float32).transpose(2, 0, 1)[None]    # YOLOX: BGR, sem normalizar
        self.net.setInput(blob)
        out = self.net.forward()[0]                                  # (3549, 85)
        xy = (out[:, :2] + self.grid) * self.stride
        wh = np.exp(out[:, 2:4]) * self.stride
        score = out[:, 4] * out[:, 5]                                # objectness * P(pessoa)
        keep = score >= self.conf
        if not keep.any():
            return []
        xy, wh, score = xy[keep], wh[keep], score[keep]
        boxes = np.concatenate([xy - wh / 2, wh], axis=1) / r        # x, y, w, h na imagem original
        idx = cv2.dnn.NMSBoxes(boxes.tolist(), score.tolist(), self.conf, self.nms)
        res = []
        for i in np.array(idx).reshape(-1):
            x, y, bw, bh = boxes[i]
            res.append((float(max(0, x)), float(max(0, y)), float(min(w, x + bw)), float(min(h, y + bh)), float(score[i])))
        return sorted(res, key=lambda b: -b[4])
