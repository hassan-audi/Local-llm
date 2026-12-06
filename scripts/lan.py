"""Serve the existing OpenCode web UI through an authenticated Private LAN listener."""

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import plistlib
import secrets
import socket
import ssl
import subprocess
from threading import Lock, Thread
import time
from urllib.parse import unquote, urlsplit
from uuid import NAMESPACE_URL, uuid5

import psutil

from llama_stack import ROOT, request


PORT = 8443
DIRECTORY = ROOT / "runtime/lan"
PASSWORD = DIRECTORY / "password.txt"
CA = DIRECTORY / "install-on-iphone.cer"
PROFILE = DIRECTORY / "install-on-iphone.mobileconfig"
RULE = "LocalQwenLan-8443"
USER = "opencode"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade"}


def local_hostname():
    return socket.gethostname().split(".", 1)[0].lower() + ".local"


def network():
    script = r"""$env:PSModulePath = "$PSHOME\Modules;$env:PSModulePath"
    $routes = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric
    foreach ($route in $routes) {
        $profile = Get-NetConnectionProfile -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue
        if ($profile.NetworkCategory -ne 'Private') { continue }
        $addr = Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 |
            Where-Object { $_.AddressState -eq 'Preferred' -and !$_.SkipAsSource -and $_.IPAddress -notlike '169.254.*' } |
            Select-Object -First 1
        if ($addr) {
            @{ address=$addr.IPAddress; prefix=$addr.PrefixLength; interface=$addr.InterfaceAlias } | ConvertTo-Json -Compress
            exit 0
        }
    }
    exit 2
    """
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=25)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("LAN mode requires a Private IPv4 interface with a default route")
    result = json.loads(result.stdout)
    result["subnet"] = str(ipaddress.ip_interface(f"{result['address']}/{result['prefix']}").network)
    return result


def firewall(lan, elevate):
    script = ROOT / "scripts/LanFirewall.ps1"
    args = ["-Address", lan["address"], "-Subnet", ipaddress.ip_network(lan["subnet"]).with_netmask,
            "-Interface", lan["interface"],
            "-Port", str(PORT), "-Rule", RULE, "-Program", psutil.Process().exe()]
    shell = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"]
    result = subprocess.run([*shell, "-File", str(script), *args], timeout=30)
    if result.returncode == 0:
        return
    if result.returncode != 2:
        raise RuntimeError("Could not verify the effective Windows Private firewall policy")
    if not elevate:
        raise RuntimeError("The Private LAN firewall scope no longer matches")
    # Switch and parameter names must remain PowerShell tokens in the encoded command.
    params = " ".join(f"{name} '{value.replace(chr(39), chr(39) * 2)}'" for name, value in zip(args[::2], args[1::2]))
    quoted_script = "'" + str(script).replace("'", "''") + "'"
    encoded = base64.b64encode(f"& {quoted_script} {params} -Apply; exit $LASTEXITCODE".encode("utf-16-le")).decode()
    print("Approve Windows elevation to apply the Private-only OpenCode firewall rule.", flush=True)
    cmd = ("$ErrorActionPreference='Stop'; $p=Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
           f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','{encoded}'; exit $p.ExitCode")
    subprocess.run([*shell, "-Command", cmd], check=True, timeout=180)
    firewall(lan, elevate=False)


def protect_directory():
    import ntsecuritycon
    import win32api
    import win32con
    import win32security as security

    DIRECTORY.mkdir(parents=True, exist_ok=True)
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user, _ = security.GetTokenInformation(token, security.TokenUser)
    finally:
        token.Close()
    acl = security.ACL()
    for sid in (user, security.CreateWellKnownSid(security.WinLocalSystemSid, None)):
        acl.AddAccessAllowedAceEx(security.ACL_REVISION, security.OBJECT_INHERIT_ACE | security.CONTAINER_INHERIT_ACE,
                                  ntsecuritycon.FILE_ALL_ACCESS, sid)
    security.SetNamedSecurityInfo(str(DIRECTORY), security.SE_FILE_OBJECT,
                                  security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
                                  None, None, acl, None)
    for path in DIRECTORY.iterdir():
        if path.is_file():
            security.SetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
                                          security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
                                          None, None, acl, None)


def certificates(address):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(timezone.utc)
    root_key = DIRECTORY / "ca-key.pem"
    key_path = DIRECTORY / "server-key.pem"
    cert_path = DIRECTORY / "server.pem"

    def private(path):
        key = ec.generate_private_key(ec.SECP256R1())
        path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
        return key

    def builder(subject, issuer, key, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=days)))

    if root_key.exists() != CA.exists():
        raise RuntimeError("Incomplete LAN certificate authority in runtime/lan")
    if not CA.exists():
        key = private(root_key)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Local Qwen LAN")])
        root = (builder(name, name, key, 3650).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
                .sign(key, hashes.SHA256()))
        CA.write_bytes(root.public_bytes(serialization.Encoding.DER))
    else:
        root = x509.load_der_x509_certificate(CA.read_bytes())
        key = serialization.load_pem_private_key(root_key.read_bytes(), password=None)
    if root.not_valid_after_utc < now + timedelta(days=91):
        raise RuntimeError("The LAN certificate authority needs renewal")
    identifier = "local.qwen.lan." + root.fingerprint(hashes.SHA256()).hex()
    PROFILE.write_bytes(plistlib.dumps({
        "PayloadType": "Configuration", "PayloadVersion": 1, "PayloadIdentifier": identifier,
        "PayloadUUID": str(uuid5(NAMESPACE_URL, identifier)), "PayloadDisplayName": "Local Qwen LAN",
        "PayloadContent": [{"PayloadType": "com.apple.security.root", "PayloadVersion": 1,
                            "PayloadIdentifier": identifier + ".root",
                            "PayloadUUID": str(uuid5(NAMESPACE_URL, identifier + ".root")),
                            "PayloadDisplayName": "Local Qwen LAN", "PayloadCertificateFileName": CA.name,
                            "PayloadContent": CA.read_bytes()}],
    }))
    ip = ipaddress.ip_address(address)
    leaf_key = private(key_path)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])
    leaf = (builder(name, root.subject, leaf_key, 90).add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip)]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).sign(key, hashes.SHA256()))
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
    ssl_context.load_cert_chain(cert_path, key_path)
    return ssl_context


def basic(password):
    return "Basic " + base64.b64encode(f"{USER}:{password}".encode()).decode()


class ManagedEngine:
    def __init__(self, base, auth, desktop_pid):
        self.base, self.auth, self.desktop_pid = base, auth, desktop_pid
        self.lock = Lock()
        self.target = None
        self.expires = 0

    def connection(self):
        with self.lock:
            if time.monotonic() < self.expires:
                return self.target
            status = request(self.base, "/experimental/engine-v2-preview/status", headers=self.auth, timeout=4)
            if not status.get("chatRouting") or not status.get("running"):
                raise RuntimeError("Desktop's managed engine is unavailable")
            engine = psutil.Process(status["pid"])
            if not any(p.pid == self.desktop_pid for p in engine.parents()) or Path(engine.cwd()).resolve() != ROOT:
                raise RuntimeError("Managed engine is not serving this workspace")
            ports = [c.laddr.port for c in engine.net_connections("tcp")
                     if c.status == psutil.CONN_LISTEN and c.laddr.ip == "127.0.0.1"]
            if len(ports) != 1:
                raise RuntimeError("Could not identify the managed loopback listener")
            self.target = ports[0], basic(engine.environ()["OPENCODE_PASSWORD"])
            self.expires = time.monotonic() + 2
            return self.target


@contextmanager
def serve(lan, engine):
    protect_directory()
    if not PASSWORD.exists():
        PASSWORD.write_text(secrets.token_urlsafe(24) + "\n", encoding="ascii")
    scheme = lan.get("scheme", "https")
    host = f"{lan['address']}:{PORT}"
    allowed_hosts = {host}
    if scheme == "http":
        allowed_hosts.add(f"{local_hostname()}:{PORT}")
    context = certificates(lan["address"]) if scheme == "https" else None
    expected = basic(PASSWORD.read_text(encoding="ascii").strip())
    subnet = ipaddress.ip_network(lan["subnet"])

    class Proxy(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *_):
            pass

        def forward(self):
            requested_host = self.headers.get("Host", "").lower()
            if requested_host not in allowed_hosts or ipaddress.ip_address(self.client_address[0]) not in subnet:
                return self.send_error(403)
            if self.headers.get("Sec-Fetch-Site") == "cross-site" or self.headers.get("Origin") not in (None, f"{scheme}://{requested_host}"):
                return self.send_error(403)
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected.encode()):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Local OpenCode", charset="UTF-8"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            route = urlsplit(self.path)
            if route.netloc or route.scheme or not self.path.startswith("/") or self.headers.get("Transfer-Encoding"):
                return self.send_error(400)
            if unquote(route.path).startswith(("/auth/", "/api/pair")):
                return self.send_error(403)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.send_error(400)
            if not 0 <= length <= 32 * 1024 * 1024:
                return self.send_error(413)
            response_started = False
            conn = None
            try:
                port, auth = engine.connection()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
                headers = {k: v for k, v in self.headers.items() if k.lower() in {"content-type", "accept", "range"}}
                headers["Authorization"] = auth
                conn.request(self.command, self.path, self.rfile.read(length) if length else None, headers)
                response = conn.getresponse()
                self.send_response(response.status)
                for k, v in response.getheaders():
                    if k.lower() in HOP | {"set-cookie", "www-authenticate", "cache-control", "server", "date"}:
                        continue
                    if k.lower() == "location" and v.startswith(f"http://127.0.0.1:{port}/"):
                        v = v.removeprefix(f"http://127.0.0.1:{port}")
                    self.send_header(k, v)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                response_started = True
                if self.command != "HEAD":
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
            except (OSError, RuntimeError, KeyError, psutil.Error, http.client.HTTPException):
                if not response_started:
                    self.send_error(502, "Desktop OpenCode service unavailable")
            finally:
                if conn is not None:
                    conn.close()

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = forward

    with ThreadingHTTPServer((lan["address"], PORT), Proxy) as server:
        # Wrap accepted clients so a stalled TLS handshake cannot block the accept loop.
        finish = server.finish_request

        def finish_tls(sock, address):
            try:
                sock.settimeout(30)
                with context.wrap_socket(sock, server_side=True) as secure:
                    finish(secure, address)
            except OSError:
                pass

        if context is not None:
            server.finish_request = finish_tls
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"{scheme}://{host}"
        finally:
            server.shutdown()
            thread.join(timeout=3)


def ready(url):
    import urllib.request
    handlers = [urllib.request.ProxyHandler({})]
    if urlsplit(url).scheme == "https":
        trust = ssl.create_default_context(cadata=ssl.DER_cert_to_PEM_cert(CA.read_bytes()))
        handlers.append(urllib.request.HTTPSHandler(context=trust))
    client = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url + "/", headers={"Authorization": basic(PASSWORD.read_text(encoding="ascii").strip())})
    with client.open(req, timeout=10) as response:
        if response.status != 200 or "text/html" not in response.headers.get("Content-Type", ""):
            raise RuntimeError("LAN OpenCode UI did not pass its health check")
