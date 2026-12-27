"""Gestionnaire de tunnel HTTPS public (Cloudflare Quick Tunnel) pour accéder à Nexus partout.

Permet d'exposer Nexus (interface web + API OpenAI `/v1`) depuis Google Colab,
un serveur distant ou un réseau local derrière NAT/pare-feu sans ouvrir de port.
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import Any, Dict, Optional

_TUNNEL_LOCK = threading.Lock()
_TUNNEL_PROC: Optional[subprocess.Popen] = None
_TUNNEL_URL: Optional[str] = None
_TUNNEL_ERROR: Optional[str] = None
_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_URL_STATE_FILE = Path(os.environ.get("TEMP", "/tmp")) / "nexus-public-url.txt"


def _read_external_public_url() -> Optional[str]:
    env_url = (os.environ.get("NEXUS_PUBLIC_URL") or "").strip().rstrip("/")
    if env_url.startswith("https://") or env_url.startswith("http://"):
        return env_url
    try:
        if _URL_STATE_FILE.is_file():
            raw = _URL_STATE_FILE.read_text(encoding="utf-8").strip().rstrip("/")
            if raw.startswith("https://") or raw.startswith("http://"):
                return raw
    except Exception:
        pass
    return None


def _ensure_cloudflared_bin() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for cand in (
        Path("/usr/local/bin/cloudflared"),
        Path("/usr/bin/cloudflared"),
        Path("/opt/homebrew/bin/cloudflared"),
        Path.home() / ".local" / "bin" / "cloudflared",
    ):
        if cand.is_file():
            return str(cand)

    # Auto-installation légère sur Linux x86_64 / arm64
    if platform.system() == "Linux":
        machine = platform.machine().lower()
        arch = "arm64" if ("aarch64" in machine or "arm64" in machine) else "amd64"
        url = f"https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch}"
        target = Path("/usr/local/bin/cloudflared")
        if not os.access(target.parent, os.W_OK):
            target = Path.home() / ".local" / "bin" / "cloudflared"
            target.parent.mkdir(parents=True, exist_ok=True)
        try:
            urllib.request.urlretrieve(url, str(target))
            target.chmod(0o755)
            return str(target)
        except Exception:
            return None
    return None


def get_public_tunnel_status() -> Dict[str, Any]:
    """Retourne l'état courant du tunnel HTTPS public (géré ou externe)."""
    global _TUNNEL_PROC, _TUNNEL_URL, _TUNNEL_ERROR
    with _TUNNEL_LOCK:
        if _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is not None:
            _TUNNEL_PROC = None
            _TUNNEL_URL = None

        managed = _TUNNEL_PROC is not None and bool(_TUNNEL_URL)
        url = _TUNNEL_URL if managed else _read_external_public_url()
        return {
            "active": bool(url),
            "managed": managed,
            "public_url": url,
            "api_base_url": f"{url}/v1" if url else None,
            "error": _TUNNEL_ERROR if not url else None,
        }


def start_public_tunnel(port: int = 8000, timeout_sec: float = 15.0) -> Dict[str, Any]:
    """Démarre un tunnel HTTPS Cloudflare vers `http://127.0.0.1:<port>` et retourne l'URL publique."""
    global _TUNNEL_PROC, _TUNNEL_URL, _TUNNEL_ERROR
    with _TUNNEL_LOCK:
        # Si déjà actif (géré ou externe), retourne directement l'URL
        if _TUNNEL_PROC is not None and _TUNNEL_PROC.poll() is None and _TUNNEL_URL:
            return {
                "active": True,
                "managed": True,
                "public_url": _TUNNEL_URL,
                "api_base_url": f"{_TUNNEL_URL}/v1",
                "error": None,
            }
        ext_url = _read_external_public_url()
        if ext_url:
            return {
                "active": True,
                "managed": False,
                "public_url": ext_url,
                "api_base_url": f"{ext_url}/v1",
                "error": None,
            }

        cf_bin = _ensure_cloudflared_bin()
        if not cf_bin:
            _TUNNEL_ERROR = "cloudflared introuvable (installez cloudflared : https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)"
            return {
                "active": False,
                "managed": False,
                "public_url": None,
                "api_base_url": None,
                "error": _TUNNEL_ERROR,
            }

        _TUNNEL_ERROR = None
        _TUNNEL_URL = None
        log_path = Path(os.environ.get("TEMP", "/tmp")) / "nexus-cloudflared.log"
        log_f = open(log_path, "wb")
        try:
            proc = subprocess.Popen(
                [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{int(port)}"],
                stdout=log_f,
                stderr=subprocess.STDOUT,
                start_new_session=(os.name != "nt"),
            )
            _TUNNEL_PROC = proc
        except Exception as exc:
            log_f.close()
            _TUNNEL_ERROR = f"Impossible de démarrer cloudflared : {exc}"
            return {
                "active": False,
                "managed": False,
                "public_url": None,
                "api_base_url": None,
                "error": _TUNNEL_ERROR,
            }

    # Attend l'apparition de l'URL https://*.trycloudflare.com dans le log
    deadline = time.time() + timeout_sec
    found_url: Optional[str] = None
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            txt = log_path.read_text(encoding="utf-8", errors="ignore")
            m = _URL_RE.search(txt)
            if m:
                found_url = m.group(0).rstrip("/")
                break
        except Exception:
            pass
        if proc.poll() is not None:
            break

    with _TUNNEL_LOCK:
        if found_url:
            _TUNNEL_URL = found_url
            try:
                _URL_STATE_FILE.write_text(found_url, encoding="utf-8")
            except Exception:
                pass
            return {
                "active": True,
                "managed": True,
                "public_url": found_url,
                "api_base_url": f"{found_url}/v1",
                "error": None,
            }
        _TUNNEL_ERROR = "Délai dépassé en attendant l'URL du tunnel Cloudflare."
        return {
            "active": False,
            "managed": False,
            "public_url": None,
            "api_base_url": None,
            "error": _TUNNEL_ERROR,
        }


def stop_public_tunnel() -> Dict[str, Any]:
    """Arrête le tunnel HTTPS géré par Nexus."""
    global _TUNNEL_PROC, _TUNNEL_URL, _TUNNEL_ERROR
    with _TUNNEL_LOCK:
        if _TUNNEL_PROC is not None:
            try:
                _TUNNEL_PROC.terminate()
                _TUNNEL_PROC.wait(timeout=4)
            except Exception:
                try:
                    _TUNNEL_PROC.kill()
                except Exception:
                    pass
            _TUNNEL_PROC = None
        _TUNNEL_URL = None
        _TUNNEL_ERROR = None
        try:
            if _URL_STATE_FILE.is_file():
                _URL_STATE_FILE.unlink()
        except Exception:
            pass
    return get_public_tunnel_status()
