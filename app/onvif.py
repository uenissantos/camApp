"""Cliente ONVIF minimo para PTZ de cameras Yoosee/GW (servidor SOAP na porta 5000).

Formato copiado do script testado em Yoosee (gist raspiduino/549803f8...) e da
documentacao victorbillyph/Yoosee-camera-documentation:
- enderecos: /onvif/deviceio_service (usado no script) e /onvif/ptz_service (documentacao)
- cabecalho HTTP com action="http://www.onvif.org/ver20/ptz/wsdl/<Operacao>"
- login WS-Security UsernameToken (digest), horario com milissegundos, nonce novo a cada pedido
- perfil IPCProfilesToken0, velocidade 0,5
- ContinuousMove COM <Timeout> longo (PT30S): sem ele vale o DefaultPTZTimeout
  da camera, que nessas Yoosee e curtissimo -- cada comando vira um "passinho"
  e repetir o comando so reinicia o passo (movimento picotado, nunca continuo).
  Com Timeout longo o motor gira direto ate o Stop; a renovacao (antes de
  expirar, sem Stop no meio) fica no PtzDriver. Se o firmware recusar o
  Timeout (Fault), tenta de novo sem ele e lembra.
- na Yoosee o Stop normalmente NAO recebe resposta, e esperar a resposta do
  ContinuousMove pode atrapalhar: "sem resposta" conta como enviado.
"""

import base64
import hashlib
import os
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

PTZ_PATHS = ["/onvif/deviceio_service", "/onvif/ptz_service"]
PATH_CHOICES = {"deviceio": PTZ_PATHS[0], "ptz": PTZ_PATHS[1]}
MEDIA_PATH = "/onvif/media_service"
DEVICE_PATH = "/onvif/device_service"
DEFAULT_PROFILE = "IPCProfilesToken0"
SPEED = 0.5
MOVE_TIMEOUT = 30   # s de movimento continuo por ContinuousMove (renovado pelo PtzDriver)

A_MOVE = "http://www.onvif.org/ver20/ptz/wsdl/ContinuousMove"
A_ABS = "http://www.onvif.org/ver20/ptz/wsdl/AbsoluteMove"
A_REL = "http://www.onvif.org/ver20/ptz/wsdl/RelativeMove"
A_STOP = "http://www.onvif.org/ver20/ptz/wsdl/Stop"
A_PROFILES = "http://www.onvif.org/ver10/media/wsdl/GetProfiles"
A_TIME = "http://www.onvif.org/ver10/device/wsdl/GetSystemDateAndTime"

WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PWD_DIGEST = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
NONCE_ENC = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"

# direcao -> (pan x, tilt y)
DIRECTIONS = {"LEFT": (-1.0, 0.0), "RIGHT": (1.0, 0.0), "UP": (0.0, 1.0), "DOWN": (0.0, -1.0)}


@dataclass
class Result:
    ok: bool = False              # a camera respondeu OK (sem Fault)
    status: int = 0
    fault: str = ""
    text: str = ""
    error: str = ""
    auth_problem: bool = False    # 401/403 ou Fault de autenticacao
    unreachable: bool = False     # nem conectou na porta
    no_response: bool = False     # conectou, enviou, e a camera nao respondeu (normal na Yoosee)

    @property
    def sent(self):
        return self.ok or self.no_response

    def why(self):
        if self.ok:
            return "ok"
        if self.no_response:
            return "enviado, sem resposta (normal na Yoosee)"
        if self.error:
            return self.error
        return f"HTTP {self.status}" + (f" — {self.fault}" if self.fault else "")


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _envelope(body, header=""):
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
            f'{header}<s:Body xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            f'xmlns:xsd="http://www.w3.org/2001/XMLSchema">{body}</s:Body></s:Envelope>')


def wsse_header(user, password, offset=0.0, nonce=None, created=None):
    nonce = nonce if nonce is not None else os.urandom(16)
    if created is None:
        now = datetime.now(timezone.utc) + timedelta(seconds=offset)
        created = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return (f'<s:Header><Security s:mustUnderstand="1" xmlns="{WSSE_NS}"><UsernameToken>'
            f"<Username>{_esc(user)}</Username>"
            f'<Password Type="{PWD_DIGEST}">{digest}</Password>'
            f'<Nonce EncodingType="{NONCE_ENC}">{base64.b64encode(nonce).decode()}</Nonce>'
            f'<Created xmlns="{WSU_NS}">{created}</Created>'
            "</UsernameToken></Security></s:Header>")


def _fault(text):
    if not re.search(r"<[^>]*Fault[ >]", text):
        return ""
    m = re.search(r"<[^>]*(?:Text|faultstring)[^>]*>(.*?)</", text, re.S) or \
        re.search(r"<[^>]*Subcode[^>]*>\s*<[^>]*Value[^>]*>(.*?)</", text, re.S)
    return (m.group(1).strip() if m else "Fault")[:120]


def _complete(buf):
    head, sep, body = buf.partition(b"\r\n\r\n")
    if not sep:
        return False
    m = re.search(rb"(?i)content-length:\s*(\d+)", head)
    return bool(m) and len(body) >= int(m.group(1))


class OnvifClient:
    def __init__(self, host, port=5000, user="admin", password="", timeout=3.0, ptz_path="auto"):
        self.host, self.port = host, int(port)
        self.user, self.password = user, password
        self.timeout = timeout
        self.ptz_path = ptz_path        # auto | deviceio | ptz
        self.mode = None                # login que funcionou: wsse | none
        self.path = None                # endereco do PTZ que funcionou
        self.variant = "gist"           # formato do ContinuousMove que funcionou
        self.profile = DEFAULT_PROFILE
        self.offset = 0.0               # relogio da camera - relogio do PC (s)
        self.profile_known = False
        self.speed = SPEED
        self.timeout_ok = True   # False se o firmware recusou o <Timeout>
        self._warm = False              # depois do 1o comando OK nao espera mais a resposta

    # --- HTTP/SOAP cru (controle total sobre quanto esperar a resposta) ---
    def _post(self, path, body, action, wsse, read_timeout):
        header = wsse_header(self.user, self.password, self.offset) if wsse else ""
        data = _envelope(body, header).encode("utf-8")
        req = (f"POST {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
               f'Content-Type: application/soap+xml; charset=utf-8; action="{action}"\r\n'
               f"Content-Length: {len(data)}\r\nConnection: Close\r\n\r\n").encode() + data
        try:
            s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            return Result(error=f"não conectou na porta {self.port} ({type(e).__name__})", unreachable=True)
        buf = b""
        try:
            s.sendall(req)
            s.settimeout(read_timeout)
            while len(buf) < 65536:
                try:
                    chunk = s.recv(8192)
                except OSError:      # timeout ou reset: para de esperar
                    break
                if not chunk:
                    break
                buf += chunk
                if _complete(buf):
                    break
        except OSError:
            pass
        finally:
            s.close()
        if not buf:
            return Result(no_response=True)
        head, _, rest = buf.partition(b"\r\n\r\n")
        m = re.match(rb"HTTP/\d\.\d (\d+)", head)
        status = int(m.group(1)) if m else 0
        text = rest.decode("utf-8", "replace")
        fault = _fault(text)
        ok = bool(m) and status < 300 and not fault
        auth = status in (401, 403) or bool(re.search(r"author|auth|password|credential|sender", fault, re.I))
        return Result(ok=ok, status=status, fault=fault, text=text, auth_problem=(not ok and auth))

    def _modes(self):
        order = ["wsse", "none"] if self.password else ["none", "wsse"]
        if self.mode in order:
            order.remove(self.mode)
            order.insert(0, self.mode)
        return order

    def call(self, path, body, action, read_timeout):
        """Tenta o login (com senha: WS-Security primeiro) e lembra o que funcionou."""
        last = Result(error="sem tentativa")
        for mode in self._modes():
            last = self._post(path, body, action, mode == "wsse", read_timeout)
            if last.sent:
                self.mode = mode
                return last
            if last.unreachable or not last.auth_problem:
                return last
        return last

    def _ptz_paths(self):
        if self.ptz_path in PATH_CHOICES:
            return [PATH_CHOICES[self.ptz_path]]
        first = self.path or PTZ_PATHS[0]
        return [first] + [p for p in PTZ_PATHS if p != first]

    def ptz_call(self, body, action, read_timeout):
        last = Result(error="sem tentativa")
        for path in self._ptz_paths():
            last = self.call(path, body, action, read_timeout)
            if last.sent:
                self.path = path
                return last
            if last.unreachable or last.auth_problem or "timeout" in (last.fault or "").lower():
                return last   # timeout recusado: outro endereco nao muda, quem trata e o move()
        return last  # nenhum endereco serviu

    # --- operacoes ---
    def sync_clock(self):
        r = self._post(DEVICE_PATH, '<GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/>',
                       A_TIME, False, 1.5)
        m = re.search(r"UTCDateTime.*?Hour>(\d+)<.*?Minute>(\d+)<.*?Second>(\d+)<.*?Year>(\d+)<.*?Month>(\d+)<.*?Day>(\d+)<",
                      r.text, re.S)
        if r.ok and m:
            h, mi, s, y, mo, d = map(int, m.groups())
            cam = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
            self.offset = (cam - datetime.now(timezone.utc)).total_seconds()
        return r

    def load_profile(self):
        r = self.call(MEDIA_PATH, '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>', A_PROFILES, 1.5)
        if r.ok:
            tokens = re.findall(r'Profiles[^>]*\btoken="([^"]+)"', r.text)
            if tokens:
                self.profile, self.profile_known = tokens[0], True
        return r

    def _move_body(self, x, y, variant, timeout=MOVE_TIMEOUT):
        # Timeout longo = movimento CONTINUO de verdade ate o Stop (sem ele a
        # camera para sozinha no timeout padrao dela, curtissimo: "passinhos")
        t = f"<Timeout>PT{int(timeout)}S</Timeout>" if timeout else ""
        if variant == "gist":   # formato do script testado em Yoosee
            return ('<ContinuousMove xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
                    f"<ProfileToken>{self.profile}</ProfileToken><Velocity>"
                    f'<PanTilt x="{x}" y="{y}" xmlns="http://www.onvif.org/ver10/schema"/>'
                    f"</Velocity>{t}</ContinuousMove>")
        tp = f"<ptz:Timeout>PT{int(timeout)}S</ptz:Timeout>" if timeout else ""
        return ('<ptz:ContinuousMove xmlns:ptz="http://www.onvif.org/ver20/ptz/wsdl">'   # formato da documentacao
                f"<ptz:ProfileToken>{self.profile}</ptz:ProfileToken>"
                f'<ptz:Velocity><ptz:PanTilt x="{x}" y="{y}"/></ptz:Velocity>{tp}</ptz:ContinuousMove>')

    def move(self, direction):
        x, y = DIRECTIONS[direction]
        x, y = round(x * self.speed, 2), round(y * self.speed, 2)
        wait = 0.03 if self._warm else 1.2   # v6: repeticao rapida nao espera resposta
        last = Result(error="sem tentativa")
        for variant in [self.variant] + [v for v in ("gist", "doc") if v != self.variant]:
            last = self.ptz_call(self._move_body(x, y, variant,
                                                 MOVE_TIMEOUT if self.timeout_ok else 0), A_MOVE, wait)
            if not last.sent and self.timeout_ok and "timeout" in (last.fault or "").lower():
                # firmware que nao aceita <Timeout>: repete sem e nao insiste mais
                self.timeout_ok = False
                last = self.ptz_call(self._move_body(x, y, variant, 0), A_MOVE, wait)
            if last.sent:
                self.variant = variant
                self._warm = True
                return last
            if last.unreachable or last.auth_problem:
                return last
        return last

    def stop(self):
        return self.ptz_call(
            '<Stop xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{self.profile}</ProfileToken><PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>",
            A_STOP, 0.3)

    def _goto_body(self, op, x, y):
        # AbsoluteMove/RelativeMove (v4): manda ir ate a borda (ou deslocar uma
        # tela inteira) com velocidade maxima; o motor varre continuo ate o
        # Stop. Firmwares que picotam o ContinuousMove em passinhos costumam
        # executar o "ir ate la" direto, como no aplicativo oficial.
        return (f'<{op} xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
                f"<ProfileToken>{self.profile}</ProfileToken>"
                f'<{"Position" if op == "AbsoluteMove" else "Translation"}>'
                f'<PanTilt x="{x}" y="{y}" xmlns="http://www.onvif.org/ver10/schema"/>'
                f'</{"Position" if op == "AbsoluteMove" else "Translation"}>'
                f'<Speed><PanTilt x="{self.speed}" y="{self.speed}" '
                f'xmlns="http://www.onvif.org/ver10/schema"/></Speed></{op}>')

    def goto(self, direction, op):
        x, y = DIRECTIONS[direction]
        wait = 0.03 if self._warm else 1.2
        r = self.ptz_call(self._goto_body(op, x, y), A_ABS if op == "AbsoluteMove" else A_REL, wait)
        if r.sent:
            self._warm = True
        return r

    def command(self, cmd, route="onvif"):
        if cmd == "STOP":
            return self.stop()
        if route == "absoluto":
            return self.goto(cmd, "AbsoluteMove")
        if route == "relativo":
            return self.goto(cmd, "RelativeMove")
        return self.move(cmd)


def diagnose(host, port, user, password, say, move=False):
    """Roda o fluxo ONVIF e conta o que a camera responde. Com move=True testa os 2 enderecos."""
    import time as _t
    say(f"--- ONVIF {host}:{port} (usuario {user}, senha {'informada' if password else 'em branco'}) ---")

    def show(label, r):
        say(f"{label}: {r.why()}")
        if not r.ok and r.text:
            snip = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text)).strip()[:160]
            if snip:
                say(f"   resposta da câmera: {snip}")
    c = OnvifClient(host, port, user, password)
    show("GetSystemDateAndTime (sem login)", c.sync_clock())
    say(f"   relógio da câmera {c.offset:+.0f} s em relação ao PC")
    show("GetProfiles", c.load_profile())
    say(f"   perfil usado: {c.profile}" + ("" if c.profile_known else " (padrão da Yoosee; não lido da câmera)"))
    if move:
        say("Teste de movimento — observe a câmera:")
        plan = [("deviceio", "RIGHT", "direita"), ("ptz", "LEFT", "esquerda")]
        for key, direction, nome in plan:
            t = OnvifClient(host, port, user, password, ptz_path=key)
            t.offset, t.profile = c.offset, c.profile
            say(f"  [{PATH_CHOICES[key]}] mover para {nome}…")
            r = t.move(direction)
            say(f"     ContinuousMove: {r.why()} (login={t.mode}, formato={t.variant})")
            _t.sleep(0.9)
            r = t.stop()
            say(f"     Stop: {r.why()}")
            _t.sleep(1.5)
        say("Qual deles mexeu a câmera?  deviceio_service = direita;  ptz_service = esquerda.")
        say("Anote e escolha em ⋯ > Endereço ONVIF do PTZ (ou deixe em Automático).")
    say("--- fim ONVIF ---")
    return c
