"""Diagnostico de cameras novas: sondagem RTSP/portas/ONVIF (so leitura, sem senha)
e varredura da rede. Usado pelo botao "Conectar nova camera"."""

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QThread, Signal

from yoofree import discovery


PROBE_PATHS = ["/", "/onvif1", "/onvif2", "/live/ch0", "/stream1", "/11", "/Streaming/Channels/101"]


def _rtsp_talk(host, port, req, timeout=4.0):
    """Manda um pedido RTSP (sem credenciais) e devolve (cabecalho, corpo) em texto."""
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(req.encode())
        data = b""
        try:
            while b"\r\n\r\n" not in data and len(data) < 16384:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            m = re.search(rb"(?i)content-length:\s*(\d+)", head)
            want = min(int(m.group(1)), 4096) if m else 0
            while len(body) < want:
                chunk = s.recv(4096)
                if not chunk:
                    break
                body += chunk
        except socket.timeout:
            head, body = data, b""
    return head.decode("latin-1", "replace"), body.decode("latin-1", "replace")


def probe_rtsp(host, port, say):
    """Pergunta a camera o que ela aceita (OPTIONS + DESCRIBE sem login). So leitura."""
    say(f"--- sondando {host}:{port} (sem senha) ---")
    try:
        head, _ = _rtsp_talk(host, port, f"OPTIONS rtsp://{host}:{port}/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: cameras\r\n\r\n")
    except OSError as e:
        say(f"OPTIONS: sem resposta ({e})")
        return
    for line in head.splitlines():
        if line and (line.startswith("RTSP") or line.lower().startswith(("server", "public", "www-authenticate"))):
            say("OPTIONS " + line[:110])
    if not head:
        say("OPTIONS: resposta vazia (a porta pode nao ser RTSP)")
    for i, path in enumerate(PROBE_PATHS, start=2):
        try:
            head, body = _rtsp_talk(
                host, port,
                f"DESCRIBE rtsp://{host}:{port}{path} RTSP/1.0\r\nCSeq: {i}\r\nAccept: application/sdp\r\nUser-Agent: cameras\r\n\r\n")
        except OSError as e:
            say(f"DESCRIBE {path}: erro ({e})")
            continue
        first = head.splitlines()[0] if head else "(vazio)"
        extra = [l[:90] for l in head.splitlines()[1:] if l.lower().startswith("www-authenticate")]
        say(f"DESCRIBE {path}: {first} {' | '.join(extra)}")
        for l in body.splitlines():
            if l.startswith(("m=", "a=rtpmap", "a=control")):
                say("   sdp: " + l.strip()[:90])
    say("--- fim da sondagem ---")


SCAN_PORTS = [80, 81, 443, 554, 1935, 5000, 7070, 8000, 8080, 8443, 8554, 8899, 10554, 34567, 37777]
RTSP_PORTS = (554, 7070, 8554, 10554)
HTTP_PORTS = (80, 81, 5000, 8000, 8080, 8899)
ONVIF_BODY = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
              '<GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/></s:Body></s:Envelope>')


def _port_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_ports(host, say, ports=SCAN_PORTS, rtsp_ports=RTSP_PORTS, http_ports=HTTP_PORTS):
    """Descobre outras entradas da camera: portas abertas, HTTP, ONVIF e RTSP alternativo."""
    say(f"--- portas de {host} ---")
    with ThreadPoolExecutor(max_workers=len(ports)) as ex:
        opened = [p for p, ok in zip(ports, ex.map(lambda p: _port_open(host, p), ports)) if ok]
    say("abertas: " + (", ".join(map(str, opened)) if opened else "nenhuma das testadas"))
    for p in opened:
        try:
            if p in rtsp_ports:
                head, _ = _rtsp_talk(host, p, f"OPTIONS rtsp://{host}:{p}/ RTSP/1.0\r\nCSeq: 1\r\n\r\n")
                say(f"  :{p} RTSP -> {(head.splitlines() or ['(vazio)'])[0][:90]}")
            elif p in http_ports:
                head, body = _rtsp_talk(
                    host, p, f"GET / HTTP/1.0\r\nHost: {host}\r\nUser-Agent: cameras\r\n\r\n")
                lines = head.splitlines() or ["(vazio)"]
                server = next((l[:60] for l in lines if l.lower().startswith("server")), "")
                title = re.search(r"(?is)<title>(.*?)</title>", body)
                say(f"  :{p} HTTP -> {lines[0][:60]} {server} {title.group(1).strip()[:50] if title else ''}")
                head, body = _rtsp_talk(
                    host, p, f"POST /onvif/device_service HTTP/1.1\r\nHost: {host}:{p}\r\n"
                             f"Content-Type: application/soap+xml; charset=utf-8\r\nContent-Length: {len(ONVIF_BODY)}\r\n"
                             f"Connection: close\r\n\r\n{ONVIF_BODY}")
                lines = head.splitlines() or ["(vazio)"]
                onvif = "SIM" if "GetSystemDateAndTimeResponse" in body else "nao"
                say(f"  :{p} ONVIF -> {lines[0][:60]} | responde ONVIF: {onvif}")
            else:
                say(f"  :{p} aberta (nao sondada)")
        except OSError as e:
            say(f"  :{p} erro ao sondar ({e})")
    say("--- fim das portas ---")


def probe_all(host, port, say):
    probe_rtsp(host, port, say)
    probe_ports(host, say)


class ScanThread(QThread):
    """Varredura da rede fora da thread da UI."""

    progress = Signal(int, int)
    found = Signal(list)

    def __init__(self):
        super().__init__()
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        devices = discovery.scan(
            on_progress=lambda d, t: self.progress.emit(d, t),
            cancelled=lambda: self._cancel,
        )
        self.found.emit(devices)


def match_moved(cameras, devices, live_ids):
    """Acha cameras salvas que mudaram de IP.

    Devolve [(camera, device, certo)]. certo=True quando mac/serial conferem;
    certo=False e uma suposicao (1 camera offline + 1 dispositivo novo do mesmo
    tipo) e deve ser confirmada pelo usuario.
    """
    known = {c.host for c in cameras}
    found_ips = {d.ip for d in devices}
    offline = [c for c in cameras if c.id not in live_ids and c.host not in found_ips]
    unknown = [d for d in devices if d.ip not in known]
    out, used_c, used_d = [], set(), set()
    for c in offline:
        for d in unknown:
            if d.ip in used_d:
                continue
            same_mac = c.mac and d.mac and c.mac.lower() == d.mac.lower()
            same_serial = c.serial and d.serial and c.serial == d.serial
            if same_mac or same_serial:
                out.append((c, d, True))
                used_c.add(c.id)
                used_d.add(d.ip)
                break
    rest_c = [c for c in offline if c.id not in used_c]
    rest_d = [d for d in unknown if d.ip not in used_d]
    if len(rest_c) == 1 and len(rest_d) == 1 and rest_c[0].profile == rest_d[0].profile:
        out.append((rest_c[0], rest_d[0], False))
    return out


def _banner(host, port):
    """Primeiros bytes que a porta diz (ou responde a um GET). So texto imprimivel."""
    data = b""
    try:
        with socket.create_connection((host, port), timeout=2.0) as s:
            s.settimeout(1.2)
            try:
                data = s.recv(160)
            except socket.timeout:
                pass
            if not data:
                s.sendall(f"GET / HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
                try:
                    data = s.recv(400)
                except socket.timeout:
                    pass
    except OSError as e:
        return f"(erro: {e})"
    if not data:
        return "(sem resposta)"
    text = data.decode("latin-1", "replace")
    first = text.splitlines()[0] if text.splitlines() else text
    server = re.search(r"(?im)^server:\s*(.+)$", text)
    shown = "".join(c if 32 <= ord(c) < 127 else "." for c in first)[:70]
    return shown + (f" | Server: {server.group(1).strip()[:40]}" if server else "") + \
        ("" if shown.isprintable() and "." not in shown[:6] else f" | hex: {data[:12].hex(' ')}")


def full_port_scan(host, say, first=1, last=65535, workers=400, timeout=0.6):
    """Varredura TCP completa de UMA camera da rede local (IPs privados apenas)."""
    try:
        if not ipaddress.ip_address(host).is_private:
            say(f"Varredura completa só é permitida em IPs da rede local ({host} não é).")
            return []
    except ValueError:
        say(f"IP inválido: {host}")
        return []
    say(f"--- varredura completa de {host} (portas {first}-{last}) ---")
    found = []
    total = last - first + 1
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (port, ok) in enumerate(
                ex.map(lambda p: (p, _port_open(host, p, timeout)), range(first, last + 1)), start=1):
            if ok:
                found.append(port)
                say(f"  porta aberta: {port}")
            if i % 16000 == 0 and i < total:
                say(f"  … {i * 100 // total}%")
    say(f"abertas: {', '.join(map(str, found)) if found else 'nenhuma'}")
    for port in found:
        say(f"  :{port} -> {_banner(host, port)}")
    say("--- fim da varredura completa ---")
    return found
