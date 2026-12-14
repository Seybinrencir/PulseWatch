"""run_ssl_check against a real TLS server at the other end of a socket pair."""

import contextlib
import ipaddress
import socket
import ssl
import threading
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from pulsewatch.engine.netguard import NetPolicy
from pulsewatch.engine.ssl import run_ssl_check
from pulsewatch.engine.types import ErrorType, SslCheckSpec

CA_KEY_USAGE = x509.KeyUsage(
    key_cert_sign=True,
    crl_sign=True,
    digital_signature=False,
    content_commitment=False,
    key_encipherment=False,
    data_encipherment=False,
    key_agreement=False,
    encipher_only=False,
    decipher_only=False,
)


class CertificateAuthority:
    """Issues certificates; `context` is a client that trusts only this authority."""

    def __init__(self, directory):
        self._directory = directory
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
        now = datetime.now(UTC)
        certificate = self._sign(
            x509.CertificateBuilder()
            .subject_name(self._name)
            .public_key(self._key.public_key())
            .not_valid_before(now - timedelta(days=3650))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(CA_KEY_USAGE, critical=True)
            .add_extension(self._key_id(), critical=False)
        )
        pem = certificate.public_bytes(serialization.Encoding.PEM).decode()
        self.context = ssl.create_default_context(cadata=pem)

    def server_context(self, expires_at, name="example.com"):
        """A TLS server whose certificate for `name` expires at `expires_at`."""
        key = ec.generate_private_key(ec.SECP256R1())
        try:
            san = x509.IPAddress(ipaddress.ip_address(name))
        except ValueError:
            san = x509.DNSName(name)
        certificate = self._sign(
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "server")]))
            .public_key(key.public_key())
            .not_valid_before(min(expires_at, datetime.now(UTC)) - timedelta(days=90))
            .not_valid_after(expires_at)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()),
                critical=False,
            )
        )
        path = self._directory / "server.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + certificate.public_bytes(serialization.Encoding.PEM)
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        return context

    def _sign(self, builder):
        return (
            builder.issuer_name(self._name)
            .serial_number(x509.random_serial_number())
            .sign(self._key, hashes.SHA256())
        )

    def _key_id(self):
        return x509.SubjectKeyIdentifier.from_public_key(self._key.public_key())


@pytest.fixture
def ca(tmp_path):
    return CertificateAuthority(tmp_path)


@pytest.fixture
def serve():
    """A connector to a server that runs `handler(socket)` in a thread."""
    threads = []

    def _serve(handler):
        ours, theirs = socket.socketpair()

        def run():
            with theirs:
                theirs.settimeout(5)
                handler(theirs)

        thread = threading.Thread(target=run)
        thread.start()
        threads.append(thread)
        return lambda ip, port, timeout_s: ours

    yield _serve
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()


@pytest.fixture
def check(dns, ca, serve):
    """Check a server whose certificate expires in `expires_in`."""

    def _check(expires_in, *, certificate_name="example.com", context=None, **spec_fields):
        server = ca.server_context(datetime.now(UTC) + expires_in, certificate_name)

        def handshake(connection):
            with contextlib.suppress(OSError):  # the client may reject the certificate
                server.wrap_socket(connection, server_side=True).close()

        fields = {"host": "example.com", "port": 443, "cert_expiry_days": 14, **spec_fields}
        return run_ssl_check(
            SslCheckSpec(**fields),
            NetPolicy(),
            resolver=dns,
            connector=serve(handshake),
            context=context or ca.context,
        )

    return _check


def test_valid_certificate(check):
    outcome = check(timedelta(days=60))

    assert outcome.ok is True
    assert outcome.error_type is None
    assert outcome.response_ms is not None
    expected = datetime.now(UTC) + timedelta(days=60)
    assert abs(outcome.cert_expires_at - expected) < timedelta(minutes=1)


@pytest.mark.parametrize(
    ("expires_in", "text"),
    [
        (timedelta(days=13, hours=12), "expires in 13 days, on "),
        (timedelta(days=1, hours=12), "expires in 1 day, on "),
        (timedelta(hours=12), "expires in less than a day, on "),
    ],
)
def test_certificate_that_expires_soon(check, expires_in, text):
    outcome = check(expires_in)

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.CERT_EXPIRING
    assert outcome.error_detail == f"{text}{outcome.cert_expires_at:%Y-%m-%d}"
    assert outcome.response_ms is not None


def test_the_number_of_days_is_configurable(check):
    assert check(timedelta(days=20), cert_expiry_days=14).ok is True
    assert check(timedelta(days=20), cert_expiry_days=30).error_type == ErrorType.CERT_EXPIRING
    assert check(timedelta(days=2), cert_expiry_days=1).ok is True


def test_expired_certificate(check):
    outcome = check(timedelta(days=-2))

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.TLS
    assert outcome.error_detail == "certificate verification failed: certificate has expired"
    assert outcome.cert_expires_at is None


def test_certificate_for_another_host(check):
    outcome = check(timedelta(days=60), certificate_name="other.example")

    assert outcome.error_type == ErrorType.TLS
    assert "is not valid for 'example.com'" in outcome.error_detail


def test_untrusted_certificate(check):
    outcome = check(timedelta(days=60), context=ssl.create_default_context())

    assert outcome.error_type == ErrorType.TLS
    assert outcome.error_detail.startswith("certificate verification failed: ")


def test_certificate_for_an_ip_address(check):
    assert check(timedelta(days=60), host="1.1.1.1", certificate_name="1.1.1.1").ok is True


def test_international_host_name(check, dns):
    dns.add("xn--mnchen-3ya.de", "93.184.216.34")

    outcome = check(timedelta(days=60), host="München.de", certificate_name="xn--mnchen-3ya.de")

    assert outcome.ok is True


def test_certificate_that_never_expires(check):
    outcome = check(datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC) - datetime.now(UTC))

    assert outcome.ok is True
    assert outcome.cert_expires_at.year == 9999
    assert outcome.cert_expires_at + timedelta(days=1)  # room for any time zone


def ssl_outcome(dns, connector, ca, timeout_s=5.0):
    spec = SslCheckSpec(host="example.com", port=443, cert_expiry_days=14, timeout_s=timeout_s)
    return run_ssl_check(spec, NetPolicy(), resolver=dns, connector=connector, context=ca.context)


def test_server_that_does_not_speak_tls(dns, serve, ca):
    def plain_text(connection):
        connection.sendall(b"220 mail.example.com ESMTP ready\r\n" * 4)
        connection.recv(4096)

    outcome = ssl_outcome(dns, serve(plain_text), ca)

    assert outcome.error_type == ErrorType.TLS
    assert outcome.error_detail.startswith("TLS handshake failed: ")


def test_server_that_hangs_up(dns, serve, ca):
    outcome = ssl_outcome(dns, serve(lambda connection: None), ca)

    assert outcome.ok is False
    assert outcome.error_type in (ErrorType.TLS, ErrorType.REFUSED)


def test_the_timeout_bounds_the_whole_handshake(dns, serve, ca):
    stop = threading.Event()

    def drip(connection):
        # The start of a TLS record that never ends: each byte arrives in time, the
        # handshake as a whole does not.
        with contextlib.suppress(OSError):  # the client gives up
            connection.sendall(b"\x16\x03\x03\x40\x00")
            while not stop.wait(0.05):
                connection.sendall(b"\x00")

    outcome = ssl_outcome(dns, serve(drip), ca, timeout_s=0.4)
    stop.set()

    assert outcome.error_type == ErrorType.TIMEOUT
    assert 300 <= outcome.response_ms < 2000


def test_blocked_target(ca):
    spec = SslCheckSpec(host="127.0.0.1", port=443, cert_expiry_days=14)

    outcome = run_ssl_check(spec, NetPolicy(allow_private=True), context=ca.context)

    assert outcome.error_type == ErrorType.BLOCKED
