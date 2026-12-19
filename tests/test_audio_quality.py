import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CAMERAS_CONFIG_DIR"], os.environ["CAMERAS_RECORDS_DIR"] = tempfile.mkdtemp(), tempfile.mkdtemp()
import keyring, keyring.backend
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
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
from fake_onvif import FakeOnvif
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

class FakeSink:
    chunks = []
    def free(self): return 10**7
    def write(self, d): FakeSink.chunks.append(bytes(d)); return len(d)
    def stop(self): pass

def dominant_hz(pcm, rate=48000):
    x = np.frombuffer(pcm, "<i2").astype(np.float64); x -= x.mean()
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return np.fft.rfftfreq(len(x), 1 / rate)[spec.argmax()]

h264 = open(sample("h264"), "rb").read()
def open_tile(fake, **cam_kw):
    st = CameraStore(tempfile.mkdtemp())
    st.add(Camera(name="A", host="127.0.0.1", port=fake.port, **cam_kw))
    w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
    t.session.audio._factory = FakeSink
    FakeSink.chunks = []
    return w, t

# ---------- audio: trilha separada (canal 2) ----------
f1 = FakeYoosee(h264, audio="track2")
w, t = open_tile(f1)
check("ao vivo", wait(lambda: t.live, 25))
t.btn_audio.click()
check("audio: pacotes chegam e tocam", wait(lambda: len(FakeSink.chunks) > 20, 10), len(FakeSink.chunks))
pcm = b"".join(FakeSink.chunks)
check("audio: taxa 8 kHz deduzida e saida em 48 kHz", t.session.audio.rate == 8000 and len(pcm) // 2 >= 48000 * 0.3, (t.session.audio.rate, len(pcm) // 2))
hz = dominant_hz(pcm[:2 * 48000 // 2])
check("audio: tom de 440 Hz preservado (G.711 -> PCM -> 48 kHz)", abs(hz - 440) < 15, f"{hz:.0f} Hz")
check("audio: video nao foi afetado", wait(lambda: t.session.frames > 40, 12) and t.session.codec == "h264", (t.session.frames, t.session.codec))
check("audio: botao mostra LIGADO", "LIGADO" in t.btn_audio.text() and t.cam.audio_on, t.btn_audio.text())
t.btn_audio.click(); n = len(FakeSink.chunks); pause(0.5)
check("audio: desligar para de tocar", len(FakeSink.chunks) - n <= 2 and "desligado" in t.btn_audio.text(), len(FakeSink.chunks) - n)
w.close()

# ---------- audio multiplexado no canal do video (a camera recusa /track2) ----------
f2 = FakeYoosee(h264, audio="mux")
w, t = open_tile(f2, audio_on=True)
check("mux: ao vivo", wait(lambda: t.live, 25))
check("mux: G.711 no canal do video vai para o audio, nao para o decoder",
      wait(lambda: len(FakeSink.chunks) > 20, 10) and wait(lambda: t.session.frames > 40, 12) and t.session.codec == "h264",
      (len(FakeSink.chunks), t.session.codec, t.session.frames))
check("mux: nenhum erro de decodificacao (audio nao entrou no decoder de video)", t.session.player.errors == 0, t.session.player.errors)
check("mux: tom correto", abs(dominant_hz(b"".join(FakeSink.chunks)[:48000]) - 440) < 15)
w.close()

# ---------- firmware estrita: fecha a conexao no SETUP do audio ----------
f3 = FakeYoosee(h264, audio="close")
w, t = open_tile(f3, audio_on=True)
check("firmware que fecha no SETUP do audio: reconecta so com video e fica ao vivo", wait(lambda: t.live, 30), t.status.text())
check("   ...e desiste do SETUP do audio (nao fica em loop)", t.session.client._audio_disabled is True and f3.audio_closed_once)
check("   ...audio continua chegando multiplexado", wait(lambda: len(FakeSink.chunks) > 10, 8), len(FakeSink.chunks))
w.close()

# ---------- 16 kHz ----------
f4 = FakeYoosee(h264, audio="track2", audio_rate=16000)
w, t = open_tile(f4, audio_on=True)
wait(lambda: t.live, 25); wait(lambda: len(FakeSink.chunks) > 10, 8)
check("taxa de 16 kHz deduzida", t.session.audio.rate == 16000, t.session.audio.rate)
w.close()

# ---------- camera sem microfone ----------
f5 = FakeYoosee(h264, audio=None)
w, t = open_tile(f5, audio_on=True)
check("camera sem audio: video normal, nada toca", wait(lambda: t.live and t.session.frames > 20, 25) and not FakeSink.chunks)
w.close()

# ---------- so uma camera com som ----------
st = CameraStore(tempfile.mkdtemp())
for n in "AB": st.add(Camera(name=n, host="127.0.0.1", port=f1.port, audio_on=True))
w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); a, b = w.tiles
check("arranque: so a 1a camera com som fica com som", a.cam.audio_on and not b.cam.audio_on)
b.btn_audio.click()
check("ligar o som na B desliga a A", b.cam.audio_on and not a.cam.audio_on and not a.session.audio.enabled and b.session.audio.enabled)
w.close()

# ---------- velocidade do PTZ ----------
f6 = FakeYoosee(h264); onv = FakeOnvif()
st = CameraStore(tempfile.mkdtemp()); st.add(Camera(name="P", host="127.0.0.1", port=f6.port, onvif_port=onv.port))
w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
wait(lambda: t.live, 25); t.btn_ptz.click()
left = next(b for b in t.ptz_box.findChildren(QPushButton) if b.text() == "←")
check("PTZ: velocidade padrao agora e Rapida 1,0", t.cam.ptz_speed == 1.0 and "1,0" in t.speed_combo.currentText(), t.speed_combo.currentText())
QTest.mouseClick(left, Qt.LeftButton); pause(2.2)
check("PTZ: maxima envia velocidade 1,0", [o for o in onv.ops() if o[0] == "Move"][-1] == ("Move", -1.0, 0.0), onv.ops()[-2:])
t.speed_combo.setCurrentIndex(t.speed_combo.findData(0.5)); QTest.mouseClick(left, Qt.LeftButton); pause(2.2)
check("PTZ: normal envia 0,5 e a escolha fica salva", [o for o in onv.ops() if o[0] == "Move"][-1] == ("Move", -0.5, 0.0) and t.cam.ptz_speed == 0.5)
t.speed_combo.setCurrentIndex(t.speed_combo.findData(1.0))
QTest.mousePress(left, Qt.LeftButton); n0 = len([o for o in onv.ops() if o[0] == "Move"]); pause(1.3); QTest.mouseRelease(left, Qt.LeftButton); pause(0.5)
moves = len([o for o in onv.ops() if o[0] == "Move"]) - n0
check("PTZ: segurar manda UM ContinuousMove continuo (sem repetir = sem passinhos)", moves == 1, moves)
check("PTZ: ContinuousMove leva Timeout longo (PT30S)", onv.timeouts[-1] == 30, onv.timeouts[-3:])
w.close()

# ---------- qualidade ----------
import cv2
from skimage import data
ref_src = cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR); ref_src = cv2.resize(ref_src, (1920, 1080), interpolation=cv2.INTER_CUBIC)
noise = (np.random.default_rng(0).integers(0, 40, ref_src.shape)).astype(np.uint8)
src = np.clip(ref_src.astype(int) + noise - 20, 0, 255).astype(np.uint8)       # textura fina, como uma cena real
truth = cv2.resize(src, (640, 360), interpolation=cv2.INTER_AREA)               # referencia de alta qualidade
import av
fr = av.VideoFrame.from_ndarray(src[:, :, ::-1].copy(), format="rgb24")
def psnr(a, b): mse = np.mean((a.astype(float) - b.astype(float)) ** 2); return 10 * np.log10(255 ** 2 / mse)
old = fr.reformat(width=640, height=360, format="rgb24").to_ndarray()[:, :, ::-1]                      # como era (bilinear)
new = fr.reformat(width=640, height=360, format="rgb24", interpolation="AREA").to_ndarray()[:, :, ::-1]  # como ficou
check("qualidade: reducao AREA mais fiel que a anterior (PSNR vs referencia)", psnr(new, truth) > psnr(old, truth) + 3, f"antes {psnr(old, truth):.1f} dB -> agora {psnr(new, truth):.1f} dB")

f7 = FakeYoosee(h264)
st = CameraStore(tempfile.mkdtemp()); st.add(Camera(name="Q", host="127.0.0.1", port=f7.port))
w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
wait(lambda: t.live, 25); pause(1.5)
check("qualidade: sozinha na tela decodifica no tamanho original", t.full_quality and t.session.player.max_w == 0, t.session.player.max_w)
check("qualidade: resolucao aparece no quadro", "×" in t.status.text(), t.status.text())
check("qualidade: escala suave com poucas cameras", t.smooth)
w.close()
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
