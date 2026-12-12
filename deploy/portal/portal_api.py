#!/usr/bin/env python3
"""
Lightweight API for La Florida Community Security Cameras Portal.
- Public read-only endpoints: list cameras, dates, and MP4 recording segments.
- Admin-only endpoints: login/logout/session + secure deletion of clips/days.
- Zero external dependencies (Python 3 stdlib only), designed for low-RAM hardware.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

BIND_HOST = os.environ.get("PORTAL_BIND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("PORTAL_BIND_PORT", "8766"))
RECORDINGS_ROOT = Path(os.environ.get("RECORDINGS_ROOT", "/media/seguridad/videos/mediamtx")).resolve()
ADMIN_CONFIG_PATH = Path(os.environ.get("ADMIN_CONFIG_PATH", "/etc/camaras-portal/admin.json"))

ALLOWED_CAMERAS = {
    "cam1": {"id": "cam1", "label": "Cámara 1", "hls": "/hls/cam1/index.m3u8"},
    "cam2": {"id": "cam2", "label": "Cámara 2", "hls": "/hls/cam2/index.m3u8"},
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FILE_RE = re.compile(r"^[0-9A-Za-z._-]+\.mp4$")
SESSION_COOKIE = "camaras_admin_sid"
SESSION_TTL_SECONDS = 8 * 3600

# In-memory rate limiting for failed logins: ip -> list of timestamps
LOGIN_FAILURES: dict[str, list[float]] = {}
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300


def load_admin_config() -> dict[str, Any]:
    with ADMIN_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def verify_password(password: str, cfg: dict[str, Any]) -> bool:
    salt = bytes.fromhex(cfg["salt_hex"])
    expected = bytes.fromhex(cfg["hash_hex"])
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=int(cfg.get("scrypt_n", 16384)),
        r=int(cfg.get("scrypt_r", 8)),
        p=int(cfg.get("scrypt_p", 1)),
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def sign_session(secret_hex: str, issued_at: int) -> str:
    payload = f"admin:{issued_at}"
    sig = hmac.new(bytes.fromhex(secret_hex), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_session(token: str | None, secret_hex: str) -> bool:
    if not token:
        return False
    parts = token.split(":")
    if len(parts) != 3 or parts[0] != "admin":
        return False
    try:
        issued_at = int(parts[1])
    except ValueError:
        return False
    now = int(time.time())
    if issued_at > now + 60 or (now - issued_at) > SESSION_TTL_SECONDS:
        return False
    expected = sign_session(secret_hex, issued_at)
    return hmac.compare_digest(token, expected)


def safe_camera_dir(cam_id: str) -> Path | None:
    if cam_id not in ALLOWED_CAMERAS:
        return None
    target = (RECORDINGS_ROOT / cam_id).resolve()
    try:
        target.relative_to(RECORDINGS_ROOT)
    except ValueError:
        return None
    return target


def safe_date_dir(cam_id: str, date_str: str) -> Path | None:
    if not DATE_RE.match(date_str):
        return None
    cam_dir = safe_camera_dir(cam_id)
    if cam_dir is None:
        return None
    raw = cam_dir / date_str
    if raw.is_symlink():
        return None
    target = raw.resolve()
    try:
        target.relative_to(cam_dir)
    except ValueError:
        return None
    return target


def safe_clip_file(cam_id: str, date_str: str, filename: str) -> Path | None:
    if not FILE_RE.match(filename):
        return None
    day_dir = safe_date_dir(cam_id, date_str)
    if day_dir is None:
        return None
    raw = day_dir / filename
    if raw.is_symlink():
        return None
    target = raw.resolve()
    try:
        target.relative_to(day_dir)
    except ValueError:
        return None
    return target


def list_dates_for_camera(cam_id: str) -> list[dict[str, Any]]:
    cam_dir = safe_camera_dir(cam_id)
    if cam_dir is None or not cam_dir.is_dir():
        return []
    days: list[dict[str, Any]] = []
    for entry in sorted(cam_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if entry.is_dir() and DATE_RE.match(entry.name):
            clips = [f for f in entry.iterdir() if f.is_file() and f.suffix == ".mp4"]
            total_bytes = sum(f.stat().st_size for f in clips)
            days.append({"date": entry.name, "clips": len(clips), "size_bytes": total_bytes})
    return days


def list_clips_for_day(cam_id: str, date_str: str) -> list[dict[str, Any]]:
    day_dir = safe_date_dir(cam_id, date_str)
    if day_dir is None or not day_dir.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for entry in sorted(day_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if entry.is_file() and FILE_RE.match(entry.name):
            st = entry.stat()
            result.append(
                {
                    "name": entry.name,
                    "size_bytes": st.st_size,
                    "mtime": int(st.st_mtime),
                    "url": f"/recordings/{cam_id}/{date_str}/{entry.name}",
                }
            )
    return result


def get_disk_summary() -> dict[str, Any]:
    target = RECORDINGS_ROOT if RECORDINGS_ROOT.exists() else Path("/")
    usage = shutil.disk_usage(target)
    used_pct = round((usage.used / usage.total) * 100, 1) if usage.total else 0.0
    return {
        "total_gb": round(usage.total / (1024**3), 1),
        "used_gb": round(usage.used / (1024**3), 1),
        "free_gb": round(usage.free / (1024**3), 1),
        "used_percent": used_pct,
    }


def is_rate_limited(client_ip: str) -> bool:
    now = time.time()
    recent = [t for t in LOGIN_FAILURES.get(client_ip, []) if (now - t) < LOGIN_WINDOW_SECONDS]
    LOGIN_FAILURES[client_ip] = recent
    return len(recent) >= MAX_LOGIN_ATTEMPTS


def record_login_failure(client_ip: str) -> None:
    now = time.time()
    recent = [t for t in LOGIN_FAILURES.get(client_ip, []) if (now - t) < LOGIN_WINDOW_SECONDS]
    recent.append(now)
    LOGIN_FAILURES[client_ip] = recent


class PortalHandler(BaseHTTPRequestHandler):
    server_version = "CamarasPortal/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Compact stdout logging captured by journald
        print(f"[portal-api] {self.client_ip()} - {fmt % args}", flush=True)

    def client_ip(self) -> str:
        for hdr in ("CF-Connecting-IP", "X-Real-IP"):
            val = self.headers.get(hdr)
            if val:
                return val.strip()
        return self.client_address[0]

    def send_json(self, status: int, data: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > 16384:
            return None
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return parsed if isinstance(parsed, dict) else None

    def get_session_token(self) -> str | None:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except cookies.CookieError:
            return None
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def is_admin(self) -> bool:
        try:
            cfg = load_admin_config()
        except OSError:
            return False
        return verify_session(self.get_session_token(), cfg["session_secret_hex"])

    def require_csrf_header(self) -> bool:
        return self.headers.get("X-Requested-With") == "camaras-portal"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            self.send_json(200, {"ok": True})
            return

        if path == "/api/cameras":
            cams = list(ALLOWED_CAMERAS.values())
            self.send_json(200, {"cameras": cams, "disk": get_disk_summary()})
            return

        if path == "/api/recordings/dates":
            cam = (qs.get("cam") or [""])[0]
            if cam not in ALLOWED_CAMERAS:
                self.send_json(400, {"error": "Cámara inválida"})
                return
            self.send_json(200, {"cam": cam, "dates": list_dates_for_camera(cam)})
            return

        if path == "/api/recordings":
            cam = (qs.get("cam") or [""])[0]
            date_str = (qs.get("date") or [""])[0]
            if cam not in ALLOWED_CAMERAS:
                self.send_json(400, {"error": "Cámara inválida"})
                return
            if not DATE_RE.match(date_str):
                self.send_json(400, {"error": "Fecha inválida (YYYY-MM-DD)"})
                return
            self.send_json(200, {"cam": cam, "date": date_str, "clips": list_clips_for_day(cam, date_str)})
            return

        if path == "/api/admin/me":
            self.send_json(200, {"authenticated": self.is_admin()})
            return

        self.send_json(404, {"error": "Ruta no encontrada"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if not self.require_csrf_header():
            self.send_json(403, {"error": "Solicitud inválida"})
            return

        if path == "/api/admin/login":
            ip = self.client_ip()
            if is_rate_limited(ip):
                self.send_json(429, {"error": "Demasiados intentos fallidos. Espera 5 minutos."})
                return
            body = self.read_json_body()
            if not body or not isinstance(body.get("password"), str):
                self.send_json(400, {"error": "Contraseña requerida"})
                return
            try:
                cfg = load_admin_config()
            except OSError:
                self.send_json(500, {"error": "Configuración de administrador no disponible"})
                return
            if not verify_password(body["password"], cfg):
                record_login_failure(ip)
                self.send_json(401, {"error": "Contraseña incorrecta"})
                return
            LOGIN_FAILURES.pop(ip, None)
            token = sign_session(cfg["session_secret_hex"], int(time.time()))
            is_https = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
            secure_attr = "; Secure" if is_https else ""
            cookie_val = (
                f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
                f"Max-Age={SESSION_TTL_SECONDS}{secure_attr}"
            )
            self.send_json(200, {"authenticated": True}, {"Set-Cookie": cookie_val})
            return

        if path == "/api/admin/logout":
            cookie_val = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
            self.send_json(200, {"authenticated": False}, {"Set-Cookie": cookie_val})
            return

        self.send_json(404, {"error": "Ruta no encontrada"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if not self.require_csrf_header():
            self.send_json(403, {"error": "Solicitud inválida"})
            return

        if not self.is_admin():
            self.send_json(401, {"error": "Solo el administrador puede borrar videos"})
            return

        if path == "/api/admin/recording":
            body = self.read_json_body()
            if not body:
                self.send_json(400, {"error": "Cuerpo JSON requerido"})
                return
            cam = str(body.get("cam", ""))
            date_str = str(body.get("date", ""))
            filename = body.get("file")

            if filename is None:
                day_dir = safe_date_dir(cam, date_str)
                if day_dir is None or not day_dir.is_dir():
                    self.send_json(404, {"error": "Carpeta no encontrada"})
                    return
                shutil.rmtree(day_dir)
                self.send_json(200, {"deleted": True, "scope": "day", "cam": cam, "date": date_str})
                return

            clip = safe_clip_file(cam, date_str, str(filename))
            if clip is None or not clip.is_file():
                self.send_json(404, {"error": "Video no encontrado"})
                return
            clip.unlink()
            # Clean up parent day folder if now empty
            parent = clip.parent
            try:
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass
            self.send_json(200, {"deleted": True, "scope": "file", "cam": cam, "date": date_str, "file": filename})
            return

        self.send_json(404, {"error": "Ruta no encontrada"})


def main() -> None:
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), PortalHandler)
    print(f"[portal-api] Listening on http://{BIND_HOST}:{BIND_PORT} (root={RECORDINGS_ROOT})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
