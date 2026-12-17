"""Private identity keys stay local. Session trust is limited to paired certificates."""

import hashlib
import os
import secrets
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from yia.settings import HOST_NAME

ROOT = Path("data/tls")
SERVER_NAME = "yia-hub"
ENROLL = "yia-enroll/1"
RENEW_BEFORE = timedelta(days=30)


class CertificateError(Exception):
    """Local TLS configuration cannot be used."""


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def issue(key, now):
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, secrets.token_hex(16))])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(SERVER_NAME)]), critical=False)
        .sign(key, hashes.SHA256())
    )


def generate(root=ROOT):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "workers").mkdir(mode=0o700, exist_ok=True)
    if any((root / name).exists() for name in ("local.key", "local.crt")):
        raise FileExistsError
    key = ec.generate_private_key(ec.SECP256R1())
    cert = issue(key, datetime.now(UTC))
    with os.fdopen(
        os.open(root / "local.key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as file:
        file.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    with (root / "local.crt").open("xb") as file:
        file.write(cert.public_bytes(serialization.Encoding.PEM))
    return cert.fingerprint(hashes.SHA256()).hex()


def read_cert(path):
    return ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))


def pin(der):
    key = x509.load_der_x509_certificate(der).public_key()
    spki = key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(spki).digest()


def verify(der, previous=None):
    """Validate a self-signed enrollment certificate, including continuity on renewal."""
    try:
        cert = x509.load_der_x509_certificate(der)
        key = cert.public_key()
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(
            key.curve, ec.SECP256R1
        ):
            raise ValueError
        cert.verify_directly_issued_by(cert)
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        now = datetime.now(UTC)
        if (
            SERVER_NAME not in san.get_values_for_type(x509.DNSName)
            or cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc
            or cert.not_valid_after_utc > now + timedelta(days=366)
        ):
            raise ValueError
        if previous and previous != der:
            old = x509.load_der_x509_certificate(previous)
            if pin(previous) != pin(der) or cert.not_valid_after_utc <= old.not_valid_after_utc:
                raise ValueError
    except (
        InvalidSignature,
        UnsupportedAlgorithm,
        x509.ExtensionNotFound,
        x509.DuplicateExtension,
        TypeError,
    ) as exc:
        raise ValueError("인증서 검증 실패") from exc


def ensure_local(root=ROOT):
    """Issue the initial certificate or refresh its validity without changing the key."""
    try:
        path = root / "local.crt"
        key_path = root / "local.key"
        if not key_path.exists() and not path.exists():
            generate(root)
            return True
        if key_path.stat().st_mode & 0o077:
            raise ValueError
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        now = datetime.now(UTC)
        if cert.not_valid_after_utc > now + RENEW_BEFORE:
            return False
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if key.public_key() != cert.public_key():
            raise ValueError
        renewed = issue(key, now)
        atomic_write(path, renewed.public_bytes(serialization.Encoding.PEM))
        return True
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise CertificateError from exc


def context(server, root):
    if (root / "local.key").stat().st_mode & 0o077:
        raise ValueError("개인 키 권한을 600으로 제한하세요.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(root / "local.crt", root / "local.key")
    return ctx


def session_context(root, workers):
    ctx = context(True, root)
    ctx.set_alpn_protocols([ENROLL])
    for der in workers:
        ctx.load_verify_locations(cadata=der)
    return ctx


def hub_context(host, root=ROOT):
    try:
        ensure_local(root)
        workers = {}
        pins = {pin(read_cert(root / "local.crt"))}
        for path in sorted((root / "workers").glob("*.crt")):
            der = read_cert(path)
            if not HOST_NAME.fullmatch(path.stem) or path.stem == host or pin(der) in pins:
                raise ValueError("중복 인증서 또는 잘못된 워커 이름")
            workers[der] = path.stem
            pins.add(pin(der))
        return session_context(root, workers), workers
    except (OSError, ValueError) as exc:
        raise CertificateError from exc


def worker_context(root=ROOT):
    try:
        ctx = context(False, root)
        hub = read_cert(root / "hub.crt")
        ctx.load_verify_locations(cadata=hub)
        return ctx, hub
    except (OSError, ValueError) as exc:
        raise CertificateError from exc
