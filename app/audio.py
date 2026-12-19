"""Audio das cameras Yoosee: G.711 (A-law/mu-law) -> PCM 16 bits -> alto-falante.

Como no app Android do YooFree: a taxa (8 ou 16 kHz) e deduzida pelo intervalo dos
timestamps RTP (pacotes de 20 ms = 160 ou 320 ticks). A saida e sempre 48 kHz mono
(reamostragem simples), formato aceito por qualquer placa de som.
"""

import logging

import numpy as np
from PySide6.QtCore import QObject, Signal

try:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
except Exception:  # noqa: BLE001  (Qt sem multimedia: sem som, o resto funciona)
    QAudioFormat = QAudioSink = QMediaDevices = None

log = logging.getLogger("cameras")

OUT_RATE = 48000
PT_PCMU, PT_PCMA = 0, 8


def _alaw_table():
    t = np.zeros(256, np.int16)
    for code in range(256):
        a = code ^ 0x55
        mant = (a & 0x0F) << 4
        seg = (a & 0x70) >> 4
        if seg == 0:
            val = mant + 8
        elif seg == 1:
            val = mant + 0x108
        else:
            val = (mant + 0x108) << (seg - 1)
        t[code] = val if (a & 0x80) else -val
    return t


def _ulaw_table():
    t = np.zeros(256, np.int16)
    for code in range(256):
        u = ~code & 0xFF
        val = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
        val -= 0x84
        t[code] = -val if (u & 0x80) else val
    return t


ALAW, ULAW = _alaw_table(), _ulaw_table()


def g711_to_pcm(payload, payload_type):
    """bytes G.711 -> bytes PCM int16 little-endian na taxa original."""
    table = ALAW if payload_type == PT_PCMA else ULAW
    return table[np.frombuffer(payload, np.uint8)].astype("<i2").tobytes()


def _roughness(x):
    """Quanto o sinal e "aspero": variacao media / RMS. Decodificar A-law como
    mu-law (ou vice-versa) mantem a voz reconhecivel mas muito mais aspera
    (razao ~2,5x maior) -- e um ruido que nenhuma limpeza tira depois."""
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) if len(x) else 0.0
    if rms < 1:
        return 9.9, rms
    return float(np.mean(np.abs(np.diff(x.astype(np.float64))))) / rms, rms


class G711Decoder:
    """G.711 -> PCM com calibracao nos primeiros pacotes.

    Nao confia cegamente no payload type: algumas Yoosee anunciam um tipo e
    mandam o outro (A-law x mu-law trocado = ruido aspero continuo). Compara
    a suavidade das duas decodificacoes e fica com a certa. A taxa (8/16 kHz)
    sai do tamanho mediano do pacote + intervalo de timestamps, nao de um
    unico delta (o primeiro pacote pode vir duplicado/atrasado e travar a
    taxa errada para sempre: voz fina/grossa e ruidosa)."""

    CAL_SAMPLES = 3200      # ~0,2-0,4 s de audio para decidir
    RECHECK_PACKETS = 500   # continua conferindo a lei por ~10 s

    def __init__(self):
        self.rate = 0
        self.law = None         # PT_PCMA | PT_PCMU (o que a camera realmente manda)
        self._buf = []          # (payload, pt, ts) durante a calibracao
        self._samples = 0
        self._recent = bytearray()
        self._packets = 0
        self._switched = False

    def reset(self):
        self.__init__()

    def _decide(self):
        payload = b"".join(b[0] for b in self._buf)
        declared = self._buf[0][1]
        other = PT_PCMU if declared == PT_PCMA else PT_PCMA
        r_decl, rms = _roughness(np.frombuffer(g711_to_pcm(payload, declared), "<i2"))
        r_other, _ = _roughness(np.frombuffer(g711_to_pcm(payload, other), "<i2"))
        self.law = declared
        if rms > 200 and r_other < 0.75 * r_decl:
            self.law, self._switched = other, True
            log.info("audio: payload type anuncia %s mas o audio e %s; corrigido",
                     "A-law" if declared == PT_PCMA else "mu-law",
                     "A-law" if other == PT_PCMA else "mu-law")
        lens = sorted(len(b[0]) for b in self._buf)
        med_len = lens[len(lens) // 2]
        deltas = sorted(d for d in (((self._buf[i + 1][2] - self._buf[i][2]) & 0xFFFFFFFF)
                                    for i in range(len(self._buf) - 1)) if 0 < d < 100000)
        med_delta = deltas[len(deltas) // 2] if deltas else med_len
        if med_len >= 300:
            self.rate = 16000
        elif med_len <= 200:
            self.rate = 8000
        else:
            self.rate = 16000 if med_delta >= 240 else 8000
        log.info("audio: taxa %d Hz, lei %s (pacote mediano %d bytes, delta %d)",
                 self.rate, "A-law" if self.law == PT_PCMA else "mu-law", med_len, med_delta)

    def _recheck(self, payload, declared):
        if self._switched or self._packets > self.RECHECK_PACKETS:
            return
        self._recent += payload
        if len(self._recent) < 8000:
            return
        data, self._recent = bytes(self._recent), bytearray()
        other = PT_PCMU if self.law == PT_PCMA else PT_PCMA
        r_cur, rms = _roughness(np.frombuffer(g711_to_pcm(data, self.law), "<i2"))
        r_other, _ = _roughness(np.frombuffer(g711_to_pcm(data, other), "<i2"))
        if rms > 200 and r_other < 0.6 * r_cur:
            self.law, self._switched = other, True
            log.info("audio: lei corrigida no meio do fluxo para %s",
                     "A-law" if other == PT_PCMA else "mu-law")

    def decode(self, payload, payload_type, ts):
        """Devolve [(pcm_int16, ts), ...] -- vazio enquanto calibra (os pacotes
        da calibracao sao entregues juntos, com os timestamps originais)."""
        if payload_type not in (PT_PCMA, PT_PCMU) or not payload:
            return []
        self._packets += 1
        if self.rate == 0:
            self._buf.append((bytes(payload), payload_type, ts))
            self._samples += len(payload)
            if self._samples < self.CAL_SAMPLES and len(self._buf) < 40:
                return []
            self._decide()
            out = [(g711_to_pcm(b[0], self.law), b[2]) for b in self._buf]
            self._buf = []
            return out
        self._recheck(payload, payload_type)
        return [(g711_to_pcm(payload, self.law), ts)]


def clean_pcm(pcm, rate, state):
    """Limpeza leve e continua entre pacotes: passa-altas (tira ronco/vento),
    gate suave contra o chiado de fundo e AGC contido. `state` e um dict
    reutilizado. Devolve float32 na mesma taxa (sem clipar)."""
    x = np.frombuffer(pcm, "<i2").astype(np.float32)
    if len(x) == 0:
        return x
    # passa-altas de 1 polo, ~120 Hz (estado entre pacotes)
    a = 0.94 if rate >= 16000 else 0.89
    hp_x, hp_y = state.get("hp_x", 0.0), state.get("hp_y", 0.0)
    y = np.empty_like(x)
    for i, v in enumerate(x):
        hp_y = a * (hp_y + v - hp_x)
        hp_x = v
        y[i] = hp_y
    state["hp_x"], state["hp_y"] = float(hp_x), float(hp_y)
    rms = float(np.sqrt(np.mean(y ** 2)))
    floor = state.get("floor", 0.0)
    if floor == 0.0 or rms < floor:
        floor = 0.9 * floor + 0.1 * rms if floor else rms
    else:
        floor += 0.001 * (rms - floor)     # piso de ruido sobe bem devagar
    state["floor"] = floor
    speech = rms > max(3.0 * floor, 250.0)
    # gate: chiado de fundo cai para 20% (nao zera: sem voz robotica/picote)
    gate = state.get("gate", 1.0)
    target = 1.0 if speech else 0.2
    new_gate = gate + (target - gate) * (0.6 if target > gate else 0.15)
    ramp = np.linspace(gate, new_gate, len(y), dtype=np.float32)
    state["gate"] = float(new_gate)
    y = y * ramp
    # AGC contido: so sobe com voz de verdade (antes subia no chiado e
    # amplificava o ruido de fundo ate 4x durante o silencio)
    gain = state.get("gain", 1.0)
    if speech:
        want = min(2.5, max(1.0, 3600.0 / max(rms, 1.0)))
        gain = gain + (want - gain) * (0.05 if want > gain else 0.30)
    else:
        gain = gain + (1.0 - gain) * 0.02
    state["gain"] = float(gain)
    return y * gain


def upsample(pcm, rate, state=None):
    """int16 mono na taxa `rate` -> int16 mono 48 kHz, limpo.

    Com `state` (dict reutilizado entre pacotes): limpeza continua
    (passa-altas + gate + AGC contido, ver clean_pcm), interpolacao continua
    de onde o pacote anterior parou e passa-baixas no fim (a interpolacao
    linear sozinha deixa imagens de alta frequencia = chiado metalico)."""
    if rate == OUT_RATE or len(pcm) == 0:
        return pcm
    if state is None:
        state = {}
    x = clean_pcm(pcm, rate, state)
    prev = state.get("prev", 0.0)
    ext = np.concatenate(([prev], x))            # amostra anterior = continuidade
    n = int(round(len(x) * OUT_RATE / rate))
    pos = np.arange(n, dtype=np.float64) * (rate / OUT_RATE)   # 0 .. len(x)-1
    y = np.interp(pos, np.arange(-1, len(x), dtype=np.float64), ext).astype(np.float32)
    state["prev"] = float(x[-1]) if len(x) else prev
    # passa-baixas FIR (sinc janelado) cortando acima da banda da voz
    key = f"fir{rate}"
    if key not in state:
        cutoff = min(3400.0, rate * 0.42) if rate <= 8000 else 6800.0
        t = np.arange(31) - 15
        ker = np.sinc(2 * cutoff / OUT_RATE * t) * np.hanning(31)
        state[key] = (ker / ker.sum()).astype(np.float32)
    ker = state[key]
    tail = state.get("tail", np.zeros(len(ker) - 1, np.float32))
    inp = np.concatenate((tail, y))
    y = np.convolve(inp, ker, mode="valid").astype(np.float32)
    state["tail"] = inp[-(len(ker) - 1):]
    y = np.tanh(y / 32768.0) * 32768.0           # teto suave, sem distorcer no pico
    return np.clip(y, -32768, 32767).astype("<i2").tobytes()


class QtSink:
    """Saida de audio real (QAudioSink, 48 kHz mono int16)."""

    def __init__(self):
        if QAudioSink is None:
            raise RuntimeError("Qt sem suporte a áudio (QtMultimedia)")
        dev = QMediaDevices.defaultAudioOutput()
        if dev.isNull():
            raise RuntimeError("nenhum dispositivo de saída de áudio")
        fmt = QAudioFormat()
        fmt.setSampleRate(OUT_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.Int16)
        self.sink = QAudioSink(dev, fmt)
        self.sink.setBufferSize(OUT_RATE * 2 // 2)    # 0,5 s: latencia baixa
        self.io = self.sink.start()

    def free(self):
        return self.sink.bytesFree()

    def write(self, data):
        return self.io.write(data)

    def stop(self):
        self.sink.stop()


class AudioOut(QObject):
    """Recebe audio ja decodificado (feed_pcm) e toca na thread da interface.

    Buffer de jitter: acumula ~150 ms antes de comecar a tocar e nunca
    trunca um pacote no meio (o resto fica na fila) -- truncar e buraco no
    meio da onda, que soa como estalido/ruido. Se a fila crescer demais
    (relogio da camera mais rapido que o da placa), descarta o mais antigo
    em bloco, nao picotado."""

    _data = Signal(bytes)
    PREBUFFER = OUT_RATE * 2 * 150 // 1000     # bytes de 150 ms a 48 kHz int16
    MAX_QUEUE = OUT_RATE * 2                   # 1 s: acima disso descarta o antigo

    def __init__(self, sink_factory=QtSink, parent=None):
        super().__init__(parent)
        self.enabled = False
        self.rate = 0
        self.broken = False         # sem dispositivo/Qt sem audio: avisa uma vez e desiste
        self._factory = sink_factory
        self._sink = None
        self._decoder = G711Decoder()   # caminho avulso (feed); a sessao usa o dela
        self._rs_state = {}
        self._queue = bytearray()
        self._playing = False
        self.packets = 0
        self._data.connect(self._write)

    @property
    def available(self):
        return QAudioSink is not None and not self.broken

    def set_enabled(self, on):
        self.enabled = bool(on)
        if not on:
            self._close()

    # thread de rede
    def feed(self, payload, payload_type, ts):
        """G.711 cru (decodifica aqui). A sessao prefere feed_pcm, com o
        decodificador compartilhado com a gravacao."""
        if not self.enabled:
            return
        for pcm, _ts in self._decoder.decode(payload, payload_type, ts):
            self.feed_pcm(pcm, self._decoder.rate)

    def feed_pcm(self, pcm, rate):
        if not self.enabled or not pcm or not rate:
            return
        self.rate = rate
        self.packets += 1
        self._data.emit(upsample(pcm, rate, self._rs_state))

    # thread da interface
    def _write(self, pcm):
        if not self.enabled or self.broken:
            return
        if self._sink is None:
            try:
                self._sink = self._factory()
            except Exception as e:  # noqa: BLE001
                self.broken = True
                log.info("audio indisponivel: %s", e)
                return
        self._queue += pcm
        if len(self._queue) > self.MAX_QUEUE:
            del self._queue[:len(self._queue) - self.PREBUFFER]
        if not self._playing and len(self._queue) < self.PREBUFFER:
            return                      # ainda juntando o colchao inicial
        self._playing = True
        free = self._sink.free()
        n = min(free - free % 2, len(self._queue))
        if n > 0:
            written = self._sink.write(bytes(self._queue[:n]))
            del self._queue[:max(0, written)]

    def reset(self):
        """Reconexao: calibracao, limpeza e fila voltam do zero."""
        self.rate = 0
        self._decoder.reset()
        self._rs_state = {}
        self._queue = bytearray()
        self._playing = False

    def _close(self):
        if self._sink is not None:
            try:
                self._sink.stop()
            except Exception:  # noqa: BLE001
                pass
            self._sink = None
        self.reset()

    def shutdown(self):
        self.enabled = False
        self._close()
