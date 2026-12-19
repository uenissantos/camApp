"""Gravacao em MP4 fragmentado: video sem re-encode (H.264/H.265) + audio AAC.

Os access units da camera (Annex-B) vao direto para o container. O audio G.711 da
camera e codificado em AAC mono (universal: toca em qualquer player). MP4
fragmentado (frag_keyframe+empty_moov): se o PC desligar no meio, o arquivo ate
ali continua tocando.

Sincronismo: o zero do arquivo e o primeiro keyframe. O audio chega com o instante
(us) ja alinhado a linha do tempo do video; falhas (pacotes perdidos) viram
silencio e sobreposicoes sao descartadas, entao o som nunca sai do lugar.
"""

import logging
import os
from fractions import Fraction

import av
import numpy as np

log = logging.getLogger("cameras")

TB = Fraction(1, 90000)
FLAGS = "frag_keyframe+empty_moov+default_base_moof"
AUDIO_BITRATE = 64000
DRIFT_TOLERANCE = 0.08    # s: diferencas menores que isso nao sao corrigidas


class Recorder:
    def __init__(self, path, codec, extradata, width=1920, height=1080, audio_rate=0):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = str(path)
        self.frames = 0
        self.audio_samples = 0      # amostras de audio efetivamente gravadas (inclui silencio)
        self.failed = False
        self._t0 = None
        self._last = -1
        self._out = av.open(self.path, "w", format="mp4", options={"movflags": FLAGS})
        self._st = self._out.add_stream(codec, rate=25)
        self._st.width, self._st.height = int(width) or 1920, int(height) or 1080
        self._st.codec_context.extradata = extradata  # SPS/PPS(/VPS) em Annex-B
        self._st.time_base = TB
        # audio (opcional): a faixa tem que existir antes do primeiro pacote
        self._ast = self._rs = None
        self._arate = int(audio_rate)          # taxa que chega da camera (8/16 kHz)
        self._orate = max(16000, self._arate)  # AAC a 8 kHz soa abafado/ruim em qualquer player
        if self._arate:
            try:
                self._ast = self._out.add_stream("aac", rate=self._orate)
                self._ast.layout = "mono"
                self._ast.bit_rate = AUDIO_BITRATE
                self._rs = av.AudioResampler(format="fltp", layout="mono", rate=self._orate, frame_size=1024)
            except Exception as e:  # noqa: BLE001
                log.info("gravacao sem audio (encoder AAC indisponivel: %s)", e)
                self._ast = self._rs = None
        self._apos = 0              # amostras de audio ja escritas (relogio do audio)

    @property
    def has_audio(self):
        return self._ast is not None

    def write(self, annexb, pts_us, key):
        if self.failed:
            return
        if self._t0 is None:
            if not key:
                return  # o arquivo so comeca num keyframe
            self._t0 = pts_us
        ts = max((pts_us - self._t0) * 9 // 100, self._last + 1)
        try:
            pkt = av.Packet(annexb)
            pkt.stream = self._st
            pkt.pts = pkt.dts = ts
            pkt.time_base = TB
            try:
                pkt.is_keyframe = bool(key)
            except Exception:  # noqa: BLE001  (PyAV sem setter)
                pass
            self._out.mux(pkt)
            self._last = ts
            self.frames += 1
        except Exception:  # noqa: BLE001
            self.failed = True

    # --- audio ---
    def _encode(self, samples):
        fr = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate = self._arate
        fr.pts = self._apos
        fr.time_base = Fraction(1, self._arate)
        self._apos += len(samples)
        for f in self._rs.resample(fr):
            for pkt in self._ast.encode(f):
                self._out.mux(pkt)

    def write_audio(self, pcm, pts_us):
        """pcm: bytes int16 mono na taxa do gravador; pts_us: instante na linha do tempo do video."""
        if self._ast is None or self._t0 is None or self.failed:
            return   # sem audio, ou o video ainda nao comecou (zero = 1o keyframe)
        x = np.frombuffer(pcm, "<i2")
        start = round((pts_us - self._t0) * self._arate / 1_000_000)   # amostra onde este trecho comeca
        if start + len(x) <= 0:
            return                       # inteiro antes do inicio do arquivo
        if start < 0:                    # comeca antes: corta o excesso
            x, start = x[-start:], 0
        try:
            drift = start - self._apos
            if drift > DRIFT_TOLERANCE * self._arate:
                self._encode(np.zeros(drift, np.int16))     # pacotes perdidos: preenche com silencio
            elif drift < -DRIFT_TOLERANCE * self._arate:
                return                                      # atrasado/duplicado: descarta
            self._encode(np.ascontiguousarray(x))
            self.audio_samples = self._apos
        except Exception as e:  # noqa: BLE001
            log.info("audio da gravacao falhou (%s); segue so com video", e)
            self._ast = self._rs = None

    def close(self):
        if self._ast is not None:
            try:
                for f in self._rs.resample(None):
                    for pkt in self._ast.encode(f):
                        self._out.mux(pkt)
                for pkt in self._ast.encode(None):
                    self._out.mux(pkt)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._out.close()
        except Exception:  # noqa: BLE001
            pass
        if self.frames == 0:
            try:
                os.remove(self.path)
            except OSError:
                pass
        return self.frames
