"""PTZ de uma camera: modo de movimento selecionavel (v4, menu ... da camera).

Pesquisa (GitHub): nenhum projeto local resolveu o giro continuo nas Yoosee
pelo ONVIF -- PTZ-YALL/yooseeptz tratam cada ContinuousMove como um passinho
(velocidade 0,1, repetir N vezes) e o yooseeptz usa o comando proprietario
RTSP "ptzCmd" capturado no Wireshark, repetindo a cada 0,25 s. O aplicativo
oficial usa o P2P proprietario (cloudlinks), nao ONVIF. A v3 (um
ContinuousMove com Timeout longo) continuou em passinhos no aparelho real:
o firmware ignora o Timeout e executa um passo por comando.
Modos (cam.ptz_route):
- "onvif" (padrao): ContinuousMove da v3 -- e o modo que FUNCIONA
  (em passinhos, mas move). A v4 pos o RTSP como padrao e o movimento
  parou de vez no aparelho real, entao ele voltou a ser so opcao.
- "rtsp_exp" (experimental): ptzCmd proprietario repetido a cada 0,25 s
  (ritmo do yooseeptz) enquanto segura/segue, com reserva automatica
  para o ONVIF se o envio falhar.
- "absoluto": ONVIF AbsoluteMove ate a borda, Stop ao soltar/centralizar.
- "relativo": ONVIF RelativeMove de uma tela inteira, Stop idem.


Movimento CONTINUO de verdade (v3): um unico ContinuousMove (com Timeout
longo, ver onvif.py) mantem o motor girando ate o Stop. Antes o app repetia o
comando a cada 180 ms -- e cada comando novo reinicia o "passo" nessas
cameras, entao ela andava em passinhos lentos, segurando a seta ou seguindo
pessoa, em vez de girar direto como no aplicativo oficial.

Aqui o send() e uma sessao: send("LEFT") comeca (ou mantem) o movimento,
send("LEFT") de novo e so um sinal de vida (nao vai nada para a rede),
send("RIGHT") troca a direcao sem Stop no meio, send("STOP") para. A
renovacao do Timeout sai sozinha a cada RENEW_SECS, sem Stop entre
renovacoes. Se o sinal de vida parar por LEASE_SECS (janela travou/fechou),
para sozinho por seguranca.

Os comandos saem numa thread propria (HTTP pode demorar): a interface nunca trava.
"""

import logging
import queue
import threading
import time

from PySide6.QtCore import QObject, Signal

from .onvif import OnvifClient

log = logging.getLogger("cameras")

RENEW_SECS = 0.10    # v6: o firmware executa UM passo por comando e ignora o
                     # Timeout (confirmado no aparelho: continuo, absoluto e
                     # relativo andam igual, em passinhos). Entao repete o
                     # comando rapido: passo atras de passo vira giro continuo.
                     # Antes repetia so a cada 10 s: um passinho, 10 s parado.
RTSP_REPEAT = 0.25   # s entre ptzCmd repetidos (ritmo do yooseeptz; 0,12 da v4 quebrou o movimento)
LEASE_SECS = 6.0     # sem sinal de vida por este tempo: Stop de seguranca


class PtzDriver(QObject):
    info = Signal(str)   # texto para mostrar ao lado das setas

    def __init__(self, cam, get_password, rtsp_send, parent=None):
        super().__init__(parent)
        self.cam, self.get_password, self.rtsp_send = cam, get_password, rtsp_send
        self.mode = None            # None (ainda nao sabe) | "onvif" | "rtsp"
        self._client = None
        self._q = queue.Queue(maxsize=8)
        self._alive = True
        self._active = None         # direcao girando agora (None = parado)
        self._factor = 1.0          # fracao da velocidade configurada (tracking perto do centro)
        self._renew_at = 0.0
        self._lease_until = 0.0
        threading.Thread(target=self._loop, daemon=True, name="ptz").start()

    def send(self, cmd, factor=1.0):
        """Comeca/mantem o movimento continuo em `cmd`, ou para com "STOP".

        Repetir a mesma direcao e so sinal de vida: nada vai para a rede
        (repetir o comando e o que fazia a camera andar em passinhos).
        `factor` (0..1) escala a velocidade; mudar bastante no meio do
        movimento manda um ContinuousMove novo com a velocidade nova, sem
        Stop -- e assim que o Seguir desacelera perto do centro."""
        if cmd == "STOP":   # comandos de mover ainda na fila ficaram obsoletos
            try:
                while True:
                    self._q.get_nowait()
            except queue.Empty:
                pass
        try:
            self._q.put_nowait((cmd, float(factor)))
        except queue.Full:
            try:  # a camera so precisa do mais recente
                self._q.get_nowait()
            except queue.Empty:
                pass
            self._q.put_nowait((cmd, float(factor)))

    @property
    def active(self):
        return self._active

    def reset(self):
        """Credenciais/IP mudaram: descobre de novo qual caminho funciona."""
        self.mode = None
        self._client = None
        self._active = None

    def close(self):
        if self._active is not None:
            self.send("STOP")
        self._alive = False
        self._q.put(None)

    def _client_for(self):
        if self._client is None:
            self._client = OnvifClient(self.cam.host, self.cam.onvif_port, self.cam.user,
                                       self.get_password() or "", ptz_path=self.cam.onvif_ptz_path)
            self._client.sync_clock()
        return self._client

    def _loop(self):
        while self._alive:
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                item = None
                self._tick()        # renovacao / lease vencido
                continue
            if item is None:
                # close(): se ainda estava girando, o STOP ja foi enfileirado
                # antes; drena o que restou para nao deixar o motor ligado
                try:
                    while True:
                        cmd, factor = self._q.get_nowait()
                        self._apply(cmd, factor)
                except queue.Empty:
                    pass
                return
            cmd, factor = item
            try:
                self._apply(cmd, factor)
            except Exception as e:  # noqa: BLE001
                log.info("[%s] PTZ erro inesperado: %s", self.cam.name, e)

    def _tick(self):
        if self._active is None:
            return
        now = time.monotonic()
        if now > self._lease_until:
            log.info("[%s] PTZ: sem sinal de vida, parando por seguranca", self.cam.name)
            self._apply("STOP", 1.0)
        elif now >= self._renew_at:
            self._run(self._active, self._factor)   # repete/renova conforme o modo
            self._renew_at = now + self._repeat_secs()

    def _apply(self, cmd, factor):
        now = time.monotonic()
        if cmd == "STOP":
            self._active = None
            self._run("STOP", 1.0)   # sempre: barato e garante motor parado
            return
        self._lease_until = now + LEASE_SECS
        if cmd == self._active and abs(factor - self._factor) < 0.2:
            return                  # ja esta girando assim: so sinal de vida
        if cmd == self._active and self._route() == "rtsp_exp":
            self._factor = factor   # so muda o ritmo da repeticao, sem comando novo
            return
        self._active, self._factor = cmd, factor
        self._renew_at = now + self._repeat_secs()
        self._run(cmd, factor)

    def _route(self):
        route = getattr(self.cam, "ptz_route", "onvif") or "onvif"
        return "onvif" if route == "rtsp" else route  # "rtsp" da v4 = padrao quebrado: migra

    def _repeat_secs(self):
        if self._route() == "rtsp_exp" and self.mode != "onvif":
            return max(0.15, RTSP_REPEAT / max(0.2, self._factor))
        return RENEW_SECS

    def _run(self, cmd, factor=1.0):
        route = self._route()
        if route == "rtsp_exp" and self.mode != "onvif":
            if self.rtsp_send(cmd) is not False:
                if self.mode is None:
                    self.mode = "rtsp"
                    self.info.emit("via RTSP experimental (ptzCmd da Yoosee)")
                return
            # ptzCmd nao saiu (sessao caida/camera recusou): nao fica sem
            # movimento -- cai para o ONVIF continuo, que funciona.
            log.info("[%s] PTZ: ptzCmd falhou; caindo para ONVIF", self.cam.name)
            self.info.emit("RTSP não respondeu — usando ONVIF")
            self.mode = None
            route = "onvif"
        if self.mode != "rtsp":
            c = self._client_for()
            c.speed = max(0.05, float(self.cam.ptz_speed) * factor)
            r = c.command(cmd, route)
            log.info("[%s] ONVIF PTZ %s -> %s (login=%s, endereco=%s, formato=%s)", self.cam.name, cmd,
                     r.why(), c.mode, c.path, c.variant)
            if r.sent:
                if self.mode is None:
                    self.info.emit(f"via ONVIF {route} ✔" if r.ok else
                                   "via ONVIF (a câmera não confirma — normal na Yoosee)")
                self.mode = "onvif"
                return
            if self.mode is None:
                self.mode = "rtsp"
                if r.unreachable:
                    motivo = f"porta {self.cam.onvif_port} não responde"
                elif r.auth_problem:
                    motivo = "pede usuário/senha (ou a senha está errada)"
                else:
                    motivo = r.why()[:50]
                self.info.emit(f"ONVIF indisponível: {motivo}. Usando RTSP")
                log.info("[%s] PTZ: ONVIF nao funcionou (%s); usando o comando RTSP", self.cam.name, r.why())
            else:
                return  # ONVIF ja funcionou antes: falha pontual, nao troca de caminho
        self.rtsp_send(cmd)
