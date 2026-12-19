import glob, json, os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
cfg, rec = tempfile.mkdtemp(), tempfile.mkdtemp()
os.environ["CAMERAS_CONFIG_DIR"], os.environ["CAMERAS_RECORDS_DIR"] = cfg, rec

import av, keyring, keyring.backend
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
app = QApplication(sys.argv)

class Mem(keyring.backend.KeyringBackend):
    priority = 1
    d = {}
    def set_password(self, s, u, p): Mem.d[(s, u)] = p
    def get_password(self, s, u): return Mem.d.get((s, u))
    def delete_password(self, s, u): Mem.d.pop((s, u), None)
keyring.set_keyring(Mem())
from yoofree import vault
vault.trust_backend_for_tests(Mem)

from media import sample
from fake_yoosee import FakeYoosee
import main
from app.store import Camera, CameraStore, MAX_CAMERAS
from app.probe import match_moved
from yoofree.discovery import Device

def wait(cond, t=25):
    end = time.time() + t
    while time.time() < end and not cond():
        app.processEvents(); time.sleep(0.02)
    return bool(cond())

ok_all = True
def check(name, cond, extra=""):
    global ok_all
    ok_all &= bool(cond)
    print(("OK   " if cond else "FALHA"), name, extra)

h264, hevc = open(sample("h264"), "rb").read(), open(sample("hevc"), "rb").read()
fakes = [FakeYoosee(h264), FakeYoosee(h264, bundle=False), FakeYoosee(h264), FakeYoosee(hevc, "hevc")]
store = CameraStore()
for i, f in enumerate(fakes):
    store.add(Camera(name=f"Cam {i+1}", host="127.0.0.1", port=f.port, profile="yoosee"), password=f"senha{i}")
check("json sem senha", "senha0" not in open(store.path, encoding="utf-8").read())
check("senha no cofre", store.password(store.cameras[0]) == "senha0")

# --- 1) abre, conecta sozinho nas 4, grade 2x2 ---
w = main.MainWindow(store=CameraStore(), auto_open_dialog=False)
w.show()
check("4 cameras ao vivo (conexao automatica)", wait(lambda: all(t.live for t in w.tiles)),
      [t.live for t in w.tiles])
pos = sorted(w.grid.getItemPosition(w.grid.indexOf(t))[:2] for t in w.tiles)
check("grade 2x2", pos == [(0, 0), (0, 1), (1, 0), (1, 1)], pos)
check("codecs", [t.session.codec for t in w.tiles] == ["h264", "h264", "h264", "hevc"],
      [t.session.codec for t in w.tiles])

# --- 2) gravacao manual (H.264 e H.265) ---
for idx in (0, 3):
    t = w.tiles[idx]
    t.btn_rec.click()
    check(f"REC iniciou cam {idx+1}", t.session.recording)
    time.sleep(0); wait(lambda: False, 3)
    t.btn_rec.click()
    files = glob.glob(os.path.join(rec, f"Cam {idx+1}", "*", "*.mp4"))
    n = 0
    if files:
        with av.open(files[0]) as c:
            n = sum(1 for _ in c.decode(c.streams.video[0]))
    check(f"arquivo cam {idx+1} grava e decodifica", files and n > 30, f"{os.path.basename(files[0]) if files else None} quadros={n}")

# --- 3) PTZ individual ---
t = w.tiles[1]
t.btn_ptz.setChecked(True)
btns = [b for b in t.ptz_box.findChildren(QPushButton)]
left = next(b for b in btns if b.text() == "←")
left.pressed.emit(); left.released.emit()
wait(lambda: any("ptzCmd: STOP" in r for r in fakes[1].requests), 5)
reqs = " ".join(fakes[1].requests)
check("PTZ esquerda + STOP so na cam 2", "ptzCmd: LEFT" in reqs and "ptzCmd: STOP" in reqs
      and not any("ptzCmd" in r for r in fakes[0].requests))

# --- 4) movimento: auto-gravar ---
t = w.tiles[2]
t.btn_auto.setChecked(True)
check("flag auto salvo no json", json.load(open(store.path))["cameras"][2]["auto_rec_motion"] is True)
got = wait(lambda: t.session.recording and t.rec_reason == "motion", 20)
check("movimento detectou e comecou a gravar", got, f"moving={t.moving}")
t._finish_recording()
mov = glob.glob(os.path.join(rec, "Cam 3", "*", "*_mov.mp4"))
check("arquivo *_mov.mp4 criado", bool(mov) and os.path.getsize(mov[0]) > 1000)

# --- 5) ampliar / voltar ---
w.toggle_focus(w.tiles[0])
check("ampliar esconde as outras", w.tiles[0].isVisible() and not any(x.isVisible() for x in w.tiles[1:]))
w.toggle_focus(w.tiles[0])
check("voltar mostra todas", all(x.isVisible() for x in w.tiles))

# --- 6) fecha e reabre: conecta sozinho, senha vem do cofre ---
w.close(); wait(lambda: False, 1)
w2 = main.MainWindow(store=CameraStore(), auto_open_dialog=False); w2.show()
check("reabrir: 4 cameras voltam sozinhas", wait(lambda: all(t.live for t in w2.tiles)))
check("auto-rec lembrado", w2.tiles[2].cam.auto_rec_motion and w2.tiles[2].btn_auto.isChecked())

# --- 7) remover ---
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
cam4 = w2.tiles[3].cam
w2.remove_camera(w2.tiles[3])
check("remover: 3 na grade, json atualizado, senha apagada",
      len(w2.tiles) == 3 and len(CameraStore().cameras) == 3 and vault.get(cam4.id) is None)
cols = sorted(w2.grid.getItemPosition(w2.grid.indexOf(t))[:2] for t in w2.tiles)
check("3 cameras em 2x2", cols == [(0, 0), (0, 1), (1, 0)], cols)

# --- 8) limite de 10 ---
s2 = CameraStore(tempfile.mkdtemp())
for i in range(MAX_CAMERAS):
    s2.add(Camera(name=f"c{i}", host=f"10.0.0.{i}"))
try:
    s2.add(Camera(name="extra", host="10.0.0.99")); lim = False
except ValueError:
    lim = True
check("limite de 10 cameras", lim)
check("grade p/ 10 = 4 colunas", main.grid_columns(10) == 4)

# --- 9) IP mudou ---
a = Camera(name="A", host="192.168.0.5", mac="AA:BB", profile="yoosee")
b = Camera(name="B", host="192.168.0.6", profile="yoosee")
devs = [Device(ip="192.168.0.9", mac="aa:bb"), Device(ip="192.168.0.6")]
mv = match_moved([a, b], devs, live_ids={b.id})
check("reencontra por MAC", len(mv) == 1 and mv[0][0] is a and mv[0][1].ip == "192.168.0.9" and mv[0][2])
c = Camera(name="C", host="192.168.0.7", profile="yoosee")
mv = match_moved([c], [Device(ip="192.168.0.8")], live_ids=set())
check("1 offline + 1 nova = sugere (nao certo)", len(mv) == 1 and mv[0][2] is False)

# --- 10) senha recusada nao reconecta sozinho ---
bad = Camera(name="Ruim", host="127.0.0.1", port=fakes[0].port, auth_failed=True)
tile = main.CameraTile(bad, store, w2.records)
tile.start()
check("auth_failed: nao tenta conectar", tile.session.client is None and "recusada" in tile.video.text().lower())

# --- 11) janela de adicionar ---
from app.add_dialog import AddCameraDialog
dlg = AddCameraDialog(CameraStore(tempfile.mkdtemp()))
dlg.name.setText("Nova"); dlg.ip.setText("127.0.0.1")
dlg.profile.setCurrentIndex(dlg.profile.findData("yoosee")); dlg.port.setValue(fakes[0].port)
dlg.btn_test.click()
check("dialogo: teste de video ao vivo", wait(lambda: dlg._live))
dlg._add()
check("dialogo: camera montada", dlg.camera and dlg.camera.name == "Nova" and dlg.camera.port == fakes[0].port)
dlg.done(1)

w2.close()
for f in fakes: f.stop = True
print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
