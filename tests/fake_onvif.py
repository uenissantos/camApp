import base64, hashlib, re, threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
       'xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>%s</s:Body></s:Envelope>')
FAULT = ('<s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code><s:Reason><s:Text xml:lang="en">%s</s:Text>'
         '</s:Reason></s:Fault>')

class FakeOnvif:
    """Camera Yoosee-like.
    password: None = sem login; 'x' = exige WS-Security digest (relogio da camera conta, Created com ms).
    ptz_paths: enderecos aceitos para PTZ.  silent_stop/silent_move: fecha sem responder.
    accept_variant: 'gist' | 'doc' | 'both'.  require_action: exige action= no Content-Type."""
    def __init__(self, password=None, clock_offset=0, accept_variant="both", profile="IPCProfilesToken0",
                 ptz_paths=("/onvif/deviceio_service", "/onvif/ptz_service"), silent_stop=False,
                 silent_move=False, require_action=True):
        self.password, self.clock_offset, self.accept_variant, self.profile = password, clock_offset, accept_variant, profile
        self.ptz_paths, self.silent_stop, self.silent_move, self.require_action = set(ptz_paths), silent_stop, silent_move, require_action
        self.log = []   # (op, x, y, auth, path)
        self.timeouts = []   # Timeout de cada ContinuousMove (None = sem Timeout)
        self.reject_timeout = False
        outer = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                code, out = outer.handle(self.path, body, self.headers.get("Content-Type", ""))
                if code is None:            # silencio: fecha sem responder
                    self.close_connection = True
                    return
                data = (ENV % out).encode() if code != 404 else b"Not Found"
                self.send_response(code)
                self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def now(self):
        return datetime.now(timezone.utc) + timedelta(seconds=self.clock_offset)

    def auth_ok(self, body):
        if self.password is None:
            return True, "none"
        m = re.search(r"<Password[^>]*>(.*?)</Password>.*?<Nonce[^>]*>(.*?)</Nonce>.*?<Created[^>]*>(.*?)</Created>", body, re.S)
        if not m:
            return False, "none"
        dig, nonce, created = m.groups()
        exp = base64.b64encode(hashlib.sha1(base64.b64decode(nonce) + created.encode() + self.password.encode()).digest()).decode()
        try:
            t = datetime.strptime(created, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)   # exige milissegundos
        except ValueError:
            return False, "wsse"
        return (dig == exp and abs((self.now() - t).total_seconds()) < 300), "wsse"

    def handle(self, path, body, ctype):
        if "GetSystemDateAndTime" in body:
            n = self.now()
            return 200, ("<GetSystemDateAndTimeResponse><SystemDateAndTime><UTCDateTime><tt:Time><tt:Hour>%d</tt:Hour>"
                         "<tt:Minute>%d</tt:Minute><tt:Second>%d</tt:Second></tt:Time><tt:Date><tt:Year>%d</tt:Year>"
                         "<tt:Month>%d</tt:Month><tt:Day>%d</tt:Day></tt:Date></UTCDateTime></SystemDateAndTime>"
                         "</GetSystemDateAndTimeResponse>") % (n.hour, n.minute, n.second, n.year, n.month, n.day)
        is_ptz = any(k in body for k in ("ContinuousMove","AbsoluteMove","RelativeMove")) or re.search(r"<(?:ptz:)?Stop[ >]", body)
        if is_ptz and path not in self.ptz_paths:
            self.log.append(("NOPATH", None, None, None, path))
            return 404, ""
        ok, auth = self.auth_ok(body)
        if not ok:
            self.log.append(("DENIED", None, None, auth, path))
            return 400, FAULT % "Sender not Authorized"
        if "GetProfiles" in body:
            self.log.append(("GetProfiles", None, None, auth, path))
            return 200, '<trt:GetProfilesResponse xmlns:trt="x"><trt:Profiles token="%s" fixed="true"/></trt:GetProfilesResponse>' % self.profile
        if is_ptz and self.require_action and 'action="http://www.onvif.org/ver20/ptz/wsdl/' not in ctype:
            self.log.append(("NOACTION", None, None, auth, path))
            return 400, FAULT % "Missing action"
        if "ContinuousMove" in body:
            variant = "gist" if "<ContinuousMove xmlns=" in body else "doc"
            if self.accept_variant not in ("both", variant):
                self.log.append(("BADFORMAT", None, None, auth, path))
                return 400, FAULT % "Invalid args"
            tok = re.search(r"<(?:ptz:)?ProfileToken>(.*?)</", body).group(1)
            if tok != self.profile:
                self.log.append(("BADTOKEN", None, None, auth, path))
                return 400, FAULT % "No such profile"
            x, y = re.search(r'x="([-\d.]+)" y="([-\d.]+)"', body).groups()
            tm = re.search(r"<(?:ptz:)?Timeout>PT(\d+)S</", body)
            self.timeouts.append(int(tm.group(1)) if tm else None)
            if tm and self.reject_timeout:
                return 400, FAULT % "TimeoutNotSupported"
            self.log.append(("Move", float(x), float(y), auth, path))
            return (None, "") if self.silent_move else (200, "<ContinuousMoveResponse/>")
        for op in ("AbsoluteMove", "RelativeMove"):
            if op in body:
                x, y = re.search(r'x="([-\d.]+)" y="([-\d.]+)"', body).groups()
                self.log.append((op, float(x), float(y), auth, path))
                return 200, f"<{op}Response/>"
        if re.search(r"<(?:ptz:)?Stop[ >]", body):
            self.log.append(("Stop", None, None, auth, path))
            return (None, "") if self.silent_stop else (200, "<StopResponse/>")
        return 400, FAULT % "unknown"

    def ops(self):
        return [(o, x, y) for o, x, y, _, _ in self.log]
