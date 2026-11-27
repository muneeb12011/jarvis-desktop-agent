"""Web Push: the encryption a phone's browser can decrypt (RFC 8291), signed VAPID headers (RFC 8292)."""

import base64
import json

import pytest

from app import webpush

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402


def _phone_keys():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return priv, pub, b"0123456789abcdef"


def _decrypt(body: bytes, ua_priv, ua_pub: bytes, auth: bytes) -> bytes:
    """What the phone's browser does with a push message."""
    salt, idlen = body[:16], body[20]
    as_pub = body[21 : 21 + idlen]
    ct = body[21 + idlen :]
    shared = ua_priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    prk_key = webpush._hmac(auth, shared)
    ikm = webpush._hmac(prk_key, b"WebPush: info\x00" + ua_pub + as_pub + b"\x01")
    prk = webpush._hmac(salt, ikm)
    cek = webpush._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = webpush._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    plain = AESGCM(cek).decrypt(nonce, ct, None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


def test_round_trip():
    priv, pub, auth = _phone_keys()
    msg = json.dumps({"title": "Jarvis needs your OK", "body": "Delete 3 files?"}).encode()
    body = webpush.encrypt(msg, webpush.b64u(pub), webpush.b64u(auth))
    assert int.from_bytes(body[16:20], "big") == 4096
    assert _decrypt(body, priv, pub, auth) == msg


def test_rfc8291_example_vector():
    """The worked example in RFC 8291 section 5."""
    ua_priv = ec.derive_private_key(
        int.from_bytes(webpush.b64u_decode("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"), "big"), ec.SECP256R1()
    )
    as_priv = ec.derive_private_key(
        int.from_bytes(webpush.b64u_decode("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1()
    )
    ua_pub = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
    body = webpush.encrypt(
        b"When I grow up, I want to be a watermelon",
        ua_pub,
        "BTBZMqHH6r4Tts7J_aSIgg",
        salt=webpush.b64u_decode("DGv6ra1nlYgDCS1FRnbzlw"),
        server_key=as_priv,
    )
    expected = (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_y"
        "l95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )
    assert webpush.b64u(body) == expected
    assert ua_priv  # the phone side of the example decrypts it too
    assert _decrypt(body, ua_priv, webpush.b64u_decode(ua_pub), webpush.b64u_decode("BTBZMqHH6r4Tts7J_aSIgg")).startswith(b"When I grow up")


def test_vapid_header_is_a_valid_es256_jwt(tmp_path):
    v = webpush.Vapid(tmp_path / "k.pem", "mailto:me@example.com")
    header = v.authorization("https://fcm.googleapis.com/fcm/send/abc")
    t = header.split("t=")[1].split(",")[0]
    k = header.split("k=")[1]
    head, body, sig = t.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    assert claims["aud"] == "https://fcm.googleapis.com" and claims["sub"] == "mailto:me@example.com"
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.b64u_decode(k))
    raw = webpush.b64u_decode(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub.verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    # the same key comes back after a restart
    assert webpush.Vapid(tmp_path / "k.pem").public_key() == k


@pytest.mark.parametrize(
    "url,ok",
    [
        ("https://fcm.googleapis.com/fcm/send/x", True),
        ("https://web.push.apple.com/QO", True),
        ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
        ("https://wns2-by3p.notify.windows.com/w/?token=x", True),
        ("http://fcm.googleapis.com/fcm/send/x", False),
        ("https://fcm.googleapis.com.evil.example/x", False),
        ("https://192.168.1.1/admin", False),
        ("https://user:pw@fcm.googleapis.com/x", False),
    ],
)
def test_only_real_push_services(url, ok):
    assert webpush.endpoint_allowed(url) is ok
