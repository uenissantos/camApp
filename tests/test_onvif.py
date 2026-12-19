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
from app.onvif import OnvifClient, diagnose
from app.store import Camera, CameraStore

ok_all = True
def check(name, cond, extra=""):
    global ok_all; ok_all &= bool(cond); print(("OK   " if cond else "FALHA"), name, extra)
def wait(cond, t=10):
    end = time.time() + t
    while time.time() < end and not cond(): app.processEvents(); time.sleep(0.02)
    return bool(cond())
def pause(s): wait(lambda: False, s)

# ---------- cliente: formato Yoosee ----------
srv = FakeOnvif()
c = OnvifClient("127.0.0.1", srv.port)
r = c.move("RIGHT")
check("mover direita: x +0,5 (velocidade do script Yoosee), com action= no cabecalho", r.ok and srv.ops()[-1] == ("Move", 0.5, 0.0), srv.ops()[-1])
check("endereco padrao: deviceio_service", srv.log[-1][4] == "/onvif/deviceio_service", srv.log[-1][4])
check("cima y+0,5 / baixo y-0,5 / esquerda x-0,5",
      c.move("UP").ok and srv.ops()[-1] == ("Move", 0.0, 0.5) and c.move("DOWN").ok and srv.ops()[-1] == ("Move", 0.0, -0.5)
      and c.move("LEFT").ok and srv.ops()[-1] == ("Move", -0.5, 0.0))
check("Stop ok", c.stop().ok and srv.ops()[-1][0] == "Stop")

# ---------- enderecos ----------
s_ptz = FakeOnvif(ptz_paths=("/onvif/ptz_service",))
c2 = OnvifClient("127.0.0.1", s_ptz.port); r = c2.move("RIGHT")
check("camera so tem ptz_service: automatico acha", r.ok and c2.path == "/onvif/ptz_service", c2.path)
s_dev = FakeOnvif(ptz_paths=("/onvif/deviceio_service",))
c3 = OnvifClient("127.0.0.1", s_dev.port, ptz_path="ptz"); r = c3.move("RIGHT")
check("endereco forcado errado: nao acha (nao inventa)", not r.sent, r.why())

# ---------- Yoosee nao responde ----------
s_si = FakeOnvif(silent_stop=True, silent_move=True)
c4 = OnvifClient("127.0.0.1", s_si.port)
r1, r2 = c4.move("LEFT"), c4.stop()
check("sem resposta ao mover/parar conta como ENVIADO", r1.sent and r2.sent and r1.no_response and r2.no_response, (r1.why(), r2.why()))
check("a camera recebeu mesmo assim", [o for o, *_ in s_si.ops()] == ["Move", "Stop"], s_si.ops())

# ---------- login WS-Security + relogio + milissegundos ----------
srv2 = FakeOnvif(password="s3cret", clock_offset=7200)
bad = OnvifClient("127.0.0.1", srv2.port, "admin", "errada"); bad.sync_clock()
r = bad.move("LEFT")
check("senha errada: nao enviado, e diz que e autenticacao", (not r.sent) and r.auth_problem, r.why())
good = OnvifClient("127.0.0.1", srv2.port, "admin", "s3cret")
check("relogio da camera 2h diferente: falha sem sincronizar", not good.move("LEFT").sent)
good = OnvifClient("127.0.0.1", srv2.port, "admin", "s3cret"); good.sync_clock()
check("relogio da camera lido (+2 h)", abs(good.offset - 7200) < 5, f"{good.offset:.0f}s")
r = good.move("LEFT")
check("senha certa: login wsse com Created em milissegundos", r.ok and good.mode == "wsse" and srv2.log[-1][3] == "wsse", r.why())

# ---------- formato alternativo ----------
s_doc = FakeOnvif(accept_variant="doc")
c5 = OnvifClient("127.0.0.1", s_doc.port); r = c5.move("RIGHT")
check("camera so aceita o formato da documentacao: cai para ele", r.ok and c5.variant == "doc", c5.variant)

# ---------- no app ----------
h264 = open(sample("h264"), "rb").read()
cam_yoosee = FakeYoosee(h264)
def tile_for(onvif, password="", **kw):
    st = CameraStore(tempfile.mkdtemp())
    st.add(Camera(name="T", host="127.0.0.1", port=cam_yoosee.port, onvif_port=onvif, ptz_speed=0.5, **kw), password=password)
    w = main.MainWindow(store=st, auto_open_dialog=False); w.show(); t = w.tiles[0]
    wait(lambda: t.live, 25); t.btn_ptz.click()
    return w, t, next(b for b in t.ptz_box.findChildren(QPushButton) if b.text() == "←")

srv4 = FakeOnvif(silent_stop=True)
w, t, left = tile_for(srv4.port)
n0 = len(cam_yoosee.requests)
QTest.mouseClick(left, Qt.LeftButton); pause(1.8)
ops = [o for o in srv4.ops() if o[0] in ("Move", "Stop")]
check("app: seta esquerda = Move(-0,5) depois Stop (Stop sem resposta nao quebra)", ops == [("Move", -0.5, 0.0), ("Stop", None, None)], ops)
check("app: rotulo 'via ONVIF' e RTSP antigo nao usado", "ONVIF" in t.ptz_info.text() and not any("ptzCmd" in r for r in cam_yoosee.requests[n0:]), t.ptz_info.text())
t.cam.ptz_invert = True
QTest.mouseClick(left, Qt.LeftButton); pause(1.5)
check("app: inverter => x +0,5", [o for o in srv4.ops() if o[0] == "Move"][-1] == ("Move", 0.5, 0.0))
w.close()

srv5 = FakeOnvif(silent_move=True, silent_stop=True)
w, t, left = tile_for(srv5.port)
n0 = len(cam_yoosee.requests)
QTest.mouseClick(left, Qt.LeftButton); pause(1.8)
check("app: camera muda e nao responde: continua ONVIF (nao cai para RTSP)", [o for o, *_ in srv5.ops()] == ["Move", "Stop"]
      and not any("ptzCmd" in r for r in cam_yoosee.requests[n0:]) and "não confirma" in t.ptz_info.text(), t.ptz_info.text())
w.close()

srv6 = FakeOnvif(password="abc123")
w, t, left = tile_for(srv6.port, password="abc123")
QTest.mouseClick(left, Qt.LeftButton); pause(2.0)
check("app: senha do cofre usada no login ONVIF", ("Move", -0.5, 0.0) in srv6.ops() and "ONVIF" in t.ptz_info.text(), (srv6.ops()[-2:], t.ptz_info.text()))
w.close()

srv7 = FakeOnvif(password="outra")
w, t, left = tile_for(srv7.port, password="errada")
n0 = len(cam_yoosee.requests)
QTest.mouseClick(left, Qt.LeftButton); pause(2.5)
check("app: senha errada => avisa e cai para RTSP", "senha" in t.ptz_info.text() and any("ptzCmd" in r for r in cam_yoosee.requests[n0:]), t.ptz_info.text())
w.close()

w, t, left = tile_for(1)
n0 = len(cam_yoosee.requests)
QTest.mouseClick(left, Qt.LeftButton); pause(2.2)
check("app: ONVIF fora do ar => cai para RTSP e avisa", any("ptzCmd" in r for r in cam_yoosee.requests[n0:]) and "não responde" in t.ptz_info.text(), t.ptz_info.text())
w.close()

# ---------- diagnostico ----------
lines = []
s8 = FakeOnvif(password="pw", ptz_paths=("/onvif/ptz_service",), silent_stop=True)
diagnose("127.0.0.1", s8.port, "admin", "pw", lines.append, move=True)
txt = "\n".join(lines)
check("diagnostico: testa os dois enderecos e diz como interpretar",
      "deviceio_service" in txt and "ptz_service" in txt and "deviceio_service = direita" in txt, "")
check("diagnostico: so o ptz_service mexeu a camera falsa", s8.ops().count(("Move", -0.5, 0.0)) == 1 and ("Move", 0.5, 0.0) not in s8.ops(), s8.ops())
for f in (cam_yoosee,): f.stop = True
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
