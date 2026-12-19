"""v3: movimento continuo (sem passinhos), audio limpo e video sem borrao."""
import os, sys, time
sys.path.insert(0, os.path.dirname(__file__)); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtWidgets import QApplication
app = QApplication(sys.argv)
from fake_onvif import FakeOnvif
from app.store import Camera
from app.ptz import PtzDriver
from app.onvif import OnvifClient
from app.audio import G711Decoder, clean_pcm, upsample, PT_PCMA, PT_PCMU
from yoofree.hevc import HevcDepacketizer

ok_all = True
def check(name, cond, extra=""):
    global ok_all; ok_all &= bool(cond); print(("OK   " if cond else "FALHA"), name, extra)
def wait(cond, t=6):
    end = time.time() + t
    while time.time() < end and not cond(): app.processEvents(); time.sleep(0.02)
    return bool(cond())

# ---- PtzDriver: um comando gira continuo; repetir nao vai para a rede ----
onv = FakeOnvif()
cam = Camera(name="T", host="127.0.0.1", onvif_port=onv.port, ptz_route="onvif")
drv = PtzDriver(cam, lambda: "", lambda c: None)
drv.send("LEFT")
check("um ContinuousMove com Timeout longo", wait(lambda: onv.ops() == [("Move", -1.0, 0.0)]) and onv.timeouts == [30], (onv.ops(), onv.timeouts))
for _ in range(10): drv.send("LEFT"); time.sleep(0.05)
time.sleep(0.4)
check("segurando (sinal de vida): nenhum comando novo na rede", len(onv.ops()) == 1, onv.ops())
drv.send("RIGHT")   # troca de direcao sem Stop no meio
check("troca de direcao sem Stop entre", wait(lambda: len(onv.ops()) == 2) and onv.ops()[1] == ("Move", 1.0, 0.0), onv.ops())
drv.send("RIGHT", 0.4)  # desacelera (tracking perto do centro), sem Stop
check("mudar velocidade sem Stop", wait(lambda: len(onv.ops()) == 3) and onv.ops()[2] == ("Move", 0.4, 0.0), onv.ops())
drv.send("STOP")
check("soltar: um Stop", wait(lambda: onv.ops()[-1][0] == "Stop") and [o[0] for o in onv.ops()].count("Stop") == 1, onv.ops())
drv.close()

# firmware que recusa <Timeout>: tenta sem e lembra
onv2 = FakeOnvif(); onv2.reject_timeout = True
c = OnvifClient("127.0.0.1", onv2.port)
r = c.move("LEFT")
check("Timeout recusado: repete sem Timeout e move", r.sent and onv2.timeouts == [30, None] and not c.timeout_ok, onv2.timeouts)
c.move("RIGHT")
check("...e nao insiste no Timeout depois", onv2.timeouts == [30, None, None], onv2.timeouts)

# ---- audio: lei trocada e taxa ----
def encode_alaw(x):
    # codificador A-law simples via tabela inversa aproximada (busca o codigo mais perto)
    from app.audio import ALAW
    idx = np.abs(ALAW.astype(int)[None, :] - x[:, None]).argmin(axis=1)
    return idx.astype(np.uint8).tobytes()
def encode_ulaw(x):
    from app.audio import ULAW
    idx = np.abs(ULAW.astype(int)[None, :] - x[:, None]).argmin(axis=1)
    return idx.astype(np.uint8).tobytes()

rng = np.random.default_rng(2)
t = np.arange(8000) / 8000
voice = (9000 * np.sin(2 * np.pi * 220 * t) + 5000 * np.sin(2 * np.pi * 440 * t)).astype(int)
for nome, enc, declarado, esperado in (("A-law anunciado como mu-law", encode_alaw, PT_PCMU, PT_PCMA),
                                       ("mu-law anunciado como A-law", encode_ulaw, PT_PCMA, PT_PCMU),
                                       ("A-law certo", encode_alaw, PT_PCMA, PT_PCMA)):
    code = enc(voice)
    dec = G711Decoder(); out = []
    for i in range(0, 8000, 160):
        out += dec.decode(code[i:i + 160], declarado, i)
    check(f"lei detectada: {nome}", dec.law == esperado and dec.rate == 8000 and out, (dec.law, dec.rate))
# pacote de 320 a 16 kHz
t16 = np.arange(16000) / 16000
code = encode_alaw((9000 * np.sin(2 * np.pi * 220 * t16)).astype(int))
dec = G711Decoder()
for i in range(0, 16000, 320):
    dec.decode(code[i:i + 320], PT_PCMA, i)
check("taxa 16 kHz pelo pacote de 320", dec.rate == 16000, dec.rate)
# primeiro delta mentiroso (duplicado) nao trava a taxa
dec = G711Decoder(); code8 = encode_alaw(voice)
dec.decode(code8[:160], PT_PCMA, 1000); dec.decode(code8[160:320], PT_PCMA, 1000)
for i in range(320, 8000, 160):
    dec.decode(code8[i:i + 160], PT_PCMA, 1000 + i)
check("delta inicial duplicado nao trava taxa errada", dec.rate == 8000, dec.rate)

# ---- limpeza: chiado de fundo cai, voz fica ----
state = {}
hiss = rng.normal(0, 500, 8000).astype("<i2").tobytes()
out_hiss = np.concatenate([clean_pcm(hiss[i:i + 320], 8000, state) for i in range(0, 8000, 320)])
check("gate: chiado de fundo bem atenuado", np.sqrt(np.mean(out_hiss[-4000:] ** 2)) < 250,
      round(float(np.sqrt(np.mean(out_hiss[-4000:] ** 2)))))
state = {}
for i in range(0, 8000, 320): clean_pcm(hiss[i:i + 320], 8000, state)   # aprende o piso
voz = (voice + rng.normal(0, 500, 8000)).astype("<i2").tobytes()
out_voz = np.concatenate([clean_pcm(voz[i:i + 320], 8000, state) for i in range(0, 8000, 320)])
check("gate: voz passa (RMS preservado/amplificado contido)",
      np.sqrt(np.mean(out_voz[-4000:] ** 2)) > 4000, round(float(np.sqrt(np.mean(out_voz[-4000:] ** 2)))))
# ronco de 60 Hz some no passa-altas
state = {}
hum = (8000 * np.sin(2 * np.pi * 60 * t)).astype("<i2").tobytes()
out_hum = np.concatenate([clean_pcm(hum[i:i + 320], 8000, state) for i in range(0, 8000, 320)])
check("passa-altas: ronco 60 Hz atenuado", np.sqrt(np.mean(out_hum[-4000:] ** 2)) < 1500,
      round(float(np.sqrt(np.mean(out_hum[-4000:] ** 2)))))
# upsample continuo sem degrau nas emendas
state = {}
pcm = (9000 * np.sin(2 * np.pi * 440 * t)).astype("<i2").tobytes()
out = np.concatenate([np.frombuffer(upsample(pcm[i:i + 320], 8000, state), "<i2")
                      for i in range(0, len(pcm), 320)]).astype(float)
check("upsample 48 kHz sem estalido nas emendas", len(out) == 48000 and np.abs(np.diff(out)).max() < 2500,
      (len(out), int(np.abs(np.diff(out)).max())))

# ---- video: AU corrompido nao vai ao decoder (borrao), volta no keyframe ----
def nal(tipo, dados=b"\x01\x02\x03"):
    return bytes([(tipo << 1) & 0x7E, 1]) + dados
d = HevcDepacketizer()
au = d.on_rtp_payload(nal(19), True, 100)          # keyframe (IDR 19)
check("keyframe entregue", au is not None and d.is_keyframe(au.nals))
au = d.on_rtp_payload(nal(1), True, 200)
check("quadro normal entregue", au is not None)
d.note_loss()                                       # perdeu pacote no proximo AU
au = d.on_rtp_payload(nal(1), True, 300)
check("AU com perda descartado (sem borrao)", au is None)
au = d.on_rtp_payload(nal(1), True, 400)
check("seguintes descartados ate keyframe", au is None)
au = d.on_rtp_payload(nal(19), True, 500)
check("volta no keyframe limpo", au is not None)
au = d.on_rtp_payload(nal(1), True, 600)
check("e continua normal depois", au is not None)


# ---- v4: modos de movimento selecionaveis ----
sent = []
cam2 = Camera(name="T2", host="127.0.0.1", onvif_port=onv.port, ptz_route="rtsp_exp")
drv2 = PtzDriver(cam2, lambda: "", sent.append)
drv2.send("LEFT")
check("rtsp: ptzCmd imediato", wait(lambda: sent[:1] == ["LEFT"]), sent)
check("rtsp_exp: repete no ritmo 0,25s segurando", wait(lambda: sent.count("LEFT") >= 3, 2), sent)
drv2.send("STOP")
check("rtsp: soltar manda STOP", wait(lambda: sent[-1] == "STOP"), sent)
n = len(sent); time.sleep(0.4)
check("rtsp: parado nao repete mais", len(sent) == n, sent)
drv2.close()

for route, op in (("absoluto", "AbsoluteMove"), ("relativo", "RelativeMove")):
    onv3 = FakeOnvif()
    cam3 = Camera(name="T3", host="127.0.0.1", onvif_port=onv3.port, ptz_route=route)
    drv3 = PtzDriver(cam3, lambda: "", lambda c: None)
    drv3.send("RIGHT")
    check(f"{route}: {op} ate a borda", wait(lambda: onv3.ops() == [(op, 1.0, 0.0)]), onv3.ops())
    drv3.send("STOP")
    check(f"{route}: Stop ao soltar", wait(lambda: onv3.ops()[-1][0] == "Stop"), onv3.ops())
    drv3.close()


# ---- v5: padrao e ONVIF; rtsp quebrado cai para ONVIF ----
check("v5: padrao da camera e onvif", Camera().ptz_route == "onvif", Camera().ptz_route)
onv4 = FakeOnvif()
cam4 = Camera(name="T4", host="127.0.0.1", onvif_port=onv4.port, ptz_route="rtsp_exp")
drv4 = PtzDriver(cam4, lambda: "", lambda c: False)   # ptzCmd nunca sai
drv4.send("LEFT")
check("v5: ptzCmd falhando cai para ONVIF", wait(lambda: onv4.ops() == [("Move", -1.0, 0.0)]), onv4.ops())
drv4.send("STOP")
check("v5: Stop apos reserva", wait(lambda: onv4.ops() and onv4.ops()[-1][0]=="Stop"), onv4.ops())
drv4.close()
cam5 = Camera(name="T5", host="127.0.0.1", onvif_port=onv4.port, ptz_route="rtsp")  # salvo pela v4
drv5 = PtzDriver(cam5, lambda: "", lambda c: (_ for _ in ()).throw(AssertionError("rtsp nao devia ser usado")))
check("v5: rota rtsp da v4 migra para onvif", drv5._route() == "onvif", drv5._route())
drv5.close()


print("\nRESULTADO:", "TUDO OK" if ok_all else "HA FALHAS")
sys.exit(0 if ok_all else 1)
