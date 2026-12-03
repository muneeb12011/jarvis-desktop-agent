"""Phone link hardening (PHONE-AWAY.md, Security). Safe to run twice. Run from the screen-agent folder:
python apply_security.py"""
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent / "backend" / "app"

GUARD = '''        if (scope.get("scheme") in ("http", "ws") and not GATEWAY.tls_running and _plain_network(peer)
                and not _allow_plain_http()):
            # HTTPS on the Wi-Fi isn't running (see Settings > Phone): plain http there would let anyone on the same
            # Wi-Fi read the phone's key and everything it sees. Tailscale addresses are encrypted by WireGuard.
            logger.warning("Phone port: refused plain http from %s (HTTPS on Wi-Fi is off).", peer)
            return await _refuse(kind, send, 403, b"The secure link isn't running on the PC, so Zuvo won't talk over "
                                 b"plain http. Use the Tailscale address, or fix HTTPS in Zuvo > Settings > Phone.")
'''
HELPERS = '''

def _plain_network(peer: str) -> bool:
    """A phone on the Wi-Fi or another network, where plain http could be read. Not this PC itself (tailscale serve
    hands requests over on 127.0.0.1 after HTTPS) and not a Tailscale address (100.64.0.0/10), whose traffic
    WireGuard already encrypts end to end."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return not ip.is_loopback and ip not in ipaddress.ip_network("100.64.0.0/10")


def _allow_plain_http() -> bool:
    """JARVIS_MOBILE_ALLOW_HTTP=1: accept plain http on the Wi-Fi anyway (not recommended)."""
    return os.environ.get("JARVIS_MOBILE_ALLOW_HTTP", "").strip().lower() in ("1", "on", "true", "yes")
'''
ADMIN = '''

@admin_router.get("/away")
async def admin_away(x_jarvis_token: str | None = Header(default=None)) -> dict:
    """Settings > Phone: what's ready for using the phone from anywhere (PHONE-AWAY.md)."""
    _admin(x_jarvis_token)
    from . import phone_extra

    return await asyncio.to_thread(phone_extra.away_check)


@admin_router.post("/away/fix")
async def admin_away_fix(x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    from . import phone_extra

    if config.MOBILE_BIND != "local" and not GATEWAY.running:
        await GATEWAY.start()
    return await asyncio.to_thread(phone_extra.away_fix)
'''
VAPID_OLD = '''            if self.path.exists():
                self._key = serialization.load_pem_private_key(self.path.read_bytes(), password=None)
            else:'''
VAPID_NEW = '''            if self.path.exists():
                raw = self.path.read_bytes()
                if raw.startswith(b"-----BEGIN"):  # an older install kept it readable: encrypt it now, same key
                    self._key = serialization.load_pem_private_key(raw, password=None)
                    self._seal(raw)
                else:
                    from . import keystore

                    self._key = serialization.load_pem_private_key(keystore.unprotect(raw), password=None)
            else:'''
VAPID_WRITE_OLD = '''                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_bytes(pem)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                self._key = key
            return self._key
'''
VAPID_WRITE_NEW = '''                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._seal(pem)
                self._key = key
            return self._key

    def _seal(self, pem: bytes) -> None:
        """Keep the push signing key encrypted to this Windows account (DPAPI), like the API keys: a copy of the
        file can't be used to send fake notifications to your phones."""
        try:
            from . import keystore

            data = keystore.protect(pem)
        except Exception:
            data = pem
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(data)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
'''

EDITS = [
    ("mobile.py", '        ip = client_ip(scope.get("client"), headers)\n        scope.setdefault("state", {})["phone_ip"] = ip\n',
     GUARD, "_allow_plain_http()):", "before"),
    ("mobile.py", "\n\ndef _csp(host: str) -> str:", HELPERS, "def _plain_network(", "before"),
    ("mobile.py", None, ADMIN, '@admin_router.get("/away")', "end"),
    ("webpush.py", VAPID_OLD, VAPID_NEW, "keystore.unprotect(raw)", "replace"),
    ("webpush.py", VAPID_WRITE_OLD, VAPID_WRITE_NEW, "def _seal(self", "replace"),
]


def main() -> int:
    for rel, anchor, add, mark, where in EDITS:
        p = APP / rel
        raw = p.read_bytes().decode("utf-8")
        crlf = "\r\n" in raw
        s = raw.replace("\r\n", "\n")
        if mark in s:
            print(f"already {rel}: {mark}")
            continue
        if where == "end":
            s = s.rstrip("\n") + "\n" + add
        else:
            i = s.find(anchor)
            if i < 0:
                print(f"ANCHOR MISSING in {rel}: {anchor[:60]!r}")
                return 1
            if where == "before":
                s = s[:i] + add + s[i:]
            elif where == "replace":
                s = s[:i] + add + s[i + len(anchor):]
        if crlf:
            s = s.replace("\n", "\r\n")
        p.write_bytes(s.encode("utf-8"))
        print(f"updated {rel}: {mark}")
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
