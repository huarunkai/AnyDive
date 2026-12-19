"""Per-run TLS certificate and pairing URL for the local phone service."""

import hashlib
import ipaddress
from pathlib import Path
import ssl
import subprocess
import tempfile


def configure(host, port, token):
    if not 1 <= port <= 65535:
        raise ValueError("端口无效")
    address = lan_ip(host)
    with tempfile.TemporaryDirectory() as tmp:
        ctx, pin = certificate(Path(tmp), "IP:" + str(address), 7)
    return ctx, f"wss://{address}:{port}/phone#{token}.{pin}"


def certificate(folder, san, days):
    cert = folder / "cert.pem"
    key = folder / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            str(days),
            "-subj",
            "/CN=AnyDive Mobile",
            "-addext",
            "subjectAltName=" + san,
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        stderr=subprocess.DEVNULL,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    return ctx, pin


def lan_ip(host):
    ip = ipaddress.IPv4Address(host)
    if not any(
        ip in ipaddress.IPv4Network(net)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("请指定 Mac 的局域网 IPv4 地址")
    return ip
