import math, socket, struct, threading, time
import numpy as np

def split_nals(data):
    idx, i = [], 0
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0: break
        idx.append(j + 3); i = j + 3
    out = []
    for a, b in zip(idx, idx[1:] + [len(data) + 3]):
        out.append(bytes(data[a:b - 3] if b <= len(data) else data[a:]).rstrip(b"\x00"))
    return [n for n in out if n]

def is_vcl(n, codec):
    return (n[0] & 0x1F) in (1, 5) if codec == "h264" else ((n[0] >> 1) & 0x3F) < 32

def packetize(nal, codec, mtu=1200):
    if len(nal) <= mtu: return [nal]
    if codec == "h264":
        ind = (nal[0] & 0xE0) | 28; t = nal[0] & 0x1F; body = nal[1:]
    else:
        t = (nal[0] >> 1) & 0x3F; ind = bytes([(nal[0] & 0x81) | (49 << 1), nal[1]]); body = nal[2:]
    parts = [body[i:i + mtu] for i in range(0, len(body), mtu)]
    out = []
    for k, p in enumerate(parts):
        fu = t | (0x80 if k == 0 else 0) | (0x40 if k == len(parts) - 1 else 0)
        out.append((bytes([ind, fu]) if codec == "h264" else ind + bytes([fu])) + p)
    return out

class FakeYoosee:
    """Camera Yoosee falsa. bundle=True: keyframe H.264 (SPS+PPS+IDR) num unico FU-A tipo 7."""
    def __init__(self, raw, codec="h264", bundle=True, audio=None, audio_rate=8000):
        # audio: None (sem microfone) | "track2" (trilha separada, canal 2) | "mux" (no canal do video) | "close"
        self.audio, self.audio_rate, self.audio_closed_once = audio, audio_rate, False
        self.wlock = threading.Lock()
        self.audio_t0 = None
        self.audio_gap = None   # (inicio_s, duracao_s): pacotes de audio perdidos (o timestamp RTP continua andando)
        self.codec, self.bundle = codec, bundle and codec == "h264"
        self.nals = split_nals(raw)
        self.requests = []
        self.req_times = []
        self.ptz_reply = "200 OK"
        self.srv = socket.socket(); self.srv.bind(("127.0.0.1", 0)); self.srv.listen(4)
        self.port = self.srv.getsockname()[1]; self.stop = False
        threading.Thread(target=self._accept, daemon=True).start()
    def _accept(self):
        while not self.stop:
            try: c, _ = self.srv.accept()
            except OSError: return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()
    def _serve(self, c):
        f = c.makefile("rb"); playing = False
        while not self.stop:
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                b = f.read(1)
                if not b: return
                head += b
            text = head.decode(errors="replace")
            line = text.split("\r\n")[0]
            self.requests.append(text); self.req_times.append(time.time())
            cseq = [l for l in text.split("\r\n") if l.lower().startswith("cseq")]
            reply = "RTSP/1.0 200 OK\r\n" + (cseq[0] + "\r\n" if cseq else "") + "Session: 1234\r\n\r\n"
            if line.startswith("DESCRIBE"): reply = "RTSP/1.0 400 Bad Request\r\n\r\n"
            if line.startswith("SETUP") and "track2" in line:
                if self.audio == "close" and not self.audio_closed_once:
                    self.audio_closed_once = True
                    c.close(); return                      # firmware estrita: fecha no SETUP do audio
                if self.audio == "track2":
                    reply = ("RTSP/1.0 200 OK\r\n" + (cseq[0] + "\r\n" if cseq else "") +
                             "Session: 1234\r\nTransport: RTP/AVP/TCP;unicast;interleaved=2-3\r\n\r\n")
                elif self.audio in ("mux", "close"):
                    reply = "RTSP/1.0 404 Not Found\r\n\r\n"
            if line.startswith("SET_PARAMETER") and "ptzCmd" in text:
                reply = f"RTSP/1.0 {self.ptz_reply}\r\n" + (cseq[0] + "\r\n" if cseq else "") + "\r\n"
            try: c.sendall(reply.encode())
            except OSError: return
            if line.startswith("PLAY") and not playing:
                playing = True; threading.Thread(target=self._send, args=(c,), daemon=True).start()
                if self.audio in ("track2", "mux", "close"):
                    threading.Thread(target=self._send_audio, args=(c,), daemon=True).start()
    def _send_audio(self, c):
        ch = 2 if self.audio == "track2" else 0
        per = int(self.audio_rate * 0.02); seq, ts, pos = 0, 0, 0
        t0 = self.audio_t0 = time.time()
        try:
            while not self.stop:
                if self.audio_gap and self.audio_gap[0] <= time.time() - t0 < sum(self.audio_gap):
                    seq += 1; ts += per; pos += per; time.sleep(0.02); continue      # perdido na rede
                payload = sine_alaw(per, self.audio_rate, start=pos)
                rtp = struct.pack(">BBHII", 0x80, 8, seq & 0xFFFF, ts, 2) + payload
                with self.wlock:
                    c.sendall(bytes([0x24, ch]) + struct.pack(">H", len(rtp)) + rtp)
                seq += 1; ts += per; pos += per; time.sleep(0.02)
        except OSError: pass

    def _send(self, c):
        seq, ts, pend = 0, 0, []
        try:
            while not self.stop:
                for nal in self.nals:
                    pend.append(nal)
                    if not is_vcl(nal, self.codec): continue
                    if self.bundle and any((n[0] & 0x1F) == 5 for n in pend):
                        pk = packetize(bytes([0x27]) + b"\x00\x00\x00\x01".join(pend)[1:], "h264")
                    else:
                        pk = [p for n in pend for p in packetize(n, self.codec)]
                    for k, p in enumerate(pk):
                        rtp = struct.pack(">BBHII", 0x80, (0x80 if k == len(pk) - 1 else 0) | 96, seq & 0xFFFF, ts, 1) + p
                        with self.wlock:
                            c.sendall(b"$\x00" + struct.pack(">H", len(rtp)) + rtp)
                        seq += 1
                    pend = []; ts += 3600; time.sleep(0.04)
        except OSError: pass


def _alaw_codes():
    """tabela de decodificacao A-law (igual a do app) para codificar por vizinho mais proximo"""
    t = np.zeros(256, np.int32)
    for code in range(256):
        a = code ^ 0x55; mant = (a & 0x0F) << 4; seg = (a & 0x70) >> 4
        val = mant + 8 if seg == 0 else (mant + 0x108 if seg == 1 else (mant + 0x108) << (seg - 1))
        t[code] = val if (a & 0x80) else -val
    return t
_ALAW = _alaw_codes()

def sine_alaw(n, rate=8000, freq=440.0, start=0):
    x = (8000 * np.sin(2 * math.pi * freq * (np.arange(n) + start) / rate)).astype(np.int32)
    return bytes(np.abs(x[:, None] - _ALAW[None, :]).argmin(axis=1).astype(np.uint8))
