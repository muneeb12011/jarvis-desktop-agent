"""
Web Push for the phone app: notifications that reach the phone even when the app is closed.

The standard way, with no third-party service of our own: the phone's browser (Chrome/Edge/Firefox on Android,
Safari on iPhone 16.4+ for an app added to the Home Screen) gives us a push endpoint at its vendor's push
service plus two keys. We sign each request with our VAPID key (RFC 8292) and encrypt the payload end to end
(RFC 8291, aes128gcm), so the push service only ever sees ciphertext.

Needs the `cryptography` package (in requirements.txt). Without it, push is reported unavailable and the phone
app falls back to notifications while it is open.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Push services we will POST to. A paired device chooses its endpoint, so without this list a stolen device
# token could make the PC send requests to any address (an internal admin page, say).
PUSH_HOST_SUFFIXES = (
    "fcm.googleapis.com",
    "android.googleapis.com",
    "push.apple.com",
    "push.services.mozilla.com",
    "notify.windows.com",
)
MAX_PAYLOAD = 3000  # bytes of JSON; the protocol allows about 4 KB after encryption overhead


def available() -> bool:
    try:
        import cryptography  # noqa: F401
    except Exception:
        return False
    return True


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    text = text.strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def endpoint_allowed(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return False
    return any(host == s or host.endswith("." + s) for s in PUSH_HOST_SUFFIXES)


def valid_subscription(sub: object) -> bool:
    if not isinstance(sub, dict):
        return False
    keys = sub.get("keys")
    if not isinstance(sub.get("endpoint"), str) or not isinstance(keys, dict):
        return False
    if len(sub["endpoint"]) > 2000 or not endpoint_allowed(sub["endpoint"]):
        return False
    try:
        return len(b64u_decode(str(keys.get("p256dh", "")))) == 65 and len(b64u_decode(str(keys.get("auth", "")))) >= 16
    except Exception:
        return False


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None, server_key=None) -> bytes:
    """RFC 8291 message encryption, one aes128gcm record."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    ua_pub_bytes = b64u_decode(p256dh)
    auth_secret = b64u_decode(auth)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    as_priv = server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = as_priv.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = as_priv.exchange(ec.ECDH(), ua_pub)
    salt = salt or os.urandom(16)
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_pub_bytes + as_pub + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!I", 4096) + bytes([len(as_pub)]) + as_pub + body


class Vapid:
    """Our push identity: one P-256 key pair, made on first use and kept in the data folder."""

    def __init__(self, path: Path, contact: str = "mailto:jarvis@example.com") -> None:
        self.path = path
        self.contact = contact
        self._key = None
        self._lock = threading.Lock()

    def _load(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        with self._lock:
            if self._key is not None:
                return self._key
            if self.path.exists():
                raw = self.path.read_bytes()
                if raw.startswith(b"-----BEGIN"):  # an older install kept it readable: encrypt it now, same key
                    self._key = serialization.load_pem_private_key(raw, password=None)
                    self._seal(raw)
                else:
                    from . import keystore

                    self._key = serialization.load_pem_private_key(keystore.unprotect(raw), password=None)
            else:
                key = ec.generate_private_key(ec.SECP256R1())
                pem = key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
                self.path.parent.mkdir(parents=True, exist_ok=True)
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

    def public_key(self) -> str:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        return b64u(self._load().public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))

    def authorization(self, endpoint: str, now: float | None = None) -> str:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

        parts = urlsplit(endpoint)
        claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": self.contact}
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        body = b64u(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = f"{head}.{body}".encode()
        r, s = decode_dss_signature(self._load().sign(signing_input, ec.ECDSA(hashes.SHA256())))
        token = f"{head}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        return f"vapid t={token}, k={self.public_key()}"


def send(vapid: Vapid, sub: dict, message: dict, ttl: int = 600, urgency: str = "normal", topic: str = "") -> int:
    """POST one notification. Returns the push service's status code (201 = accepted; 404/410 = the
    subscription is gone and should be forgotten), or 0 when it could not be sent at all."""
    import requests

    if not valid_subscription(sub):
        return 0
    data = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_PAYLOAD:
        trimmed = dict(message)
        trimmed["body"] = str(trimmed.get("body", ""))[:400]
        data = json.dumps(trimmed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")[:MAX_PAYLOAD]
    body = encrypt(data, sub["keys"]["p256dh"], sub["keys"]["auth"])
    headers = {
        "Authorization": vapid.authorization(sub["endpoint"]),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(int(ttl)),
        "Urgency": urgency if urgency in ("very-low", "low", "normal", "high") else "normal",
    }
    if topic:
        headers["Topic"] = "".join(ch for ch in topic if ch.isalnum() or ch in "-_")[:32]
    try:
        resp = requests.post(sub["endpoint"], data=body, headers=headers, timeout=10, allow_redirects=False)
    except Exception as e:
        logger.info("Push to the phone failed: %s", e)
        return 0
    if resp.status_code >= 300:
        logger.info("Push service answered %s: %s", resp.status_code, resp.text[:200])
    return resp.status_code
