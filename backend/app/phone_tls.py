"""
HTTPS for the phone app on your Wi-Fi.

Phone browsers only allow the microphone, installing the app and notifications on a secure (https) address, and
plain http lets anyone on the same Wi-Fi read the traffic. So the phone port also speaks HTTPS on the LAN:

    * Zuvo makes its own small certificate authority, once, for this PC only. Its private key is encrypted to your
      Windows account (DPAPI) and never leaves the PC. The authority is limited (X.509 name constraints) to private
      network addresses and .local names, so even a stolen copy could not vouch for google.com or your bank.
    * At each start it issues a short-lived server certificate for this PC's current Wi-Fi and Tailscale addresses.
    * The phone can install the authority's certificate (GET /zuvo-ca.crt, public) so the address shows a normal
      lock; before that, the browser warns once and you can continue. The fingerprint is shown on the PC so you can
      check you're installing the right one.

Plain http on the phone port then only serves this PC itself (tailscale serve) and sends everyone else to https.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import logging
import os
import socket
import threading
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

CA_DAYS = 3650
LEAF_DAYS = 90
_PRIVATE_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8"]
_lock = threading.Lock()


def _dir() -> Path:
    d = config.DATA_DIR / "phone_tls"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _ca():
    """(ca_cert, ca_key), created on first use. The key file is DPAPI-encrypted on Windows."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from . import keystore

    cert_p, key_p = _dir() / "ca.pem", _dir() / "ca.key"
    if cert_p.exists() and key_p.exists():
        try:
            cert = x509.load_pem_x509_certificate(cert_p.read_bytes())
            key = serialization.load_pem_private_key(keystore.unprotect(key_p.read_bytes()), None)
            if cert.not_valid_after_utc > _now() + dt.timedelta(days=30):
                return cert, key
        except Exception:
            logger.warning("Phone HTTPS: the saved certificate authority couldn't be read; making a new one")
    key = ec.generate_private_key(ec.SECP256R1())
    host = (socket.gethostname() or "this PC")[:40]
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Zuvo phone link ({host})"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Zuvo on your PC")])
    permitted = [x509.IPAddress(ipaddress.ip_network(n)) for n in _PRIVATE_NETS] + [x509.DNSName("local"),
                                                                                     x509.DNSName("localhost")]
    if _hostname():
        permitted.append(x509.DNSName(_hostname()))
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - dt.timedelta(minutes=5)).not_valid_after(_now() + dt.timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                     key_encipherment=False, data_encipherment=False, key_agreement=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem_key = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    _write(key_p, keystore.protect(pem_key))
    _write(cert_p, cert.public_bytes(serialization.Encoding.PEM))
    logger.info("Phone HTTPS: made this PC's certificate authority")
    return cert, key


def _hostname() -> str:
    h = (socket.gethostname() or "").strip().lower()
    return h if h and all(c.isalnum() or c == "-" for c in h) else ""


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def server_files(ips: list[str]) -> tuple[Path, Path]:
    """(cert chain file, key file) for uvicorn, valid for these IPs, localhost and this PC's name."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    with _lock:
        ca, ca_key = _ca()
        key = ec.generate_private_key(ec.SECP256R1())
        alt: list = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
        if _hostname():
            alt += [x509.DNSName(_hostname()), x509.DNSName(_hostname() + ".local")]
        for ip in ips:
            try:
                a = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if any(a in ipaddress.ip_network(n) for n in _PRIVATE_NETS) and x509.IPAddress(a) not in alt:
                alt.append(x509.IPAddress(a))
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Zuvo phone app")]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(minutes=5)).not_valid_after(_now() + dt.timedelta(days=LEAF_DAYS))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        cert_p, key_p = _dir() / "server.pem", _dir() / "server.key"
        _write(key_p, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        _write(cert_p, cert.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM))
        return cert_p, key_p


def ca_der() -> bytes:
    from cryptography.hazmat.primitives import serialization

    with _lock:
        return _ca()[0].public_bytes(serialization.Encoding.DER)


def fingerprint() -> str:
    """SHA-256 of the authority's certificate, as phones show it (AB:CD:...)."""
    h = hashlib.sha256(ca_der()).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))
