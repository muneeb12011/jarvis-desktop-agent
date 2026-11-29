"""The phone port's HTTPS on the Wi-Fi: Zuvo's own limited certificate authority, a real TLS listener that a
client trusting only that authority accepts, plain http from the Wi-Fi redirected, and the CA download."""

import asyncio
import socket
import ssl

import pytest

from app import config, mobile, phone_tls


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def tls_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mobile, "STORE", mobile.Store(tmp_path / "mobile.json"))
    monkeypatch.setattr(mobile, "LOCKOUT", mobile.Lockout())
    monkeypatch.setattr(mobile, "lan_addresses", lambda: [{"ip": "192.168.1.20", "kind": "lan", "iface": "wifi"}])
    return tmp_path


def test_ca_is_limited_to_private_addresses_and_kept_between_starts(tls_env):
    from cryptography import x509

    cert_p, _key = phone_tls.server_files(["192.168.1.20", "8.8.8.8"])
    chain = x509.load_pem_x509_certificates(cert_p.read_bytes())
    leaf, ca = chain
    nc = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert nc.critical and any(str(n.value) == "192.168.0.0/16" for n in nc.value.permitted_subtrees)
    ips = [str(i) for i in leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)]
    assert "192.168.1.20" in ips and "8.8.8.8" not in ips  # a public address is never put in the certificate
    fp = phone_tls.fingerprint()
    phone_tls.server_files(["10.0.0.5"])
    assert phone_tls.fingerprint() == fp  # same authority next time: an installed certificate keeps working
    assert len(fp.split(":")) == 32


def test_https_listener_is_trusted_with_only_zuvos_ca_and_plain_http_redirects(tls_env, monkeypatch):
    import httpx

    monkeypatch.setattr(config, "MOBILE_BIND", "lan")
    monkeypatch.setattr(config, "MOBILE_TLS", True)
    monkeypatch.setattr(config, "MOBILE_TLS_PORT", _free_port())
    gw = mobile.Gateway()
    gw.port = _free_port()
    monkeypatch.setattr(mobile, "GATEWAY", gw)
    ca_file = tls_env / "ca-only.pem"

    async def go():
        assert await gw.start() and gw.tls_running
        ca_file.write_bytes((tls_env / "phone_tls" / "ca.pem").read_bytes())
        ctx = ssl.create_default_context(cafile=str(ca_file))  # trusts nothing but Zuvo's authority
        async with httpx.AsyncClient(verify=ctx) as c:
            info = await c.get(f"https://127.0.0.1:{gw.tls_port}/api/info")
            crt = await c.get(f"https://127.0.0.1:{gw.tls_port}/zuvo-ca.crt")
        async with httpx.AsyncClient() as c:
            local_plain = await c.get(f"http://127.0.0.1:{gw.port}/api/info")  # this PC (tailscale serve) stays on http
        st = mobile.status()
        await gw.stop()
        return info, crt, local_plain, st

    info, crt, local_plain, st = asyncio.run(go())
    assert info.status_code == 200 and info.json()["own_cert"] is True
    assert crt.status_code == 200 and crt.headers["content-type"] == "application/x-x509-ca-cert" and crt.content[:1] == b"\x30"
    assert local_plain.status_code == 200
    assert st["tls"]["on"] and st["addresses"]["lan"] == [f"https://192.168.1.20:{config.MOBILE_TLS_PORT}"]
    assert not gw.running and not gw.tls_running


def _call(scope):
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(m):
        sent.append(m)

    asyncio.run(mobile.GatewayGuard(app)(scope, receive, send))
    return sent


def test_plain_http_from_the_wifi_only_gets_a_redirect(monkeypatch):
    class Running:
        def done(self):
            return False

    gw = mobile.Gateway()
    gw.tls_port, gw._tls_task = 8788, Running()
    monkeypatch.setattr(mobile, "GATEWAY", gw)
    base = {"type": "http", "scheme": "http", "path": "/", "query_string": b"x=1", "client": ("192.168.1.7", 5000),
            "headers": [(b"host", b"192.168.1.20:8787")]}
    r = _call({**base, "method": "GET"})
    assert r[0]["status"] == 308 and dict(r[0]["headers"])[b"location"] == b"https://192.168.1.20:8788/?x=1"
    assert _call({**base, "method": "POST", "path": "/api/pair", "headers": base["headers"] + [(b"origin", b"http://192.168.1.20:8787")]})[0]["status"] == 403
    assert _call({**base, "method": "GET", "client": ("127.0.0.1", 1)})[0]["status"] == 200  # tailscale serve
    assert _call({**base, "method": "GET", "scheme": "https"})[0]["status"] == 200
    assert _call({**base, "method": "GET", "path": "/zuvo-ca.crt"})[0]["status"] == 200


def test_tls_can_be_switched_off(tls_env, monkeypatch):
    monkeypatch.setattr(config, "MOBILE_TLS", False)
    gw = mobile.Gateway()
    asyncio.run(gw._start_tls())
    assert not gw.tls_running and gw.tls_port == 0


def test_qr_svg_cannot_be_restyled_into_a_blank_box():
    from app import qr

    svg = qr.svg("https://192.168.1.20:8788/#pair=x")
    assert 'fill="#000" stroke="none"' in svg and 'fill="#fff" stroke="none"' in svg
