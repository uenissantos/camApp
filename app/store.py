"""Cameras salvas (cameras.json) + senhas no cofre do sistema.

O arquivo NUNCA tem senha: ela vai para o cofre (Credential Manager no Windows,
Keychain no macOS, Secret Service no Linux) via yoofree.vault/keyring. Sem
cofre seguro disponivel, a senha vale so ate fechar o app.
"""

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from yoofree import vault

from .paths import config_dir

vault.SERVICE = "Cameras"
MAX_CAMERAS = 10
FILE_NAME = "cameras.json"
VERSION = 1


@dataclass
class Camera:
    name: str = ""
    host: str = ""
    port: int = 554
    profile: str = "yoosee"
    user: str = "admin"
    path: str = ""                  # so no tipo "url"
    no_password: bool = False       # dvrip: usuario confirmou "sem senha"
    mac: str = ""                   # para reencontrar se o IP mudar
    serial: str = ""
    auto_rec_motion: bool = False
    motion_sens: str = "medium"     # low | medium | high
    auth_failed: bool = False       # senha recusada: nao reconecta sozinho
    ptz_step_ms: int = 1200          # duracao minima de um toque nas setas
    ptz_invert: bool = False        # camera de cabeca para baixo: inverte as setas
    onvif_port: int = 5000          # porta ONVIF (PTZ) das Yoosee
    onvif_ptz_path: str = "auto"    # auto | deviceio | ptz
    ptz_speed: float = 1.0          # velocidade do PTZ (0,5 normal .. 1,0 maxima)
    ptz_route: str = "onvif"        # onvif (padrao, v3) | absoluto | relativo | rtsp_exp (experimental)
    audio_on: bool = False          # ouvir o audio desta camera
    track_person: bool = False      # rastrear pessoa com o PTZ
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


class CameraStore:
    def __init__(self, directory=None):
        self.dir = Path(directory) if directory else config_dir()
        self.path = self.dir / FILE_NAME
        self.cameras = []
        self._pw = {}  # senhas da sessao (quando nao ha cofre)
        self.load()

    # --- arquivo ---
    def load(self):
        self.cameras = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            try:  # arquivo corrompido: guarda uma copia e comeca vazio
                os.replace(self.path, self.path.with_suffix(".bad"))
            except OSError:
                pass
            return
        names = {f.name for f in fields(Camera)}
        for item in data.get("cameras", [])[:MAX_CAMERAS]:
            if isinstance(item, dict):
                self.cameras.append(Camera(**{k: v for k, v in item.items() if k in names}))

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": VERSION, "cameras": [asdict(c) for c in self.cameras]},
            ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".cameras-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)  # escrita atomica
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # --- senhas ---
    @property
    def vault_available(self):
        return vault.available()

    def password(self, cam):
        return self._pw.get(cam.id) or vault.get(cam.id) or ""

    def set_password(self, cam, password):
        """Devolve True se ficou guardada no cofre (persiste entre sessoes)."""
        if password:
            self._pw[cam.id] = password
            return vault.set(cam.id, password)
        self._pw.pop(cam.id, None)
        vault.delete(cam.id)
        return False

    # --- lista ---
    def host_in_use(self, host):
        return any(c.host == host for c in self.cameras)

    def add(self, cam, password=""):
        if len(self.cameras) >= MAX_CAMERAS:
            raise ValueError(f"Limite de {MAX_CAMERAS} câmeras na grade")
        self.cameras.append(cam)
        self.save()
        return self.set_password(cam, password)

    def remove(self, cam):
        self.cameras = [c for c in self.cameras if c.id != cam.id]
        self._pw.pop(cam.id, None)
        vault.delete(cam.id)
        self.save()
