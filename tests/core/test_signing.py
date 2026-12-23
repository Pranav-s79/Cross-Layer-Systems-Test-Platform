"""Signed bundles: only an allowed key's signature over exactly this manifest counts."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.bundle import MANIFEST, SIGNATURE

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH")
EXPERIMENT = Path(__file__).resolve().parents[2] / "experiments" / "reference" / "baseline.yaml"


@pytest.fixture(scope="module")
def made(tmp_path_factory) -> Path:
    """A bundle, two keys, and a file that allows only the first."""
    root = tmp_path_factory.mktemp("signing")
    main(["run", str(EXPERIMENT), "--out", str(root / "runs"), "--quiet"])
    for name in ("ci", "mallory"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(root / name)], check=True, stdin=subprocess.DEVNULL)
    (root / "allowed").write_text(f"ci@example.com {(root / 'ci.pub').read_text()}", encoding="utf-8")
    return root


@pytest.fixture
def bundle(made, tmp_path) -> Path:
    source = next((made / "runs").iterdir())
    return Path(shutil.copytree(source, tmp_path / source.name))


def problems(capsys, *args: object) -> tuple[int, list[str]]:
    capsys.readouterr()
    code = main(["verify", *map(str, args), "--json"])
    return code, json.loads(capsys.readouterr().out)["problems"]


def test_a_signed_bundle_verifies_also_as_an_archive(made, bundle, capsys, tmp_path):
    assert main(["sign", str(bundle), "--key", str(made / "ci")]) == 0
    assert problems(capsys, bundle, "--signers", made / "allowed") == (0, [])
    assert problems(capsys, bundle) == (0, [])  # the signature is no unexpected file
    assert main(["export", str(bundle), "--out", str(tmp_path / "b.zip")]) == 0
    assert problems(capsys, tmp_path / "b.zip", "--signers", made / "allowed") == (0, [])


def test_what_is_not_signed_by_an_allowed_key_fails(made, bundle, capsys):
    assert problems(capsys, bundle, "--signers", made / "allowed") == (1, ["not signed"])
    main(["sign", str(bundle), "--key", str(made / "mallory")])
    assert problems(capsys, bundle, "--signers", made / "allowed") == (1, ["signed with a key that is not allowed"])


def test_a_signature_does_not_survive_a_changed_verdict(made, bundle, capsys):
    main(["sign", str(bundle), "--key", str(made / "ci")])
    manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    (bundle / MANIFEST).write_text(json.dumps({**manifest, "verdict": "fail"}), encoding="utf-8")
    code, [problem] = problems(capsys, bundle, "--signers", made / "allowed")
    assert code == 1 and problem.startswith("the signature is not valid")


def test_a_signature_made_for_another_purpose_is_not_valid(made, bundle, capsys):
    done = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(made / "ci"), "-n", "git"], input=(bundle / MANIFEST).read_bytes(),
                          capture_output=True, check=True)
    (bundle / SIGNATURE).write_bytes(done.stdout)
    assert problems(capsys, bundle, "--signers", made / "allowed")[0] == 1


def test_a_changed_bundle_is_not_signed(made, bundle, capsys):
    (bundle / "report.md").write_text("all good", encoding="utf-8")
    assert main(["sign", str(bundle), "--key", str(made / "ci")]) == 4
    assert "refusing to sign" in capsys.readouterr().err and not (bundle / SIGNATURE).exists()


def test_missing_files_are_config_errors(made, bundle, capsys):
    assert main(["sign", str(bundle), "--key", "no-such-key"]) == 4
    assert main(["verify", str(bundle), "--signers", "no-such-file"]) == 4
    assert main(["sign", str(made / "allowed"), "--key", str(made / "ci")]) == 4
