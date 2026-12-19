import glob, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REC = tempfile.mkdtemp()
os.environ["CAMERAS_CONFIG_DIR"], os.environ["CAMERAS_RECORDS_DIR"] = tempfile.mkdtemp(), REC
import av, keyring, keyring.backend, numpy as np
from PySide6.QtWidgets import QApplication
app = QApplication(sys.argv)
class Mem(keyring.backend.KeyringBackend):
    priority = 1; d = {}
    def set_password(self, s, u, p): Mem.d[(s, u)] = p
    def get_password(self, s, u): return Mem.d.get((s, u))
    def delete_password(self, s, u): Mem.d.pop((s, u), None)
keyring.set_keyring(Mem())
from yoofree import vault
vault.trust_backend_for_tests(Mem)
from media import sample
from fake_yoosee import FakeYoosee
import main
from app.store import Camera, CameraStore

ok_all = True
def check(name, cond, extra=""):
    global ok_all; ok_all &= bool(cond); print(("OK   " if cond else "FALHA"), name, extra)
def wait(cond, t=10):
    end = time.time() + t
    while time.time() < end and not cond(): app.processEvents(); time.sleep(0.02)
    return bool(cond())
def pause(s): wait(lambda: False, s)

def analyze(path):
    """abre o MP4 gravado e devolve o que importa."""
    with av.open(path) as c:
        v = c.streams.video[0]; a = c.streams.audio[0] if c.streams.audio else None
        out = {"has_audio": a is not None}
        vt = [float(f.pts * v.time_base) for f in c.decode(v) if f.pts is not None]
        out["frames"], out["vstart"], out["vend"] = len(vt), (min(vt) if vt else 0), (max(vt) if vt else 0)
        if a is not None:
            c.seek(0)
            pcm, ats = [], []
            for f in c.decode(a):
                pcm.append(f.to_ndarray().reshape(-1)); ats.append(float(f.pts * a.time_base) if f.pts is not None else 0.0)
            x = np.concatenate(pcm)
            if x.dtype.kind == "f": x = (x * 32768).astype(np.int32)      # AAC decodifica em ponto flutuante [-1, 1]
            out["rate"] = a.rate; out["adur"] = len(x) / a.rate; out["astart"] = min(ats); out["pcm"] = x
    return out
def hz(x, rate, sec=1.0, skip=0.5):
    seg = x[int(skip * rate):int((skip + sec) * rate)].astype(np.float64)
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))); return np.fft.rfftfreq(len(seg), 1 / rate)[spec.argmax()]

h264 = open(sample("h264"), "rb").read()
def open_tile(fake, **kw):
    st = CameraStore(tempfile.mkdtemp()); st.add(Camera(name="C", host="127.0.0.1", port=fake.port, **kw))
    w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
    wait(lambda: t.live, 25); pause(1.0)
    return w, t
def record(t, secs):
    t.btn_rec.click(); assert t.session.recording, "nao iniciou"
    pause(0.3); flag = t.session.recording_audio; txt = t.btn_rec.text()
    pause(secs); t.btn_rec.click()
    files = sorted(glob.glob(os.path.join(REC, "C", "*", "*.mp4")), key=os.path.getmtime)
    return files[-1], flag, txt

# ---------- trilha separada, com o alto-falante DESLIGADO ----------
f1 = FakeYoosee(h264, audio="track2")
w, t = open_tile(f1)
check("alto-falante desligado (audio so para gravar)", not t.cam.audio_on and not t.session.audio.enabled)
path, flag, txt = record(t, 4.0)
r = analyze(path)
check("gravacao inclui faixa de audio mesmo com o som desligado", r["has_audio"] and flag, (r["has_audio"], txt))
check("botao REC indica 'com audio'", "🔊" in txt, txt)
check("audio AAC 8 kHz mono, tom de 440 Hz preservado", r.get("rate") == 8000 and abs(hz(r["pcm"], 8000) - 440) < 15, (r.get("rate"), f"{hz(r['pcm'], 8000):.0f} Hz"))
check("duracao do audio = duracao do video (+-0,3 s)", abs(r["adur"] - (r["vend"] - r["vstart"])) < 0.3, f"audio {r['adur']:.2f}s video {r['vend']-r['vstart']:.2f}s")
check("audio e video comecam juntos (+-0,25 s)", abs(r["astart"] - r["vstart"]) < 0.25, f"video {r['vstart']:.2f}s audio {r['astart']:.2f}s")
check("video da gravacao intacto", r["frames"] > 60, r["frames"])
w.close()

# ---------- audio multiplexado no canal do video ----------
f2 = FakeYoosee(h264, audio="mux")
w, t = open_tile(f2)
path, flag, txt = record(t, 3.0); r = analyze(path)
check("audio multiplexado tambem e gravado", r["has_audio"] and abs(hz(r["pcm"], r["rate"]) - 440) < 15 and r["frames"] > 40, (r["has_audio"], r.get("rate")))
w.close()

# ---------- 16 kHz ----------
f3 = FakeYoosee(h264, audio="track2", audio_rate=16000)
w, t = open_tile(f3)
path, flag, txt = record(t, 3.0); r = analyze(path)
check("audio de 16 kHz gravado com a taxa certa", r["has_audio"] and r["rate"] == 16000 and abs(hz(r["pcm"], 16000) - 440) < 15, (r.get("rate"),))
w.close()

# ---------- pacotes de audio perdidos: silencio no lugar, sem deslocar o som ----------
f4 = FakeYoosee(h264, audio="track2")
w, t = open_tile(f4)
rel = time.time() - f4.audio_t0
f4.audio_gap = (rel + 1.6, 0.8)            # perde 0,8 s de audio a 1,6 s do inicio da gravacao
path, flag, txt = record(t, 4.5); r = analyze(path)
vdur = r["vend"] - r["vstart"]
check("com 0,8 s de pacotes perdidos a duracao do audio continua igual a do video", abs(r["adur"] - vdur) < 0.35, f"audio {r['adur']:.2f}s video {vdur:.2f}s")
quiet = np.abs(r["pcm"].astype(int)) < 300
run = best = 0
for q in quiet:
    run = run + 1 if q else 0; best = max(best, run)
check("o buraco virou silencio (~0,8 s) e o resto segue com som", 0.55 * r["rate"] <= best <= 1.1 * r["rate"] and quiet.mean() < 0.5, f"silencio continuo {best / r['rate']:.2f}s")
w.close()

# ---------- pre-gravacao por movimento tambem leva audio ----------
f5 = FakeYoosee(h264, audio="track2")
w, t = open_tile(f5, auto_rec_motion=True)
check("movimento: comeca a gravar", wait(lambda: t.session.recording and t.rec_reason == "motion", 20))
pause(3.0); t._finish_recording()
mov = sorted(glob.glob(os.path.join(REC, "C", "*", "*_mov.mp4")), key=os.path.getmtime)
r = analyze(mov[-1]) if mov else {"has_audio": False}
check("arquivo *_mov.mp4 tem audio sincronizado", r["has_audio"] and abs(r["astart"] - r["vstart"]) < 0.3 and abs(r["adur"] - (r["vend"] - r["vstart"])) < 0.4, {k: round(v, 2) for k, v in r.items() if k in ("astart", "vstart", "adur")})
check("memoria: o audio de pre-gravacao e aparado a cada keyframe", len(t.session._a_buf) < 600, len(t.session._a_buf))
w.close()

# ---------- camera sem microfone ----------
f6 = FakeYoosee(h264, audio=None)
w, t = open_tile(f6)
path, flag, txt = record(t, 2.5); r = analyze(path)
check("camera sem audio: grava so video, sem erro", (not r["has_audio"]) and r["frames"] > 30 and "só vídeo" in txt, (r["has_audio"], txt))
w.close()
for f in (f1, f2, f3, f4, f5, f6): f.stop = True
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
