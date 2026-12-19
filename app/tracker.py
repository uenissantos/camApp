"""Controlador de rastreamento de pessoa para cameras PTZ (Yoosee).

Movimento CONTINUO (v3): enquanto a pessoa esta fora do centro, o motor fica
girando direto na direcao dela -- sem o ciclo antigo de pulso -> para ->
espera assentar -> detecta, que fazia a camera andar em passinhos e perder
a pessoa. A cada deteccao nova (mesmo com a camera em movimento) a direcao
e a velocidade sao reajustadas: longe do centro gira na velocidade cheia,
perto do centro desacelera (fator de velocidade), centralizou para.

Logica pura (sem Qt): o relogio e o comando sao injetados, entao e testavel.
drive(cmd, factor): comeca/mantem o giro em cmd com a fracao `factor` da
velocidade; drive(None, 0) para. Repetir o mesmo cmd nao manda nada para a
camera (quem deduplica e o PtzDriver).
"""

from dataclasses import dataclass

import numpy as np

try:
    import cv2
except ImportError:  # sem OpenCV: so posicao (sem aparencia)
    cv2 = None


@dataclass
class TrackParams:
    dead_x: float = 0.05        # faixa central (fracao da largura) em que a pessoa conta como centralizada
    dead_y: float = 0.08
    aim_y: float = 0.40         # mira na parte de cima do corpo (0 = topo da caixa, 1 = pes)
    target_y: float = 0.45      # onde na imagem queremos esse ponto
    slow_from: float = 0.35     # erro (fracao da imagem) a partir do qual gira na velocidade cheia
    min_factor: float = 0.35    # velocidade minima perto do centro (fracao da configurada)
    lost_stop: float = 1.0      # s sem ver a pessoa girando -> para (nao gira as cegas)
    lost_after: float = 6.0     # s sem ver ninguem -> "procurando"
    min_score: float = 0.40
    min_height: float = 0.10    # ignora caixas menores que isso (fracao da altura): falsos positivos/longe demais
    min_shift: float = 0.015    # deslocamento minimo esperado na janela; menos = nao andou
    stuck_window: float = 2.5   # s girando sem progresso antes de contar uma tentativa frustrada
    block_secs: float = 4.0     # fim de curso/sem resposta: nao insiste nessa direcao por este tempo
    appearance_w: float = 1.0   # peso da aparencia (cor da roupa) para manter a mesma pessoa
    distance_w: float = 0.8     # peso da distancia a posicao prevista


class PersonTracker:
    def __init__(self, drive, params=None):
        """drive(cmd, factor): gira continuo em cmd (None = parar)."""
        self.drive = drive
        self.p = params or TrackParams()
        self.state = "off"      # off | searching | centered | following | limit
        self.target = None      # centro (x, y) normalizado da ultima pessoa seguida
        self.busy_until = 0.0   # pausa por uso manual das setas
        self.last_seen = -1e9
        self.driving = None     # direcao girando agora (None = parado)
        self.factor = 0.0
        self.damp = 1.0
        self.signature = None       # histograma de cor da pessoa seguida
        self.scale = 0.45           # quanto a cena anda (fracao da imagem) por segundo girando (aprendido)
        self.stuck = 0
        self.blocked = {}           # cmd -> instante ate o qual nao insistir
        self.warn = ""
        self._win = None            # (cmd, inicio, posicao no inicio) p/ medir progresso

    def reset(self):
        self._stop()
        self.state, self.target, self.damp = "searching", None, 1.0
        self.signature, self.stuck, self.blocked, self.warn, self._win = None, 0, {}, "", None

    def pause(self, now, secs):
        """Alguem mexeu na camera (setas): para de girar e nao compete com o usuario."""
        self._stop()
        self.busy_until = max(self.busy_until, now + secs)

    def stop(self):
        self._stop()
        self.state = "off"

    def _stop(self):
        if self.driving is not None:
            self.driving, self.factor, self._win = None, 0.0, None
            self.drive(None, 0.0)

    def _go(self, cmd, factor, now, pos):
        if cmd != self.driving:
            if self.driving is not None:
                opposite = {"LEFT": "RIGHT", "RIGHT": "LEFT", "UP": "DOWN", "DOWN": "UP"}
                if opposite[cmd] == self.driving:      # passou do ponto: amortece
                    self.damp = max(0.4, self.damp * 0.6)
            self._win = (cmd, now, pos)
        self.driving, self.factor = cmd, factor
        self.drive(cmd, factor)

    @staticmethod
    def _signature(frame, b):
        """Histograma de cor (H x S) do tronco da caixa; None sem OpenCV/quadro."""
        if cv2 is None or frame is None:
            return None
        x0, y0, x1, y1 = (int(max(0, v)) for v in b[:4])
        bw, bh = x1 - x0, y1 - y0
        crop = frame[y0 + int(bh * 0.10):y0 + int(bh * 0.65), x0 + int(bw * 0.2):x1 - int(bw * 0.2)]
        if crop.size == 0:
            return None
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [12, 6], [0, 180, 0, 256])
        return cv2.normalize(hist, hist, 1, 0, cv2.NORM_L1).astype(np.float32)

    def _predicted(self):
        """Onde a pessoa seguida deve aparecer agora (ela anda pouco entre quadros)."""
        return self.target

    def _choose(self, cand, w, h, frame=None):
        def center(b):
            return ((b[0] + b[2]) / 2 / w, (b[1] + b[3]) / 2 / h)
        if self.target is None:
            return max(cand, key=lambda b: b[4] * (b[2] - b[0]) * (b[3] - b[1])), 0.0   # a maior/mais certa
        px, py = self._predicted()
        p = self.p

        def cost(b):
            c = center(b)
            d = ((c[0] - px) ** 2 + (c[1] - py) ** 2) ** 0.5
            app = 0.0
            if self.signature is not None and cv2 is not None and frame is not None:
                sig = self._signature(frame, b)
                if sig is not None:
                    app = float(cv2.compareHist(self.signature, sig, cv2.HISTCMP_BHATTACHARYYA))  # 0 igual .. 1 diferente
            return p.appearance_w * app + p.distance_w * d
        best = min(cand, key=cost)
        return best, cost(best)

    @staticmethod
    def _merge(cand):
        """Une caixas que se sobrepoem muito (metades da mesma pessoa) numa so, a inteira."""
        out = []
        for b in sorted(cand, key=lambda b: -b[4]):
            for i, o in enumerate(out):
                ix = max(0.0, min(b[2], o[2]) - max(b[0], o[0]))
                iy = max(0.0, min(b[3], o[3]) - max(b[1], o[1]))
                inter = ix * iy
                menor = min((b[2] - b[0]) * (b[3] - b[1]), (o[2] - o[0]) * (o[3] - o[1]))
                if menor > 0 and inter / menor > 0.35:
                    out[i] = (min(b[0], o[0]), min(b[1], o[1]), max(b[2], o[2]), max(b[3], o[3]),
                              max(b[4], o[4]))
                    break
            else:
                out.append(tuple(b))
        return out

    def _check_progress(self, cx, cy, now):
        """Girando ha um tempo: a pessoa esta vindo para o centro? Aprende a
        escala e detecta fim de curso (gira, gira e nada anda)."""
        if self.driving is None or self._win is None:
            return
        cmd, t0, (ox, oy) = self._win
        if cmd != self.driving or now - t0 < self.p.stuck_window:
            return
        horiz = cmd in ("LEFT", "RIGHT")
        moved = ((cx - ox) if horiz else (cy - oy)) * (-1 if cmd in ("RIGHT", "DOWN") else 1)
        # moved > 0 = a cena andou no sentido esperado (oposto ao da camera)
        if moved < self.p.min_shift:
            self.stuck += 1
            if self.stuck >= 3:
                self.blocked[cmd] = now + self.p.block_secs
                self.warn = "limite do movimento ou a câmera não respondeu"
                self._stop()
                self.state = "limit"
        else:
            self.stuck, self.warn = 0, ""
            self.scale = max(0.05, min(2.0, 0.7 * self.scale + 0.3 * (moved / max(now - t0, 0.1))))
        self._win = (cmd, now, (cx, cy))

    def update(self, boxes, w, h, t_frame, now, frame=None):
        """boxes: [(x0, y0, x1, y1, score)] em pixels de uma imagem w x h capturada em t_frame.
        frame: a mesma imagem (BGR) para reconhecer a pessoa pela cor. Devolve
        {"state", "box", ...} com a caixa escolhida normalizada (ou None)."""
        p = self.p
        if self.state == "off":
            self.state = "searching"
        if now < self.busy_until:               # usuario nas setas: nao compete
            return {"state": self.state, "box": None, "ignored": True}
        cand = [b for b in boxes if b[4] >= p.min_score and (b[3] - b[1]) / h >= p.min_height]
        cand = self._merge(cand)   # detector as vezes parte a pessoa em duas caixas: une as que se sobrepoem
        if not cand:
            if self.driving is not None and now - self.last_seen > p.lost_stop:
                self._stop()                    # perdeu de vista girando: nao gira as cegas
            if now - self.last_seen > p.lost_after:
                self.state, self.target, self.signature = "searching", None, None
            return {"state": self.state, "box": None}
        b, _ = self._choose(cand, w, h, frame)
        self.last_seen = now
        cx = (b[0] + b[2]) / 2 / w
        cy = (b[1] + b[3]) / 2 / h
        sig = self._signature(frame, b)
        if sig is not None:
            self.signature = sig if self.signature is None else (0.8 * self.signature + 0.2 * sig)
        self._check_progress(cx, cy, now)
        self.target = (cx, cy)
        box = (b[0] / w, b[1] / h, b[2] / w, b[3] / h)
        # caixa encostada na borda = pessoa cortada: o centro de verdade esta alem
        # do centro visivel; sem isso a camera para com metade da pessoa fora
        bw = (b[2] - b[0]) / w
        if b[0] <= 2:
            cx -= 0.30 * bw
        if b[2] >= w - 2:
            cx += 0.30 * bw
        ex = cx - 0.5
        ey = (b[1] + p.aim_y * (b[3] - b[1])) / h - p.target_y
        off_x, off_y = abs(ex) > p.dead_x, abs(ey) > p.dead_y
        if not off_x and not off_y:
            self._stop()
            self.state, self.stuck, self.warn = "centered", 0, ""
            self.damp = min(1.0, self.damp + 0.2)
            return {"state": self.state, "box": box}
        # um eixo por vez (algumas cameras so movem um): o de maior erro relativo
        horizontal = off_x and (not off_y or abs(ex) / p.dead_x >= abs(ey) / p.dead_y)
        if horizontal:
            cmd, err = ("RIGHT" if ex > 0 else "LEFT"), abs(ex)
        else:
            cmd, err = ("DOWN" if ey > 0 else "UP"), abs(ey)
        if self.blocked.get(cmd, 0) > now:      # sem progresso nessa direcao: nao insiste
            self._stop()
            self.state = "limit"
            return {"state": self.state, "box": box, "warn": self.warn}
        # velocidade proporcional ao erro: longe gira cheio, perto desacelera
        # para nao passar do ponto; se nao andou, insiste mais forte
        factor = max(p.min_factor, min(1.0, err / p.slow_from)) * self.damp
        factor = min(1.0, factor * (1.0 + 0.5 * self.stuck))
        self.state = "following"
        self._go(cmd, round(factor, 2), now, (cx, cy))
        return {"state": self.state, "box": box, "cmd": cmd, "factor": self.factor}
