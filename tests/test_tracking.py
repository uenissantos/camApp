import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CAMERAS_CONFIG_DIR"], os.environ["CAMERAS_RECORDS_DIR"] = tempfile.mkdtemp(), tempfile.mkdtemp()
import keyring, keyring.backend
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
from app.tracker import PersonTracker, TrackParams

ok_all = True
def check(name, cond, extra=""):
    global ok_all; ok_all &= bool(cond); print(("OK   " if cond else "FALHA"), name, extra)
def wait(cond, t=10):
    end = time.time() + t
    while time.time() < end and not cond(): app.processEvents(); time.sleep(0.02)
    return bool(cond())
def pause(s): wait(lambda: False, s)

# ================= controlador (logica pura) =================
def person(cx, cy, hf=0.5, w=480, h=270, score=0.9):
    bh = hf * h; bw = bh * 0.45
    return (cx * w - bw / 2, cy * h - bh / 2, cx * w + bw / 2, cy * h + bh / 2, score)
def mk():
    log = []
    return PersonTracker(lambda c, f: log.append((c, round(f, 2)))), log
W, H = 480, 270
tr, log = mk(); tr.update([person(0.85, 0.5)], W, H, 1, 1)
check("pessoa a direita => gira RIGHT continuo", log and log[0][0] == "RIGHT", log)
tr, log = mk(); tr.update([person(0.15, 0.5)], W, H, 1, 1)
check("pessoa a esquerda => LEFT", log[0][0] == "LEFT", log)
tr, log = mk(); tr.update([person(0.5, 0.85, 0.3)], W, H, 1, 1)
check("pessoa embaixo => DOWN", log[0][0] == "DOWN", log)
tr, log = mk(); tr.update([person(0.5, 0.2, 0.3)], W, H, 1, 1)
check("pessoa em cima => UP", log[0][0] == "UP", log)
tr, log = mk(); r = tr.update([person(0.52, 0.5)], W, H, 1, 1)
check("pessoa no centro: nao mexe", not log and r["state"] == "centered", (log, r["state"]))
tr, log = mk(); tr.update([person(0.62, 0.5)], W, H, 1, 1); a = log[0][1]
tr2, log2 = mk(); tr2.update([person(0.95, 0.5)], W, H, 1, 1)
check("erro maior => velocidade maior (perto desacelera)", log2[0][1] > a, (a, log2[0][1]))
# continuo: deteccoes seguidas com a pessoa fora do centro NAO param o motor
tr, log = mk()
for i in range(6): tr.update([person(0.85 - 0.03 * i, 0.5)], W, H, 1 + 0.3 * i, 1 + 0.3 * i)
check("girando continuo: nenhum STOP entre deteccoes", all(c == "RIGHT" for c, _ in log) and tr.driving == "RIGHT", log)
r = tr.update([person(0.52, 0.5)], W, H, 3, 3)
check("centralizou: para uma vez", log[-1][0] is None and r["state"] == "centered" and tr.driving is None, log[-2:])
tr, log = mk(); r = tr.update([person(0.9, 0.5, hf=0.05)], W, H, 1, 1)
check("ignora caixa minuscula (falso positivo)", not log, r["state"])
tr, log = mk(); tr.update([person(0.9, 0.5, score=0.2)], W, H, 1, 1)
check("ignora baixa confianca", not log)
tr, log = mk(); tr.update([person(0.9, 0.5)], W, H, 1, 1); tr.update([], W, H, 3, 3)
check("perdeu de vista girando: para (nao gira as cegas)", log[-1][0] is None and tr.driving is None, log)
tr.update([], W, H, 20, 20)
check("sem ninguem por muito tempo => procurando", tr.state == "searching" and tr.target is None, tr.state)
tr, log = mk(); tr.update([person(0.9, 0.5)], W, H, 1, 1); tr.update([person(0.1, 0.5)], W, H, 2, 2)
check("passou do ponto (inverteu): amortece a velocidade", tr.damp < 1.0 and log[-1][0] == "LEFT", (log, tr.damp))
tr, log = mk()
for i in range(40): tr.update([person(0.9, 0.5)], W, H, 0.3 * (i + 1), 0.3 * (i + 1))   # imagem nunca muda
check("camera nao anda: para de insistir (fim de curso) e avisa", tr.state == "limit" and "limite" in tr.warn and tr.driving is None, (log[-2:], tr.state))
n = len(log); tr.update([person(0.9, 0.5)], W, H, 30, 30)
check("...e depois de um tempo tenta de novo", len(log) > n and log[-1][0] == "RIGHT", log[-2:])
tr, log = mk(); tr.update([person(0.9, 0.5)], W, H, 1, 1); tr.pause(1.0, 3.0); n = len(log); tr.update([person(0.9, 0.5)], W, H, 3.0, 3.0)
check("pausa por uso manual: para o giro e espera", log[-1][0] is None and len(log) == n, log)
tr, log = mk(); tr.update([person(0.3, 0.5, 0.5), person(0.85, 0.5, 0.2)], W, H, 1, 1)
check("varias pessoas: comeca pela maior", log[0][0] == "LEFT", log)
tr, log = mk(); tr.update([person(0.72, 0.5), person(0.86, 0.5)], W, H, 1, 1)
check("pessoa partida em duas caixas: une e segue a inteira", log and log[0][0] == "RIGHT", log)
tr, log = mk(); r = tr.update([(W * 0.88, H * 0.25, W, H * 0.75, 0.9)], W, H, 1, 1)
check("pessoa cortada na borda: nao conta como centralizada", log and log[0][0] == "RIGHT", (log, r["state"]))
# simulacao continua: camera gira a 0,45 fracao/s x fator; pessoa parada em 0,9
tr, log = mk(); cx = 0.9; t = 0.0
for i in range(60):
    r = tr.update([person(cx, 0.5)], W, H, t, t)
    if tr.driving == "RIGHT": cx -= 0.45 * tr.factor * 0.25
    elif tr.driving == "LEFT": cx += 0.45 * tr.factor * 0.25
    t += 0.25
    if r["state"] == "centered": break
check("converge girando continuo e centraliza a pessoa inteira", r["state"] == "centered" and abs(cx - 0.5) <= 0.06, (round(cx, 3), round(t, 1), log[:3]))

# ================= na janela =================
class Stub:
    boxes = []
    calls = 0
    def detect(self, bgr):
        Stub.calls += 1
        h, w = bgr.shape[:2]
        return [(cx * w - hf * h * .225, cy * h - hf * h / 2, cx * w + hf * h * .225, cy * h + hf * h / 2, s) for cx, cy, hf, s in Stub.boxes]
h264 = open(sample("h264"), "rb").read()
def open_tile(onvif, **kw):
    cam = FakeYoosee(h264)
    st = CameraStore(tempfile.mkdtemp()); st.add(Camera(name="T", host="127.0.0.1", port=cam.port, onvif_port=onvif.port, **kw))
    w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
    t.detector_factory = Stub
    wait(lambda: t.live, 25)
    return w, t
def moves(onv): return [o for o in onv.ops() if o[0] in ("Move", "Stop")]

onv = FakeOnvif(); Stub.boxes = [(0.85, 0.5, 0.5, 0.9)]
w, t = open_tile(onv)
t.btn_track.click()
check("botao mostra LIGADO e persiste", "LIGADO" in t.btn_track.text() and t.cam.track_person, t.btn_track.text())
check("pessoa a direita: a camera recebe Move para a direita (x +1,0)", wait(lambda: moves(onv) and moves(onv)[0][0] == "Move", 8) and moves(onv)[0][1] > 0 and moves(onv)[0][2] == 0.0, moves(onv)[:2])
pause(1.5)
check("...e gira CONTINUO (nenhum Stop enquanto segue)", not any(o[0] == "Stop" for o in moves(onv)), moves(onv)[:3])
check("rotulo: seguindo", "seguindo" in t.track_label.text(), t.track_label.text())
check("movimento de cena suprimido enquanto a camera gira", t.motion.quiet_until > time.monotonic() - 1.0)
check("caixa sobre a pessoa e a mira aparecem (overlay)", t._overlay is not None and t._overlay[1] is not None)
Stub.boxes = [(0.5, 0.45, 0.5, 0.9)]
check("centralizou: manda Stop", wait(lambda: any(o[0] == "Stop" for o in moves(onv)), 4), moves(onv)[-3:])
pause(1.0); n = len(moves(onv)); pause(2.0)
check("pessoa centralizada: para de mexer e mostra centralizado", "centralizado" in t.track_label.text() and len(moves(onv)) <= n + 1, (t.track_label.text(), len(moves(onv)) - n))
Stub.boxes = [(0.5, 0.15, 0.4, 0.9)]
check("pessoa acima: Move para cima (y +)", wait(lambda: any(o[0] == "Move" and o[2] > 0 for o in moves(onv)), 6), moves(onv)[-3:])
t.btn_track.click(); n = len(moves(onv))
check("desligar: manda Stop e limpa o estado", wait(lambda: moves(onv)[-1][0] == "Stop", 2) and not t.cam.track_person and t.track_label.text() == "", moves(onv)[-2:])
w.close()

# setas manuais pausam o rastreamento
onv = FakeOnvif(); Stub.boxes = [(0.15, 0.5, 0.5, 0.9)]
w, t = open_tile(onv); t.btn_ptz.click()
left = next(b for b in t.ptz_box.findChildren(QPushButton) if b.text() == "→")
QTest.mouseClick(left, Qt.LeftButton)                      # usuario aperta "→" antes de o rastreamento agir
wait(lambda: any(o[0] == "Stop" for o in onv.ops()), 4); pause(0.2)   # espera o passo do proprio clique terminar
n0 = len([o for o in onv.ops() if o[0] == "Move"]); t.btn_track.click(); pause(2.0)
mv = [o for o in onv.ops() if o[0] == "Move"][n0:]
check("setas manuais: o rastreamento espera o usuario (nenhum giro nos 2 s seguintes)", len(mv) == 0, mv)
w.close()

# inversao
onv = FakeOnvif(); Stub.boxes = [(0.85, 0.5, 0.5, 0.9)]
w, t = open_tile(onv, ptz_invert=True); t.btn_track.click()
check("inverter setas vale para o rastreamento (direita vira x negativo)", wait(lambda: moves(onv) and moves(onv)[0][0] == "Move", 8) and moves(onv)[0][1] < 0, moves(onv)[:1])
w.close()

# a pessoa nunca se move na imagem (camera nao anda / fim de curso)
onv = FakeOnvif(); Stub.boxes = [(0.9, 0.5, 0.5, 0.9)]
w, t = open_tile(onv); t.btn_track.click(); pause(12.0)
n1 = len([o for o in onv.ops() if o[0] == "Move"]); pause(2.0)
nm = len([o for o in onv.ops() if o[0] == "Move"]) - n1
check("camera que nao anda: para de insistir e aviso 'fim do giro'", nm == 0 and "fim do giro" in t.track_label.text(), (nm, t.track_label.text(), t.tracker.warn))
w.close()

# falhas
onv = FakeOnvif()
w, t = open_tile(onv)
t.detector_factory = lambda: (_ for _ in ()).throw(RuntimeError("modelo ausente"))
t.btn_track.click(); wait(lambda: not t.btn_track.isChecked(), 5)
check("detector que falha: desliga e avisa (sem travar)", not t.btn_track.isChecked() and "falhou" in t.track_label.text(), t.track_label.text())
t.detector_factory = None; t.btn_track.click()
check("sem OpenCV/modelo: avisa como instalar", not t.btn_track.isChecked() and "opencv" in t.track_label.text(), t.track_label.text())
w.close()
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
