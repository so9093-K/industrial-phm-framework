import io
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from industrial_phm import _archive
from industrial_phm.commands.phm import _checkout_revision

REPO = Path(__file__).resolve().parents[2]
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def test_source_without_git_uses_the_archived_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_archive, "REVISION", COMMIT)

    assert _checkout_revision() == COMMIT


def test_source_without_git_or_archived_commit_has_no_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_archive, "REVISION", "$Format:%H$")

    assert _checkout_revision() is None


def test_git_archive_writes_the_archived_commit() -> None:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        pytest.skip("needs a Git checkout")
    head = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    archive = subprocess.run(
        ["git", "-C", str(REPO), "archive", "HEAD", "src/industrial_phm/_archive.py"],
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        member = tar.extractfile("src/industrial_phm/_archive.py")
        assert member is not None
        assert f'REVISION = "{head}"' in member.read().decode()
