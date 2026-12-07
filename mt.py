#!/usr/bin/env python3
"""
MikroTik CLI Bridge for OpenCode (Zero external dependencies).
Mendukung 3 mode koneksi:
  - api  : RouterOS Native API port 8728/8729 (v6 & v7, pakai user/password)
  - rest : RouterOS REST API port 80/443 (khusus v7.1+, pakai user/password)
  - ssh  : OpenSSH CLI port 22 (v6 & v7, pakai SSH key)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
BACKUP_DIR = BASE_DIR / "backups"


def load_env() -> dict[str, str]:
    """Muat konfigurasi dari .env lokal dan environment variables."""
    cfg: dict[str, str] = {}
    if ENV_FILE.exists():
        for raw_line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            cfg[key.strip()] = val.strip().strip('"').strip("'")
    for key in (
        "MIKROTIK_HOST",
        "MIKROTIK_MODE",
        "MIKROTIK_PORT",
        "MIKROTIK_USER",
        "MIKROTIK_PASS",
        "MIKROTIK_SSH_KEY",
        "MIKROTIK_TLS",
    ):
        if key in os.environ and os.environ[key] != "":
            cfg[key] = os.environ[key]
    return cfg


def require_config(cfg: dict[str, str]) -> tuple[str, str, int, str, str, str, bool]:
    """Validasi field wajib dari konfigurasi."""
    host = cfg.get("MIKROTIK_HOST", "").strip()
    if not host:
        raise SystemExit(
            "ERROR: MIKROTIK_HOST belum diisi. Copy .env.example menjadi .env lalu isi IP MikroTik."
        )
    mode = cfg.get("MIKROTIK_MODE", "api").strip().lower()
    user = cfg.get("MIKROTIK_USER", "admin").strip()
    password = cfg.get("MIKROTIK_PASS", "")
    ssh_key = cfg.get("MIKROTIK_SSH_KEY", "").strip()
    use_tls = cfg.get("MIKROTIK_TLS", "false").strip().lower() in ("1", "true", "yes")

    default_ports = {
        "api": 8729 if use_tls else 8728,
        "rest": 443 if use_tls else 80,
        "ssh": 22,
    }
    if mode not in default_ports:
        raise SystemExit(f"ERROR: MIKROTIK_MODE '{mode}' tidak dikenal (pilih: api, rest, ssh).")

    port_str = cfg.get("MIKROTIK_PORT", "").strip()
    port = int(port_str) if port_str else default_ports[mode]
    return host, mode, port, user, password, ssh_key, use_tls


# ==============================================================================
# MODE 1: ROUTEROS NATIVE API (PORT 8728 / 8729)
# ==============================================================================


class RouterOSApi:
    """Client minimal untuk RouterOS Binary API (v6 & v7)."""

    def __init__(self, host: str, port: int, use_tls: bool = False, timeout: int = 10) -> None:
        raw_sock = socket.create_connection((host, port), timeout=timeout)
        if use_tls:
            ctx = ssl._create_unverified_context()
            self.sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            self.sock = raw_sock

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    @staticmethod
    def _encode_len(length: int) -> bytes:
        if length < 0x80:
            return bytes([length])
        if length < 0x4000:
            val = length | 0x8000
            return val.to_bytes(2, "big")
        if length < 0x200000:
            val = length | 0xC00000
            return val.to_bytes(3, "big")
        if length < 0x10000000:
            val = length | 0xE0000000
            return val.to_bytes(4, "big")
        return b"\xF0" + length.to_bytes(4, "big")

    def _read_exact(self, size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            chunk = self.sock.recv(size - len(buf))
            if not chunk:
                raise ConnectionError("Koneksi ke MikroTik terputus saat membaca respons.")
            buf.extend(chunk)
        return bytes(buf)

    def _read_len(self) -> int:
        first = self._read_exact(1)[0]
        if (first & 0x80) == 0x00:
            return first
        if (first & 0xC0) == 0x80:
            return ((first & ~0xC0) << 8) + self._read_exact(1)[0]
        if (first & 0xE0) == 0xC0:
            b = self._read_exact(2)
            return ((first & ~0xE0) << 16) + (b[0] << 8) + b[1]
        if (first & 0xF0) == 0xE0:
            b = self._read_exact(3)
            return ((first & ~0xF0) << 24) + (b[0] << 16) + (b[1] << 8) + b[2]
        return int.from_bytes(self._read_exact(4), "big")

    def _read_word(self) -> str:
        length = self._read_len()
        if length == 0:
            return ""
        return self._read_exact(length).decode("utf-8", errors="replace")

    def _write_sentence(self, words: list[str]) -> None:
        payload = bytearray()
        for w in words:
            encoded = w.encode("utf-8")
            payload.extend(self._encode_len(len(encoded)))
            payload.extend(encoded)
        payload.append(0)
        self.sock.sendall(bytes(payload))

    def _read_sentence(self) -> list[str]:
        words: list[str] = []
        while True:
            w = self._read_word()
            if w == "":
                return words
            words.append(w)

    def talk(self, words: list[str]) -> tuple[list[dict[str, str]], str]:
        self._write_sentence(words)
        rows: list[dict[str, str]] = []
        while True:
            sentence = self._read_sentence()
            if not sentence:
                continue
            tag = sentence[0]
            attrs: dict[str, str] = {}
            for item in sentence[1:]:
                if item.startswith("="):
                    body = item[1:]
                    if "=" in body:
                        k, v = body.split("=", 1)
                        attrs[k] = v
                    else:
                        attrs[body] = ""
            if tag == "!re":
                rows.append(attrs)
            elif tag == "!done":
                if attrs and not rows:
                    rows.append(attrs)
                return rows, "done"
            elif tag == "!trap":
                msg = attrs.get("message", "Unknown RouterOS trap error")
                raise RuntimeError(f"RouterOS API error: {msg}")
            elif tag == "!fatal":
                raise RuntimeError(f"RouterOS fatal error: {' '.join(sentence[1:])}")

    def login(self, user: str, password: str) -> None:
        rows, _ = self.talk(["/login", f"=name={user}", f"=password={password}"])
        if rows and "ret" in rows[0]:
            # Fallback login challenge MD5 untuk RouterOS < 6.43
            challenge = bytes.fromhex(rows[0]["ret"])
            digest = hashlib.md5(b"\x00" + password.encode("utf-8") + challenge).hexdigest()
            self.talk(["/login", f"=name={user}", f"=response=00{digest}"])


def normalize_api_cmd(cmd_str: str) -> list[str]:
    """
    Ubah command string menjadi list kata RouterOS API.
    Contoh: "/ip/address/print" atau "/ip address add address=192.168.1.1/24 interface=ether2"
    """
    tokens = shlex.split(cmd_str.strip())
    if not tokens:
        raise SystemExit("ERROR: Perintah kosong.")

    if tokens[0].startswith("/") and tokens[0].count("/") >= 2 and "=" not in tokens[0]:
        path = tokens[0]
        rest = tokens[1:]
    else:
        path_parts: list[str] = []
        idx = 0
        while idx < len(tokens) and "=" not in tokens[idx] and not tokens[idx].startswith("?"):
            part = tokens[idx].lstrip("/")
            path_parts.append(part)
            idx += 1
        path = "/" + "/".join(path_parts)
        rest = tokens[idx:]

    words = [path]
    for tok in rest:
        if tok.startswith("?") or tok.startswith("="):
            words.append(tok)
        elif "=" in tok:
            words.append(f"={tok}")
        else:
            words.append(f"={tok}=")
    return words


# ==============================================================================
# MODE 2: ROUTEROS REST API (V7.1+)
# ==============================================================================


def call_rest(
    host: str,
    port: int,
    user: str,
    password: str,
    use_tls: bool,
    method: str,
    endpoint: str,
    body_json: str | None = None,
) -> object:
    scheme = "https" if use_tls else "http"
    clean_ep = endpoint if endpoint.startswith("/") else f"/{endpoint}"
    if not clean_ep.startswith("/rest"):
        clean_ep = f"/rest{clean_ep}"
    url = f"{scheme}://{host}:{port}{clean_ep}"

    auth = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type": "application/json",
    }
    data = body_json.encode("utf-8") if body_json else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    ctx = ssl._create_unverified_context() if use_tls else None

    try:
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"status": resp.status}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"REST HTTP {exc.code}: {err_body}") from exc


# ==============================================================================
# MODE 3: OPENSSH CLI
# ==============================================================================


def call_ssh(host: str, port: int, user: str, ssh_key: str, command: str) -> str:
    args = [
        "ssh",
        "-p",
        str(port),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=10",
    ]
    if ssh_key:
        args.extend(["-i", ssh_key])
    args.append(f"{user}@{host}")
    args.append(command)

    proc = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"Exit code {proc.returncode}"
        raise RuntimeError(f"SSH error: {err}")
    return proc.stdout.strip()


# ==============================================================================
# COMMAND DISPATCHER
# ==============================================================================


def run_cmd(cfg: dict[str, str], cmd_str: str) -> object:
    host, mode, port, user, password, ssh_key, use_tls = require_config(cfg)

    if mode == "ssh":
        return call_ssh(host, port, user, ssh_key, cmd_str)

    if mode == "rest":
        words = normalize_api_cmd(cmd_str)
        path = words[0]
        # Mapping action RouterOS CLI ke REST method
        if path.endswith("/print"):
            return call_rest(host, port, user, password, use_tls, "GET", path[:-6])
        if path.endswith("/add"):
            payload = {w[1:].split("=", 1)[0]: w[1:].split("=", 1)[1] for w in words[1:] if "=" in w[1:]}
            return call_rest(host, port, user, password, use_tls, "PUT", path[:-4], json.dumps(payload))
        if path.endswith("/set"):
            payload = {w[1:].split("=", 1)[0]: w[1:].split("=", 1)[1] for w in words[1:] if "=" in w[1:]}
            item_id = payload.pop(".id", payload.pop("numbers", ""))
            ep = f"{path[:-4]}/{item_id}" if item_id else path[:-4]
            return call_rest(host, port, user, password, use_tls, "PATCH", ep, json.dumps(payload))
        if path.endswith("/remove"):
            payload = {w[1:].split("=", 1)[0]: w[1:].split("=", 1)[1] for w in words[1:] if "=" in w[1:]}
            item_id = payload.get(".id") or payload.get("numbers", "")
            return call_rest(host, port, user, password, use_tls, "DELETE", f"{path[:-7]}/{item_id}")
        # Fallback POST command via REST
        payload = {w[1:].split("=", 1)[0]: w[1:].split("=", 1)[1] for w in words[1:] if "=" in w[1:]}
        return call_rest(host, port, user, password, use_tls, "POST", path, json.dumps(payload))

    # Default: RouterOS Native Binary API
    api = RouterOSApi(host, port, use_tls=use_tls)
    try:
        api.login(user, password)
        rows, _ = api.talk(normalize_api_cmd(cmd_str))
        return rows
    finally:
        api.close()


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(
            "Pemakaian:\n"
            "  python mt.py test                  Cek koneksi & versi RouterOS\n"
            "  python mt.py backup                Simpan snapshot konfigurasi ke backups/\n"
            "  python mt.py cmd \"<command>\"       Jalankan perintah RouterOS\n"
            "  python mt.py rest <METHOD> <PATH> [JSON]  Hit REST API v7 secara langsung\n"
        )
        return

    cfg = load_env()
    action = sys.argv[1].lower()

    if action == "test":
        identity = run_cmd(cfg, "/system/identity/print")
        resource = run_cmd(cfg, "/system/resource/print")
        print(json.dumps({"identity": identity, "resource": resource}, indent=2, ensure_ascii=False))
        return

    if action == "cmd":
        if len(sys.argv) < 3:
            raise SystemExit('ERROR: Berikan perintah, contoh: python mt.py cmd "/ip/address/print"')
        result = run_cmd(cfg, " ".join(sys.argv[2:]))
        if isinstance(result, str):
            print(result)
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if action == "rest":
        host, _, port, user, password, _, use_tls = require_config(cfg)
        if len(sys.argv) < 4:
            raise SystemExit("ERROR: Format: python mt.py rest GET /ip/address [JSON]")
        method = sys.argv[2]
        endpoint = sys.argv[3]
        body = sys.argv[4] if len(sys.argv) > 4 else None
        result = call_rest(host, port, user, password, use_tls, method, endpoint, body)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if action == "backup":
        host, mode, port, user, password, ssh_key, use_tls = require_config(cfg)
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        if mode == "ssh":
            rsc = call_ssh(host, port, user, ssh_key, "/export terse")
            out_file = BACKUP_DIR / f"mikrotik_{stamp}.rsc"
            out_file.write_text(rsc, encoding="utf-8")
        else:
            sections = [
                "/interface/print",
                "/interface/bridge/print",
                "/interface/bridge/port/print",
                "/ip/address/print",
                "/ip/route/print",
                "/ip/dhcp-client/print",
                "/ip/dhcp-server/print",
                "/ip/pool/print",
                "/ip/dns/print",
                "/ip/firewall/filter/print",
                "/ip/firewall/nat/print",
                "/queue/simple/print",
            ]
            snapshot = {"timestamp": stamp, "host": host, "sections": {}}
            for sec in sections:
                try:
                    snapshot["sections"][sec] = run_cmd(cfg, sec)
                except Exception as exc:
                    snapshot["sections"][sec] = {"error": str(exc)}
            out_file = BACKUP_DIR / f"mikrotik_{stamp}.json"
            out_file.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")

        print(f"Backup tersimpan di: {out_file}")
        return

    raise SystemExit(f"ERROR: Subcommand '{action}' tidak dikenal. Jalankan 'python mt.py --help'.")


if __name__ == "__main__":
    main()
