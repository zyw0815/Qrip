"""Pinned, opt-in CA maintenance for Qrip-owned Linux guests (#158)."""
from pathlib import Path
import hashlib
import time

import certifi

# Public Apple Inc. Root, identical to the last PEM in the reviewed Lima
# archive (vendor/macos-native/BUILD_PROVENANCE.json). DER fingerprint:
# https://support.apple.com/en-ie/105116 — Apple Root CA, expires 2035.
# Never load this into a global/system or non-Apple TLS context.
APPLE_ROOT = b"""-----BEGIN CERTIFICATE-----
MIIEuzCCA6OgAwIBAgIBAjANBgkqhkiG9w0BAQUFADBiMQswCQYDVQQGEwJVUzET
MBEGA1UEChMKQXBwbGUgSW5jLjEmMCQGA1UECxMdQXBwbGUgQ2VydGlmaWNhdGlv
biBBdXRob3JpdHkxFjAUBgNVBAMTDUFwcGxlIFJvb3QgQ0EwHhcNMDYwNDI1MjE0
MDM2WhcNMzUwMjA5MjE0MDM2WjBiMQswCQYDVQQGEwJVUzETMBEGA1UEChMKQXBw
bGUgSW5jLjEmMCQGA1UECxMdQXBwbGUgQ2VydGlmaWNhdGlvbiBBdXRob3JpdHkx
FjAUBgNVBAMTDUFwcGxlIFJvb3QgQ0EwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAw
ggEKAoIBAQDkkakJH5HbHkdQ6wXtXnmELes2oldMVeyLGYne+Uts9QerIjAC6Bg+
+FAJ039BqJj50cpmnCRrEdCju+QbKsMflZ56DKRHi1vUFjczy8QPTc4UadHJGXL1
XQ7Vf1+b8iUDulWPTV0N8WQ1IxVLFVkds5T39pyez1C6wVhQZ48ItCD3y6wsIG9w
tj8BMIy3Q88PnT3zK0koGsj+zrW5DtleHNbLPbU6rfQPDgCSC7EhFi501TwN22IW
q6NxkkdTVcGvL0Gz+PvjcM3mo0xFfh9Ma1CWQYnEdGILEINBhzOKgbEwWOxaBDKM
aLOPHd5lc/9nXmW8Sdh2nzMUZaF3lMktAgMBAAGjggF6MIIBdjAOBgNVHQ8BAf8E
BAMCAQYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUK9BpR5R2Cf70a40uQKb3
R01/CF4wHwYDVR0jBBgwFoAUK9BpR5R2Cf70a40uQKb3R01/CF4wggERBgNVHSAE
ggEIMIIBBDCCAQAGCSqGSIb3Y2QFATCB8jAqBggrBgEFBQcCARYeaHR0cHM6Ly93
d3cuYXBwbGUuY29tL2FwcGxlY2EvMIHDBggrBgEFBQcCAjCBthqBs1JlbGlhbmNl
IG9uIHRoaXMgY2VydGlmaWNhdGUgYnkgYW55IHBhcnR5IGFzc3VtZXMgYWNjZXB0
YW5jZSBvZiB0aGUgdGhlbiBhcHBsaWNhYmxlIHN0YW5kYXJkIHRlcm1zIGFuZCBj
b25kaXRpb25zIG9mIHVzZSwgY2VydGlmaWNhdGUgcG9saWN5IGFuZCBjZXJ0aWZp
Y2F0aW9uIHByYWN0aWNlIHN0YXRlbWVudHMuMA0GCSqGSIb3DQEBBQUAA4IBAQBc
NplMLXi37Yyb3PN3m/J20ncwT8EfhYOFG5k9RzfyqZtAjizUsZAS2L70c5vu0mQP
y3lPNNiiPvl4/2vIB+x9OYOLUyDTOMSxv5pPCmv/K/xZpwUJfBdAVhEedNO3iyM7
R6PVbyTi69G3cN8PReEnyvFteO3ntRcXqNx+IjXKJdXZD9Zr1KIkIxH3oayPc4Fg
xhtbCS+SsvhESPBgOJ4V9T0mZyCKM2r3DYLP3uujL/lTaltkwGMzd/c6ByxW69oP
IQ7aunMZT7XZNn/Bh1XZp5m5MkL72NVxnn6hUrcbvZNCJBIqxw8dtk2cXmPIS4AX
UKqK1drk/NAJBzewdXUh
-----END CERTIFICATE-----
"""

# Pin whole payloads, not a user-selected file or a downloaded certificate.
# certifi + Apple for the desktop check and Lima repair, Ubuntu + Apple for
# WSL. The original publisher checks on both runtime archives stay intact.
CA_SHA256 = 'dc2edd05b70c66c21914b9ed6a89582c64562864a5b19bf2119151c9bb233d0b'
WINDOWS_CA_SHA256 = '5c513705cad19b06834b31a7a47600969279cf411f5ea61c290880812368fe5c'


def windows_bundle(original):
    pem = original + APPLE_ROOT
    if hashlib.sha256(pem).hexdigest() != WINDOWS_CA_SHA256:
        raise ValueError('bundled_runtime_invalid')
    return pem


def candidate(windows_resources=None):
    try:
        if windows_resources is not None:
            from windows_runtime_assets import CA_SHA256 as original, verified_files
            name = 'ca-certificates.crt'
            return windows_bundle(verified_files(windows_resources, {name: original})[name])
        with Path(certifi.where()).open('rb') as source:
            pem = source.read(1024 * 1024 + 1) + b'\n' + APPLE_ROOT
        if hashlib.sha256(pem).hexdigest() == CA_SHA256:
            return pem
    except (OSError, ValueError):
        pass
    return None


# Sent over stdin, not a command line. Managed WSL runs commands as root;
# neither probing nor updating the worker's private file needs that privilege.
_COMMON = b'''import hashlib, json, os, socket, ssl, stat, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

target = Path(sys.argv[1])
if sys.platform == 'linux' and os.geteuid() == 0:
    import pwd
    account = pwd.getpwnam('qrip')
    if not account.pw_uid or not account.pw_gid:
        sys.exit(1)
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)

def probe(ctx, host):
    try:
        with socket.create_connection((host, 443), timeout=3) as sock:
            with ctx.wrap_socket(sock, server_hostname=host):
                return 'ok', None
    except ssl.SSLCertVerificationError as exc:
        return 'certificate', getattr(exc, 'verify_code', None)
    except ssl.SSLError:
        return 'tls', None
    except socket.gaierror:
        return 'dns', None
    except (socket.timeout, TimeoutError):
        return 'timeout', None
    except OSError:
        return 'connection', None

def compare(ctx):
    names = ('idmsa', 'gsa')
    with ThreadPoolExecutor(max_workers=2) as pool:
        pairs = list(pool.map(lambda key: probe(ctx, key + '.apple.com'), names))
    result = dict(zip(names, (p[0] for p in pairs)))
    result['errors'] = {k: p[1] for k, p in zip(names, pairs) if p[0] == 'certificate'}
    return result
'''

GUEST_SCRIPT = _COMMON + b'''
result = {}
try:
    if target.resolve() != target or not target.parent.is_dir():
        raise ValueError()
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024:
        raise ValueError()
    pem = target.read_bytes()
    result['ca'] = hashlib.sha256(pem).hexdigest()
    result.update(compare(ssl.create_default_context(cadata=pem.decode('ascii'))))
except FileNotFoundError:
    result['ca'] = 'missing'
except (ValueError, OSError, RuntimeError):
    pass
result['clock'] = int(time.time())
print(json.dumps(result))
'''

# Re-open every directory without following links. Only publish to the same
# directory, with the original file still present and identical (or missing).
_UPDATE = b'''
import secrets

def existing(folder):
    try:
        fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except FileNotFoundError:
        return 'missing'
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_size > 1024 * 1024):
            return None
        return hashlib.sha256(stream.read(1024 * 1024 + 1)).hexdigest()

def install(response):
    if hashlib.sha256(PEM).hexdigest() != DIGEST or abs(time.time() - CLOCK) > 300:
        return False
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    folder = os.open('/', flags)
    try:
        for part in target.parent.parts[1:]:
            child = os.open(part, flags, dir_fd=folder)
            os.close(folder)
            folder = child
        if os.fstat(folder).st_uid != os.geteuid() or existing(folder) != EXPECTED:
            return False
        result = compare(ssl.create_default_context(cadata=PEM.decode('ascii')))
        if result['idmsa'] != 'ok' or result['gsa'] != 'ok':
            response['rejected'] = 'certificate' if 'certificate' in (result['idmsa'], result['gsa']) else 'transport'
            return False
        tmp = '.qrip-ca-' + secrets.token_hex(16)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(PEM)
                stream.flush()
                os.fchmod(fd, 0o644)
                os.fsync(fd)
            if existing(folder) != EXPECTED or abs(time.time() - CLOCK) > 300:
                return False
            if EXPECTED == 'missing':
                os.link(tmp, target.name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            else:
                os.replace(tmp, target.name, src_dir_fd=folder, dst_dir_fd=folder)
            return True
        finally:
            try:
                os.unlink(tmp, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        os.close(folder)

response = {'updated': False}
try:
    response['updated'] = install(response)
except (ValueError, OSError, RuntimeError):
    pass
print(json.dumps(response))
'''


def update_script(pem, expected, *, windows=False):
    # Both values are chosen by the backend, never taken from request JSON.
    digest = WINDOWS_CA_SHA256 if windows else CA_SHA256
    header = f'PEM = {pem!r}\nDIGEST = {digest!r}\nEXPECTED = {expected!r}\nCLOCK = {int(time.time())}\n'
    return header.encode('ascii') + _COMMON + _UPDATE
