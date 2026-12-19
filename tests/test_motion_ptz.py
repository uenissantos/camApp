import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CAMERAS_CONFIG_DIR"], os.environ["CAMERAS_RECORDS_DIR"] = tempfile.mkdtemp(), tempfile.mkdtemp()
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
app = QApplication(sys.argv)
from media import sample
from fake_yoosee import FakeYoosee
import main
from app.motion import MotionDetector
from app.store import Camera, CameraStore

ok_all = True
def check(name, cond, extra=""):
    global ok_all; ok_all &= bool(cond); print(("OK   " if cond else "FALHA"), name, extra)
def wait(cond, t=20):
    end = time.time() + t
    while time.time() < end and not cond(): app.processEvents(); time.sleep(0.02)
    return bool(cond())

# ---- detector: pessoa pequena / ruido / luz ----
rng = np.random.default_rng(3)
base = rng.integers(90, 120, (90, 160), dtype=np.uint8)
def run(change):
    d = MotionDetector("medium"); t = 1.0; res = []
    for i in range(8):
        f = np.clip(base.astype(int) + rng.integers(-4, 5, base.shape), 0, 255).astype(np.uint8)
        if i >= 4: f = change(f.copy(), i)
        res.append(d.feed(f, t)[0]); t += .25
    return res
def person(f, i): f[30:60, 10 + i * 12:25 + i * 12] = 230; return f        # ~3% da imagem, andando
def tiny(f, i): f[40:43, 50:53] = 230; return f                              # 9 pixels: ruido
def light(f, i): return np.clip(f.astype(int) + 60, 0, 255).astype(np.uint8)  # luz global
check("pessoa andando (~3%) detectada", any(run(person)))
check("ruido/objeto minusculo ignorado", not any(run(tiny)))
check("troca de luz global ignorada", not any(run(light)))
# gravacao por movimento nao pode fragmentar: com a camera girando (suprimido),
# o relogio do ultimo movimento nao congela
d = MotionDetector("medium"); d.feed(base, 1.0)
f = base.copy(); f[30:60, 10:25] = 230; d.feed(f, 1.25)
check("movimento comeca", d.moving)
d.suppress(1.5, 30.0)   # seguindo pessoa: deteccao suprimida por muito tempo
res = [d.feed(f, 1.5 + i)[0] for i in range(1, 25)]
check("suprimido girando: continua em movimento (nao corta o video)", all(res), res)
d = MotionDetector("high"); 
check("sensibilidade alta > baixa", MotionDetector("high").threshold < MotionDetector("low").threshold)

# ---- PTZ com cliques de verdade (QTest), incluindo clique rapido ----
f = FakeYoosee(open(sample("h264"), "rb").read())
store = CameraStore(); store.add(Camera(name="C1", host="127.0.0.1", port=f.port))
w = main.MainWindow(store=store, auto_open_dialog=False); w.show(); t = w.tiles[0]
check("ao vivo", wait(lambda: t.live))
check("botoes mostram estado desligado", "desligado" in t.btn_auto.text() and "desligado" in t.btn_ptz.text(),
      (t.btn_auto.text(), t.btn_ptz.text()))
t.btn_ptz.click()
check("PTZ ligado: texto e setas visiveis", "LIGADO" in t.btn_ptz.text() and t.ptz_box.isVisible(), t.btn_ptz.text())
t.btn_auto.click()
check("Mov. ligado: texto", "LIGADO" in t.btn_auto.text(), t.btn_auto.text())
left = next(b for b in t.ptz_box.findChildren(QPushButton) if b.text() == "←")
def cmds(): return [r.split("ptzCmd: ")[1].split("\r\n")[0] for r in f.requests if "ptzCmd:" in r]

def ptz_events(n0):
    out = []
    for r, ts in zip(f.requests[n0:], f.req_times[n0:]):
        if "ptzCmd:" in r: out.append((r.split("ptzCmd: ")[1].split("\r\n")[0], ts))
    return out
def n_req(): return len(f.requests)

# toque rapido: o passo padrao (1,2 s) mantem o comando antes do STOP
n0 = n_req(); QTest.mouseClick(left, Qt.LeftButton); wait(lambda: False, 2.2)
ev = ptz_events(n0); seq = [c for c, _ in ev]
gap = ev[1][1] - ev[0][1] if len(ev) > 1 else 0
check("toque rapido: LEFT e depois STOP", seq == ["LEFT", "STOP"], seq)
check("toque rapido dura o passo (~1,2 s, nao 0,1 s)", 1.0 <= gap <= 1.6, f"{gap:.2f}s")

# passo curto (0,3 s) e longo (1,2 s)
for label, lo, hi in (("Curto", 0.45, 0.95), ("Longo", 2.2, 3.0)):
    t.step_combo.setCurrentIndex(t.step_combo.findText(label, Qt.MatchStartsWith))
    n0 = n_req(); QTest.mouseClick(left, Qt.LeftButton); wait(lambda: False, 3.6)
    ev = ptz_events(n0); gap = ev[1][1] - ev[0][1] if len(ev) > 1 else 0
    check(f"passo {label}: duracao do toque", lo <= gap <= hi, f"{gap:.2f}s")
check("passo escolhido salvo na camera", t.cam.ptz_step_ms == 2500, t.cam.ptz_step_ms)
t.step_combo.setCurrentIndex(t.step_combo.findData(1200))

# segurar: continua (repete) e para logo ao soltar
n0 = n_req(); QTest.mousePress(left, Qt.LeftButton); wait(lambda: False, 1.7)
t_rel = time.time(); QTest.mouseRelease(left, Qt.LeftButton); wait(lambda: False, 1.0)
ev = ptz_events(n0); seq = [c for c, _ in ev]
check("segurar manda UM LEFT continuo e um unico STOP", seq == ["LEFT", "STOP"], seq)
check("STOP logo ao soltar (nao espera passo)", ev[-1][1] - t_rel < 0.25, f"{ev[-1][1] - t_rel:.2f}s")

# dois toques seguidos: o STOP do primeiro nao corta o segundo
n0 = n_req(); QTest.mouseClick(left, Qt.LeftButton); wait(lambda: False, 0.25)
QTest.mouseClick(left, Qt.LeftButton); wait(lambda: False, 1.5)
ev = ptz_events(n0); seq = [c for c, _ in ev]
check("dois toques rapidos: um LEFT continuo so, STOP depois do segundo passo", seq == ["LEFT", "STOP"] and
      ev[1][1] - ev[0][1] >= 0.5, (seq, f"{ev[1][1]-ev[0][1]:.2f}s"))

# inverter setas (camera de cabeca para baixo)
t.cam.ptz_invert = True
n0 = n_req(); QTest.mouseClick(left, Qt.LeftButton); wait(lambda: False, 2.2)
seq = [c for c, _ in ptz_events(n0)]
check("inverter: seta esquerda envia RIGHT", seq == ["RIGHT", "STOP"], seq)
t.cam.ptz_invert = False

# ---- REC: estado visivel ----
t.btn_rec.click()
check("REC: botao muda para GRAVANDO", "GRAVANDO" in t.btn_rec.text() and t.btn_rec.isChecked(), t.btn_rec.text())
t.btn_rec.click()
check("REC: volta ao normal", t.btn_rec.text() == "● REC" and not t.btn_rec.isChecked(), t.btn_rec.text())

# ---- medidor e deteccao na imagem real ----
wait(lambda: t.motion.level > 0, 10)
check("medidor de movimento mostra valor", t.level_label.text().startswith("mov ") and t.motion.level > 0, t.level_label.text())
w.close(); f.stop = True
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
