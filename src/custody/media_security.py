"""Local encryption and pluggable malware scanning for pilot media."""
import os
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet

PREFIX = b"custody-fernet-v1:"


def media_cipher():
    configured = os.environ.get("CUSTODY_MEDIA_KEY")
    if configured:
        return Fernet(configured.encode("ascii"))
    root = Path(os.environ.get("CUSTODY_DATA_DIR", ".custody-data"))
    root.mkdir(parents=True, exist_ok=True)
    key = root / "media.key"
    if not key.exists():
        with NamedTemporaryFile(dir=root, delete=False) as temporary:
            temporary.write(Fernet.generate_key())
        staged = Path(temporary.name)
        try:
            try:
                os.link(staged, key)
            except FileExistsError:
                pass
        finally:
            staged.unlink()
    return Fernet(key.read_bytes())


def encrypt_media(content):
    return PREFIX + media_cipher().encrypt(bytes(content))


def decrypt_media(content):
    if content.startswith(PREFIX):
        return media_cipher().decrypt(content[len(PREFIX):])
    return content


class MalwareDetected(ValueError):
    pass


class ScannerUnavailable(RuntimeError):
    pass


def scan_media(content):
    executable = os.environ.get("CUSTODY_CLAMSCAN")
    if not executable:
        if os.environ.get("CUSTODY_REQUIRE_SCAN") == "1":
            raise ScannerUnavailable("Malware scanner is required.")
        return
    with NamedTemporaryFile(delete=False) as temporary:
        temporary.write(content)
        path = Path(temporary.name)
    try:
        try:
            result = subprocess.run(
                [executable, "--no-summary", str(path.resolve())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ScannerUnavailable("Malware scanner could not complete.") from error
        if result.returncode == 1:
            raise MalwareDetected("The upload was rejected by the malware scanner.")
        if result.returncode != 0:
            raise ScannerUnavailable("Malware scanner could not complete.")
    finally:
        path.unlink()
