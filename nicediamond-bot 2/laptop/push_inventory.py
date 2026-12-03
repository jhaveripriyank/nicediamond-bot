#!/usr/bin/env python3
"""Keep the chatbot's inventory identical to the CSV on your FTP server.

Run this on your laptop, once an hour. It needs only Python 3 (no installs).

Each run:
  1. Asks the chatbot which file it currently holds (its fingerprint).
  2. Looks at the FTP file. If it and the chatbot's copy are both unchanged, it stops there.
  3. Otherwise it downloads the FTP file and, if the chatbot doesn't hold those exact bytes, sends it.
  4. The chatbot validates the file and keeps its old data if the new file looks wrong.
  5. Reports the run to the chatbot, so the status page shows whether this laptop is still checking.

Because step 1 compares with the chatbot itself, a chatbot restart (which can fall back to an old copy)
is repaired automatically on the next run.

Options:  --force   send the FTP file now, even if nothing looks changed
Settings come from environment variables; see laptop/config.example.env.
"""
from __future__ import annotations

import ftplib
import hashlib
import io
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()


def env(name: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.environ.get(name, default)
    if required and not value:
        sys.exit(f"Missing setting {name}. See laptop/config.example.env.")
    return value


def truthy(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off", "")


CONFIG = {
    "ftp_host": env("FTP_HOST", required=True),
    "ftp_port": int(env("FTP_PORT", "21")),
    "ftp_user": env("FTP_USER", required=True),
    "ftp_password": env("FTP_PASSWORD", required=True),
    "ftp_file": env("FTP_FILE", required=True),
    "ftp_encryption": env("FTP_ENCRYPTION", "explicit").lower(),  # explicit (FTPS) or none
    "ftp_tls_verify": truthy(env("FTP_TLS_VERIFY"), True),
    "chatbot_url": env("CHATBOT_URL", required=True).rstrip("/"),
    "chatbot_token": env("CHATBOT_UPLOAD_TOKEN", required=True),
    "min_file_age": int(env("MIN_FILE_AGE_SECONDS", "60")),
    "timeout": int(env("TIMEOUT_SECONDS", "60")),
    "retries": int(env("UPLOAD_RETRIES", "3")),
    "state_file": Path(env("STATE_FILE", str(HOME / ".nicediamond_inventory_push.json"))),
    "log_file": Path(env("LOG_FILE", str(HOME / "nicediamond_inventory_push.log"))),
}


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    print(line, flush=True)
    try:
        with CONFIG["log_file"].open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def redact(text: str) -> str:
    """Never let the FTP password reach the log or the screen."""
    secret = CONFIG["ftp_password"]
    return text.replace(secret, "***") if secret else text


def load_state() -> dict:
    try:
        return json.loads(CONFIG["state_file"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    CONFIG["state_file"].write_text(json.dumps(state, indent=2), encoding="utf-8")


def _auth_header() -> dict:
    return {"Authorization": "Bearer " + CONFIG["chatbot_token"]}


def _http_json(method: str, path: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(CONFIG["chatbot_url"] + path, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=CONFIG["timeout"]) as resp:
        return json.loads(resp.read().decode("utf-8"))


def server_status() -> dict | None:
    """What the chatbot holds right now, or None if it can't be reached."""
    for attempt in range(1, CONFIG["retries"] + 1):
        try:
            return _http_json("GET", "/api/inventory/status")
        except (urllib.error.URLError, OSError, ValueError) as e:
            if attempt < CONFIG["retries"]:
                time.sleep(5 * attempt)
            last = e
    log(f"cannot reach the chatbot at {CONFIG['chatbot_url']}: {type(last).__name__}: {last}")
    return None


def checkin(note: str) -> None:
    """Tell the chatbot this laptop ran. Failure here is not fatal; the chatbot shows it as stale."""
    try:
        body = json.dumps({"note": note}).encode("utf-8")
        _http_json("POST", "/api/inventory/checkin", data=body,
                   headers={**_auth_header(), "Content-Type": "application/json"})
    except (urllib.error.URLError, OSError, ValueError) as e:
        log(f"check-in not recorded ({type(e).__name__}); the chatbot will show this laptop as stale if it keeps failing")


# ----------------------------------------------------------------------- FTP

class _SessionReuseFTP_TLS(ftplib.FTP_TLS):
    """Reuse the control connection's TLS session for file transfers.
    Many FTPS servers (FileZilla Server, vsftpd, ProFTPD) require this. Without it,
    the download stops partway with SSLEOFError even though login works."""

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


def connect() -> ftplib.FTP:
    if CONFIG["ftp_encryption"] == "explicit":
        ctx = ssl.create_default_context()
        if not CONFIG["ftp_tls_verify"]:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        ftp: ftplib.FTP = _SessionReuseFTP_TLS(context=ctx, timeout=CONFIG["timeout"])
    else:
        ftp = ftplib.FTP(timeout=CONFIG["timeout"])
    ftp.connect(CONFIG["ftp_host"], CONFIG["ftp_port"])
    if isinstance(ftp, ftplib.FTP_TLS):
        ftp.auth()
    ftp.login(CONFIG["ftp_user"], CONFIG["ftp_password"])
    if isinstance(ftp, ftplib.FTP_TLS):
        ftp.prot_p()
    ftp.voidcmd("TYPE I")  # binary mode: many servers only report file size in binary mode
    ftp.set_pasv(True)
    return ftp


def remote_info(ftp: ftplib.FTP, path: str) -> tuple[int | None, float | None]:
    """Size and last-modified time (UTC epoch) of the remote file, when the server reports them."""
    size = modified = None
    try:
        size = ftp.size(path)
    except ftplib.all_errors:
        pass
    try:
        stamp = ftp.voidcmd("MDTM " + path).split()[1][:14]
        modified = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except (ftplib.all_errors, ValueError, IndexError):
        pass
    return size, modified


def download(ftp: ftplib.FTP, path: str, expected_size: int | None) -> bytes:
    buf = io.BytesIO()
    ftp.retrbinary("RETR " + path, buf.write)
    data = buf.getvalue()
    if not data:
        raise IOError("the downloaded file is empty")
    if expected_size is not None and len(data) != expected_size:
        raise IOError(f"incomplete download: got {len(data)} of {expected_size} bytes")
    return data


# ----------------------------------------------------------------------- upload

class UploadRefused(Exception):
    """The chatbot rejected the file. Its previous data stays live."""


def upload(data: bytes) -> dict:
    headers = {**_auth_header(), "Content-Type": "text/csv"}
    last_error = None
    for attempt in range(1, CONFIG["retries"] + 1):
        try:
            return _http_json("POST", "/api/inventory/upload", data=data, headers=headers)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except ValueError:
                pass
            if e.code < 500:  # refused (bad token, truncated file, too large): retrying will not help
                raise UploadRefused(f"HTTP {e.code}: {detail}") from e
            last_error = f"HTTP {e.code}: {detail}"
        except (urllib.error.URLError, OSError, ValueError) as e:
            last_error = f"{type(e).__name__}: {e}"
        if attempt < CONFIG["retries"]:
            wait = 5 * attempt
            log(f"upload attempt {attempt} failed ({last_error}); retrying in {wait}s")
            time.sleep(wait)
    raise IOError(last_error or "upload failed")


# ----------------------------------------------------------------------- main

def run(force: bool = False) -> int:
    state = load_state()
    status = server_status()
    if status is None:
        return 1
    server_sha = status.get("sha256")
    path = CONFIG["ftp_file"]

    ftp = None
    try:
        ftp = connect()
        size, modified = remote_info(ftp, path)
        ftp_changed = not (size is not None and modified is not None
                           and state.get("size") == size and state.get("modified") == modified)
        if not ftp_changed and server_sha and server_sha == state.get("sha256") and not force:
            log("unchanged: the chatbot already has the current file")
            return 0
        if modified is not None and time.time() - modified < CONFIG["min_file_age"] and not force:
            log(f"file was modified {int(time.time() - modified)}s ago, probably still uploading; will try next run")
            return 0
        data = download(ftp, path, size)
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except ftplib.all_errors:
                ftp.close()

    digest = hashlib.sha256(data).hexdigest()
    if digest == server_sha and not force:
        state.update(sha256=digest, size=len(data), modified=modified)
        save_state(state)
        log("the chatbot already holds this exact file; nothing to send")
        return 0

    if force:
        reason = "forced resend"
    elif ftp_changed:
        reason = "new inventory file"
    else:
        reason = "the chatbot holds a different file than the FTP server (for example after a restart)"
    log(f"{reason}: sending {len(data):,} bytes to the chatbot")
    try:
        result = upload(data)
    except UploadRefused as e:
        log(f"chatbot refused the file, it keeps the previous data. {e}")
        return 1
    except IOError as e:
        log(f"could not send the file after {CONFIG['retries']} tries: {e}")
        return 1

    state.update(sha256=digest, size=size if size is not None else len(data), modified=modified,
                 pushed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    save_state(state)
    log(f"chatbot updated: {result.get('rows', '?')} stones ({result.get('result')})")
    return 0


if __name__ == "__main__":
    force = "--force" in sys.argv[1:]
    try:
        code = run(force=force)
        if code == 0:
            checkin("ok")
        sys.exit(code)
    except ftplib.all_errors as e:
        log(redact(f"FTP error: {type(e).__name__}: {e}. Check the host, port, login and file path."))
        sys.exit(1)
    except Exception as e:  # keep the log readable instead of a traceback
        log(redact(f"unexpected error: {type(e).__name__}: {e}"))
        sys.exit(1)
