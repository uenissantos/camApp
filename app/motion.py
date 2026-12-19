"""Deteccao de movimento por software (diferenca entre quadros reduzidos).

Funciona com qualquer camera, sem depender do sensor dela (o evento de
movimento nativo nao e confiavel nessas firmwares). Compara o quadro atual com
o de 0,25 s e o de 0,5 s atras (pega movimento lento e rapido).
"""

from collections import deque

import numpy as np

SENSITIVITY = {"low": 0.02, "medium": 0.008, "high": 0.003}  # fracao de pixels mudados
PIXEL_DELTA = 18        # diferenca de brilho para um pixel contar como mudado
MIN_PIXELS = 12         # abaixo disso e ruido de compressao
GLOBAL_CHANGE = 0.6     # acima disso e luz/IR trocando, nao movimento
SIZE = (160, 90)        # tamanho da imagem analisada (largura, altura)


class MotionDetector:
    def __init__(self, sensitivity="medium", hold=6.0):
        self.threshold = SENSITIVITY.get(sensitivity, SENSITIVITY["medium"])
        self.hold = hold
        self.hist = deque(maxlen=2)
        self.moving = False
        self.last_move = 0.0
        self.level = 0.0  # % de pixels que mudaram no ultimo quadro (para o medidor)
        self.quiet_until = 0.0  # camera em movimento (PTZ): a imagem toda anda, nao e movimento de cena

    def set_sensitivity(self, sensitivity):
        self.threshold = SENSITIVITY.get(sensitivity, SENSITIVITY["medium"])

    def suppress(self, now, secs):
        """A camera vai se mexer: ignora diferencas por `secs` e recomeca a comparacao depois."""
        self.quiet_until = max(self.quiet_until, now + secs)
        self.hist.clear()

    def feed(self, gray, now):
        """gray: array uint8 HxW. Devolve (em_movimento, comecou_agora)."""
        g = gray.astype(np.int16)
        if now < self.quiet_until:
            self.hist.clear()
            self.hist.append(g)
            self.level = 0.0
            was = self.moving
            if was:
                # a camera esta girando (seguindo pessoa/setas): o movimento de cena
                # continua, so nao da para medir. Congelar o relogio aqui fazia a
                # gravacao fechar no meio e fragmentar em videos de ~20 s.
                self.last_move = now
            self.moving = self.last_move > 0 and (now - self.last_move) < self.hold
            return self.moving, (self.moving and not was)
        level, count = 0.0, 0
        for old in {id(o): o for o in self.hist if o.shape == gray.shape}.values():
            n = int((np.abs(g - old) > PIXEL_DELTA).sum())
            frac = n / g.size
            if frac < GLOBAL_CHANGE and frac > level:
                level, count = frac, n
        self.level = level
        self.hist.append(g)
        if level >= self.threshold and count >= MIN_PIXELS:
            self.last_move = now
        was = self.moving
        self.moving = self.last_move > 0 and (now - self.last_move) < self.hold
        return self.moving, (self.moving and not was)
