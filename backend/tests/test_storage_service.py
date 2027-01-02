import io
import os
import stat
import tempfile
import zipfile
from types import SimpleNamespace

import pytest

from app.services import storage_service
from app.services.storage_service import save_and_unzip_repository


# Repos and temporary files both live in pytest's tmp_path. After every test,
# checks that no temporary file was left behind.
@pytest.fixture(autouse=True)
def repos(tmp_path, monkeypatch):
    repos = tmp_path / "repos"
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(storage_service, "REPO_STORAGE_DIR", str(repos))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    yield repos
    assert list(temp.iterdir()) == []


def make_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def upload(content: bytes, repository_id=1) -> str:
    return save_and_unzip_repository(repository_id, SimpleNamespace(file=io.BytesIO(content)))


# path -> content of everything in a repo's folder.
def files_of(repos, repository_id=1):
    folder = repos / str(repository_id)
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


def test_first_upload_unpacks_everything(repos):
    path = upload(make_zip({"app/main.py": "x = 1", "repository.zip": "a file that happens to have this name"}))

    assert path == (repos / "1").as_posix()
    assert files_of(repos) == {"app/main.py": "x = 1", "repository.zip": "a file that happens to have this name"}


def test_second_zip_leaves_no_old_files(repos):
    upload(make_zip({"old/gone.py": "old", "same.py": "old"}))
    upload(make_zip({"other.py": "other repo"}), repository_id=2)

    upload(make_zip({"same.py": "new", "added.py": "new"}))

    assert files_of(repos) == {"same.py": "new", "added.py": "new"}
    assert not (repos / "1" / "old").exists()
    assert files_of(repos, 2) == {"other.py": "other repo"}


def test_read_only_old_files_are_cleared_too(repos):
    upload(make_zip({"locked.py": "old"}))
    os.chmod(repos / "1" / "locked.py", stat.S_IREAD)

    upload(make_zip({"new.py": "new"}))
    assert files_of(repos) == {"new.py": "new"}


# A zip whose stored text was changed afterwards, so its checksum is wrong.
def damaged_zip():
    return make_zip({"good.py": "good", "bad.py": "ORIGINAL"}).replace(b"ORIGINAL", b"CHANGED!")


@pytest.mark.parametrize("content, message", [
    (b"this is not a zip", "not a zip"),
    (b"", "not a zip"),
    (make_zip({"a.py": "x" * 500})[:300], "not a zip"),  # upload was cut off
    (damaged_zip(), "damaged .*bad.py"),
])
def test_invalid_zip_keeps_the_old_files(repos, content, message):
    upload(make_zip({"old.py": "old"}))

    with pytest.raises(zipfile.BadZipFile, match=message):
        upload(content)
    assert files_of(repos) == {"old.py": "old"}


# The fixture then checks that the temporary zip is gone here as well.
def test_failed_unpacking_is_raised(monkeypatch):
    def disk_full(self, path):
        raise OSError("disk full")

    monkeypatch.setattr(zipfile.ZipFile, "extractall", disk_full)
    with pytest.raises(OSError, match="disk full"):
        upload(make_zip({"a.py": "1"}))
