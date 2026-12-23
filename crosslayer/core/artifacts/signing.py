"""Sign a bundle with an SSH key, and check who signed one.

The signature covers ``manifest.json``, which holds the hash of every other file,
so it covers the whole bundle. OpenSSH does the cryptography (``ssh-keygen -Y``,
version 8.2 or later), with the keys people and CI systems already have; trusted
keys are listed in an ``allowed_signers`` file, as Git uses for commits.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from crosslayer.core.artifacts.bundle import MANIFEST, SIGNATURE, verify_bundle
from crosslayer.core.errors import ConfigError

NAMESPACE = "crosslayer-bundle"
"""Part of what is signed, so a signature made for something else (a commit, a file) is not valid here."""


def _ssh_keygen(*args: str, data: bytes) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(["ssh-keygen", "-Y", *args], input=data, capture_output=True, timeout=60)
    except FileNotFoundError as exc:
        raise ConfigError("signatures need `ssh-keygen` (OpenSSH 8.2 or later) on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ConfigError("ssh-keygen did not finish; a key with a passphrase must be loaded in ssh-agent") from exc


def _reason(done: subprocess.CompletedProcess[bytes]) -> str:
    lines = (done.stderr + done.stdout).decode("utf-8", "replace").strip().splitlines()
    return lines[-1].strip() if lines else f"ssh-keygen exit code {done.returncode}"


def sign_bundle(bundle: Path, key: Path) -> Path:
    """Write ``manifest.json.sig``. A bundle that does not match its manifest is refused."""
    if problems := verify_bundle(bundle):
        raise ConfigError("bundle does not match its manifest, refusing to sign: " + "; ".join(problems[:5]), location=str(bundle))
    if not key.is_file():
        raise ConfigError("key file not found", location=str(key))
    done = _ssh_keygen("sign", "-f", str(key), "-n", NAMESPACE, data=(bundle / MANIFEST).read_bytes())
    if done.returncode or b"BEGIN SSH SIGNATURE" not in done.stdout:
        raise ConfigError(f"cannot sign: {_reason(done)}", location=str(key))
    target = bundle / SIGNATURE
    target.write_bytes(done.stdout.replace(b"\r\n", b"\n"))
    return target


def signer_of(bundle: Path, signers: Path) -> tuple[str | None, str]:
    """Who of ``signers`` signed the bundle's manifest, or None and why not. Does not check the other files."""
    if not signers.is_file():
        raise ConfigError("file of allowed signers not found", location=str(signers))
    signature = bundle / SIGNATURE
    if not signature.is_file():
        return None, "not signed"
    found = _ssh_keygen("find-principals", "-s", str(signature), "-f", str(signers), data=b"")
    names = found.stdout.decode("utf-8", "replace").split("\n")[0].strip()
    if found.returncode or not names:
        return None, "signed with a key that is not allowed"
    identity = names.split(",")[0]
    done = _ssh_keygen("verify", "-f", str(signers), "-I", identity, "-n", NAMESPACE, "-s", str(signature),
                       data=(bundle / MANIFEST).read_bytes())
    return (identity, "") if done.returncode == 0 else (None, f"the signature is not valid: {_reason(done)}")
