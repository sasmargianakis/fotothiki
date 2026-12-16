"""What the storage sync needs on the phone: HTTPS, SFTP, file fingerprints and a safe place for a login.

Run from the app (MainActivity) after the image test. Each check returns a dict and never raises, so one
failure does not hide the others. Logins are never put in a result or a log.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import ssl
import time
import traceback
import urllib.request
from pathlib import Path


def _guard(fn, *args) -> dict:
    start = time.perf_counter()
    try:
        res = fn(*args)
        res["ok"] = res.get("ok", True)
    except Exception as exc:  # report, never crash the app
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-1500:]}
    res["ms"] = round((time.perf_counter() - start) * 1000.0, 1)
    return res


def https_check(url: str = "https://pypi.org/simple/rawpy/") -> dict:
    """A plain standard-library HTTPS request with certificate checking on, as an S3 or WebDAV client makes."""
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=20, context=ctx) as r:
        body = r.read()
    return {"status": r.status, "bytes": len(body), "tls": ssl.OPENSSL_VERSION,
            "verify_mode": str(ctx.verify_mode), "ca_file": ssl.get_default_verify_paths().cafile}


def https_bad_cert_check(url: str) -> dict:
    """The same request to a server with a self-signed certificate (run_on_device.sh starts one) must be refused."""
    try:
        urllib.request.urlopen(url, timeout=20, context=ssl.create_default_context()).read()
    except ssl.SSLCertVerificationError as exc:
        return {"ok": True, "refused": True, "reason": str(exc)[:200]}
    except urllib.error.URLError as exc:
        refused = isinstance(exc.reason, ssl.SSLCertVerificationError)
        return {"ok": refused, "refused": refused, "reason": str(exc.reason)[:200]}
    return {"ok": False, "refused": False}


def hash_check(path: str) -> dict:
    """Fingerprint a file as the sync would: SHA-256 and BLAKE2b, read in 1 MiB pieces."""
    res = {"bytes": os.path.getsize(path)}
    for name in ("sha256", "blake2b"):
        h = hashlib.new(name)
        start = time.perf_counter()
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        res[f"{name}_ms"] = round((time.perf_counter() - start) * 1000.0, 1)
        res[name] = h.hexdigest()[:16]
    data = Path(path).read_bytes()
    for name in ("sha256", "blake2b"):
        start = time.perf_counter()
        hashlib.new(name, data).digest()
        res[f"{name}_in_memory_ms"] = round((time.perf_counter() - start) * 1000.0, 1)
    return res


def _sftp_config(config_path: str) -> dict:
    return json.loads(Path(config_path).read_text())


def paramiko_check(config_path: str) -> dict:
    """Connect with paramiko, check the server's host key, upload, read back, compare, remove."""
    import paramiko

    cfg = _sftp_config(config_path)
    payload = os.urandom(4 << 20)
    with paramiko.Transport((cfg["host"], int(cfg["port"]))) as transport:
        transport.connect(username=cfg["user"], password=cfg["password"])
        key = transport.get_remote_server_key()
        seen = f"{key.get_name()} {key.get_base64()}"
        if seen not in cfg["host_keys"]:
            return {"ok": False, "error": "host key differs from the expected one"}
        sftp = paramiko.SFTPClient.from_transport(transport)
        remote = f"{cfg['dir']}/fotothiki-paramiko.bin"
        start = time.perf_counter()
        sftp.putfo(io.BytesIO(payload), remote + ".part")
        sftp.posix_rename(remote + ".part", remote)  # the write-then-rename the sync relies on
        up_ms = (time.perf_counter() - start) * 1000.0
        buf = io.BytesIO()
        start = time.perf_counter()
        sftp.getfo(remote, buf)
        down_ms = (time.perf_counter() - start) * 1000.0
        same = buf.getvalue() == payload
        sftp.remove(remote)
        listing = sftp.listdir(cfg["dir"])
    return {"ok": same, "paramiko": paramiko.__version__, "host_key_checked": True, "same_bytes": same,
            "upload_4MiB_ms": round(up_ms, 1), "download_4MiB_ms": round(down_ms, 1), "left_behind": listing}


def asyncssh_check(config_path: str) -> dict:
    """The same with asyncssh (pure Python over the `cryptography` package)."""
    import asyncio

    import asyncssh

    cfg = _sftp_config(config_path)
    payload = os.urandom(4 << 20)
    known = asyncssh.import_known_hosts("".join(f"[{cfg['host']}]:{cfg['port']} {k}\n" for k in cfg["host_keys"]))

    async def go() -> dict:
        async with asyncssh.connect(cfg["host"], port=int(cfg["port"]), username=cfg["user"],
                                    password=cfg["password"], known_hosts=known) as conn:
            async with conn.start_sftp_client() as sftp:
                remote = f"{cfg['dir']}/fotothiki-asyncssh.bin"
                async with sftp.open(remote + ".part", "wb") as f:
                    await f.write(payload)
                await sftp.posix_rename(remote + ".part", remote)
                async with sftp.open(remote, "rb") as f:
                    back = await f.read()
                await sftp.remove(remote)
                return {"ok": back == payload, "same_bytes": back == payload}

    res = asyncio.run(go())
    res["asyncssh"] = asyncssh.__version__
    res["host_key_checked"] = True
    return res


def keystore_check() -> dict:
    """Keep a secret the way an Android app should: an AES key that never leaves the Android Keystore
    encrypts the login, and only the encrypted bytes are written to the app's private files."""
    from java import jarray, jbyte, jclass

    KeyStore = jclass("java.security.KeyStore")
    KeyGenerator = jclass("javax.crypto.KeyGenerator")
    Builder = jclass("android.security.keystore.KeyGenParameterSpec$Builder")
    KP = jclass("android.security.keystore.KeyProperties")
    Cipher = jclass("javax.crypto.Cipher")
    GCMSpec = jclass("javax.crypto.spec.GCMParameterSpec")

    alias = "fotothiki-test-key"
    ks = KeyStore.getInstance("AndroidKeyStore")
    ks.load(None)
    if not ks.containsAlias(alias):
        gen = KeyGenerator.getInstance("AES", "AndroidKeyStore")
        spec = (Builder(alias, KP.PURPOSE_ENCRYPT | KP.PURPOSE_DECRYPT)
                .setBlockModes([KP.BLOCK_MODE_GCM]).setEncryptionPaddings([KP.ENCRYPTION_PADDING_NONE])
                .setKeySize(256).build())
        gen.init(spec)
        gen.generateKey()
    key = ks.getKey(alias, None)
    secret = os.urandom(24).hex().encode()

    enc = Cipher.getInstance("AES/GCM/NoPadding")
    enc.init(Cipher.ENCRYPT_MODE, key)
    iv = bytes(b & 0xFF for b in enc.getIV())
    sealed = bytes(b & 0xFF for b in enc.doFinal(jarray(jbyte)(secret)))

    dec = Cipher.getInstance("AES/GCM/NoPadding")
    dec.init(Cipher.DECRYPT_MODE, ks.getKey(alias, None), GCMSpec(128, jarray(jbyte)(iv)))
    back = bytes(b & 0xFF for b in dec.doFinal(jarray(jbyte)(sealed)))

    info = jclass("android.security.keystore.KeyInfo")
    factory = jclass("javax.crypto.SecretKeyFactory").getInstance(key.getAlgorithm(), "AndroidKeyStore")
    key_info = factory.getKeySpec(key, info)
    try:
        level = int(key_info.getSecurityLevel())  # API 31+: 1 trusted environment, 2 StrongBox, 0 software
    except Exception:
        level = None
    return {"ok": back == secret, "round_trip": back == secret, "key_in_secure_hardware": bool(key_info.isInsideSecureHardware()),
            "security_level": level, "sealed_bytes": len(sealed)}


def run(files_dir: str, raw_path: str) -> dict:
    cfg = str(Path(files_dir) / "sftp_test.json")
    res = {
        "https": _guard(https_check),
        "hash_25MB": _guard(hash_check, raw_path),
        "keystore": _guard(keystore_check),
    }
    if Path(cfg).exists():
        res["https_self_signed_refused"] = _guard(https_bad_cert_check, _sftp_config(cfg)["self_signed_url"])
        res["sftp_paramiko"] = _guard(paramiko_check, cfg)
        res["sftp_asyncssh"] = _guard(asyncssh_check, cfg)
    else:
        res["sftp"] = {"ok": False, "error": "no sftp_test.json pushed; SFTP not tested"}
    (Path(files_dir) / "device_results.json").write_text(json.dumps(res, indent=2))
    return res
