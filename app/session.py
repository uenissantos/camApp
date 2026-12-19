"""Uma camera: cliente (RTSP/DVRIP/URL) -> DecodeWorker -> player -> quadro.

Alem de mostrar o video, guarda o ultimo GOP (pre-gravacao) e grava os access
units direto em MP4 quando pedido.
"""

import logging
import threading
import time
from urllib.parse import quote

import numpy as np

from PySide6.QtCore import QObject, Qt, Signal

from yoofree.dvrip import PROFILE_DVRIP
from yoofree.dvrip_live import MAIN, DvripLiveClient
from yoofree.hevc import HevcDepacketizer
from yoofree.player import DecodeWorker, create_player
from yoofree.rtsp import (
    PASSWORD_MARKER, PROFILE_RTSP, PROFILE_YOOSEE, RtspClient, fill_password,
)

from .audio import AudioOut, G711Decoder, clean_pcm
from .recorder import Recorder
from .urlreader import PROFILE_URL, UrlReader

log = logging.getLogger("cameras")

GOP_MAX = 750  # ~30 s a 25 fps; mais que isso nao ha ponto de inicio confiavel
PARAM_TYPES = {"h264": (7, 8), "hevc": (32, 33, 34)}


def nal_type(codec, nal):
    return nal[0] & 0x1F if codec == "h264" else (nal[0] >> 1) & 0x3F


class Session(QObject):
    frameAvailable = Signal()
    state = Signal(str, str)        # (kind, msg)
    _codecKnown = Signal(int, str)

    def __init__(self):
        super().__init__()
        self.player = create_player()
        self.player.frameReady.connect(self._on_decoded, Qt.DirectConnection)
        self.player.error.connect(lambda m: self.state.emit("error", m))
        self._codecKnown.connect(self._on_codec)
        self.audio = AudioOut()
        self.client = None
        self.worker = None
        self.codec = None
        self.profile = None
        self._gen = 0
        self._lock = threading.Lock()
        self._latest = None
        self._pending = False
        self.aus = 0
        self.frames = 0
        self.keys = 0
        # gravacao
        self._rec_lock = threading.Lock()
        self._rec = None
        self._params = {}
        self._gop = []
        self._gop_key = False
        self._au_codec = None
        self._last_vpts = 0          # instante (us) do ultimo quadro de video recebido
        self._a_rate = 0             # taxa do audio da camera (8000/16000), deduzida pelos timestamps
        self._a_last_ts = None
        self._a_base = None          # (ts RTP do audio, instante do video) para alinhar as duas linhas do tempo
        self._a_buf = []             # (pcm, instante): pre-gravacao do audio, acompanha o GOP do video
        self._a_seen = 0.0           # quando chegou o ultimo pacote de audio
        self._a_decoder = G711Decoder()  # lei (A/mu) e taxa calibradas, som e gravacao iguais
        self._a_clean = {}           # estado da limpeza do audio gravado

    # --- ciclo de vida ---
    @property
    def connected(self):
        return self.client is not None

    @property
    def recording(self):
        return self._rec is not None

    @property
    def recording_audio(self):
        """A gravacao em andamento esta levando o audio junto?"""
        return self._rec is not None and self._rec.has_audio

    @property
    def can_record(self):
        return self.profile != PROFILE_URL

    @property
    def native_size(self):
        return getattr(self.player, "native_size", (0, 0))

    def stats(self):
        w, pl = self.worker, self.player
        return (f"AUs={self.aus} keyframes={self.keys} descartados_fila={getattr(w, 'dropped', '-')} "
                f"ao_decoder={getattr(pl, 'pushed', '-')} saiu_do_decoder={getattr(pl, 'outputs', '-')} "
                f"erros_decoder={getattr(pl, 'errors', '-')} quadros_na_tela={self.frames} codec={self.codec}")

    def start(self, host, port, profile, password, allow_empty, user="admin", path=""):
        self.stop()
        gen = self._gen
        self.profile = profile
        self.aus = self.frames = self.keys = 0
        if profile == PROFILE_URL:
            p = "/" + path.lstrip("/")
            auth = f"{quote(user, safe='')}:{quote(password, safe='')}@" if password else ""
            self.client = UrlReader(
                f"rtsp://{auth}{host}:{port}{p}", password, self._on_decoded,
                lambda kind, msg, g=gen: self._on_state(g, kind, msg))
            self.client.start()
            return
        self.worker = DecodeWorker(self.player, host)
        cb = dict(
            on_access_unit=lambda nals, pts, g=gen: self._on_au(g, nals, pts),
            on_state=lambda kind, msg, g=gen: self._on_state(g, kind, msg),
            on_codec=lambda codec, g=gen: self._codecKnown.emit(g, codec),
        )
        if profile == PROFILE_DVRIP:
            self.client = DvripLiveClient(
                host, port=port, stream=MAIN, password=password, user=user,
                allow_empty=allow_empty, name=host, **cb)
        else:
            rpath = None
            if profile == PROFILE_RTSP:
                rpath = fill_password(
                    f"user={quote(user, safe='')}&password={PASSWORD_MARKER}&channel=1&stream=0.sdp",
                    password)
            self.client = RtspClient(
                host, port=port, path=rpath, password=password, user=user,
                profile=profile, name=host,
                on_audio=self._on_audio if profile == PROFILE_YOOSEE else None, **cb)
        self.client.start()

    def stop(self):
        self._gen += 1
        self.audio.reset()
        self.stop_recording()
        if self.client is not None:
            self.client.stop()
            self.client = None
        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        self.player.stop()
        self.codec = None
        with self._rec_lock:
            self._params, self._gop, self._gop_key = {}, [], False
            self._a_rate, self._a_last_ts, self._a_base, self._a_buf, self._a_seen = 0, None, None, [], 0.0
            self._a_decoder.reset()
            self._a_clean = {}

    # --- PTZ (comando RTSP proprietario da Yoosee) ---
    @property
    def can_ptz(self):
        return self.profile == PROFILE_YOOSEE

    def send_ptz(self, command):
        c = self.client
        if c is not None and hasattr(c, "send_ptz"):
            return c.send_ptz(command)
        return False

    # --- gravacao ---
    def start_recording(self, path, width=0, height=0):
        """Comeca a gravar a partir do ultimo keyframe (pre-gravacao). False se ainda nao da."""
        with self._rec_lock:
            if self._rec is not None:
                return True
            codec = self._au_codec
            need = PARAM_TYPES.get(codec, ())
            if not (codec and self._gop_key and need and all(t in self._params for t in need)):
                return False
            extradata = b"".join(b"\x00\x00\x00\x01" + self._params[t] for t in sorted(self._params)
                                 if t in need)
            try:
                audio_rate = self._a_rate if (self._a_rate and time.monotonic() - self._a_seen < 3.0) else 0
                rec = Recorder(path, codec, extradata, width, height, audio_rate=audio_rate)
            except Exception as e:  # noqa: BLE001
                log.info("gravacao nao iniciou: %s", e)
                return False
            for annexb, pts, key in self._gop:
                rec.write(annexb, pts, key)
            for pcm, apts in self._a_buf:      # audio da pre-gravacao (o gravador descarta o que veio antes do 1o keyframe)
                rec.write_audio(pcm, apts)
            self._rec = rec
            return True

    def stop_recording(self):
        """Fecha o arquivo; devolve (caminho, quadros) ou None."""
        with self._rec_lock:
            rec, self._rec = self._rec, None
        if rec is None:
            return None
        frames = rec.close()
        secs = rec.audio_samples / self._a_rate if (rec.has_audio and self._a_rate) else 0.0
        return rec.path, frames, secs

    # --- audio: toca (se ligado) e SEMPRE alimenta a gravacao ---
    def _on_audio(self, payload, payload_type, ts):
        # decodificador calibrado: lei A/mu conferida pela suavidade e taxa
        # pelo tamanho mediano do pacote (payload type e delta unico mentem)
        for pcm, ats in self._a_decoder.decode(payload, payload_type, ts):
            rate = self._a_decoder.rate
            self.audio.feed_pcm(pcm, rate)          # alto-falante (limpa no upsample)
            if self._a_rate == 0:
                self._a_rate = rate
                self._a_base = (ats, self._last_vpts)   # alinha o 1o audio com o video de agora
            base_ts, base_v = self._a_base
            dt = ((ats - base_ts + 2 ** 31) % 2 ** 32) - 2 ** 31   # volta do contador de 32 bits
            apts = base_v + dt * 1_000_000 // self._a_rate
            # gravacao leva o audio limpo (passa-altas + gate + AGC contido)
            clean = np.clip(clean_pcm(pcm, rate, self._a_clean), -32768, 32767).astype("<i2").tobytes()
            with self._rec_lock:
                self._a_seen = time.monotonic()
                self._a_buf.append((clean, apts))
                if len(self._a_buf) > 3000:   # ~60 s: sem keyframes para aparar, nao deixa crescer
                    del self._a_buf[:1000]
                if self._rec is not None:
                    self._rec.write_audio(clean, apts)

    # --- callbacks (threads de rede) ---
    def _on_state(self, gen, kind, msg):
        if gen == self._gen:
            self.state.emit(kind, msg)

    def _on_au(self, gen, nals, pts):
        client, worker = self.client, self.worker
        if gen != self._gen or client is None or worker is None:
            return
        self.aus += 1
        key = client.is_keyframe(nals)
        self.keys += bool(key)
        codec = getattr(client, "codec", None) or self.codec or "hevc"
        annexb = HevcDepacketizer.annexb(nals)
        with self._rec_lock:
            self._au_codec = codec
            for n in nals:
                if n and nal_type(codec, n) in PARAM_TYPES[codec]:
                    self._params[nal_type(codec, n)] = bytes(n)
            self._last_vpts = pts
            if key:
                self._gop = []
                self._gop_key = True
                cut = pts - 1_000_000        # mantem 1 s de folga de audio antes do keyframe
                self._a_buf = [x for x in self._a_buf if x[1] >= cut]
            self._gop.append((annexb, pts, key))
            if len(self._gop) > GOP_MAX:
                self._gop, self._gop_key = [], False
            if self._rec is not None:
                self._rec.write(annexb, pts, key)
        worker.put(annexb, pts, key)

    # --- thread da UI ---
    def _on_codec(self, gen, codec):
        if gen != self._gen or self.worker is None or codec == self.codec:
            return
        if self.codec is not None:  # codec mudou numa reconexao
            self.worker.stop()
            self.player.stop()
            self.worker = DecodeWorker(self.player, "cam")
        self.codec = codec
        self.player.start(codec)
        self.worker.set_ready()

    # --- thread do decoder: guarda so o ultimo quadro ---
    def _on_decoded(self, img):
        self.frames += 1
        with self._lock:
            self._latest = img
            if self._pending:
                return
            self._pending = True
        self.frameAvailable.emit()

    def take_frame(self):
        with self._lock:
            img, self._latest = self._latest, None
            self._pending = False
        return img
