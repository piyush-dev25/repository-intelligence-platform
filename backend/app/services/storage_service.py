from pathlib import Path
import shutil
import zipfile
import subprocess
import tempfile

import os
import stat

from fastapi import UploadFile

from app.core.config import REPO_STORAGE_DIR


# Git marks some files (like pack files) read-only. On Windows,
# shutil.rmtree can't delete read-only files by default and throws
# "Access is denied." This forces the file to be writable, then retries.
def _force_delete_readonly(func, path, exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


# Replaces a repo's files with the contents of an uploaded zip. The zip is
# saved outside the repo folder and checked first, so a broken upload leaves
# the existing files alone. The temporary folder is removed in every case.
def save_and_unzip_repository(repository_id: int, file: UploadFile) -> str:
    # Each repo gets its own folder, named after its id.
    repo_folder = Path(REPO_STORAGE_DIR) / str(repository_id)

    with tempfile.TemporaryDirectory() as temp_folder:
        zip_path = Path(temp_folder) / "repository.zip"
        with open(zip_path, "wb") as f:
            shutil.copyfileobj(file.file, f)

        with zipfile.ZipFile(zip_path, "r") as zip_ref:  # raises if it isn't a zip
            # Reads every file once; also raises for password-protected zips.
            damaged_file = zip_ref.testzip()
            if damaged_file is not None:
                raise zipfile.BadZipFile(f"The zip is damaged (first bad file: {damaged_file}).")

            # Start empty, or files missing from the new zip would stay.
            if repo_folder.exists():
                shutil.rmtree(repo_folder, onexc=_force_delete_readonly)
            repo_folder.mkdir(parents=True)
            zip_ref.extractall(repo_folder)

    # Convert to a plain string with forward slashes, so what's stored
    # in the database is consistent no matter which OS this runs on.
    return repo_folder.as_posix()

def clone_repository(repository_id: int, source_url: str) -> str:
    repo_folder = Path(REPO_STORAGE_DIR) / str(repository_id)

    # git requires an empty target folder - clean up any leftovers from
    # a previous failed attempt before cloning fresh, so retries work.
    if repo_folder.exists():
        shutil.rmtree(repo_folder, onexc=_force_delete_readonly)
    repo_folder.mkdir(parents=True)

    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", source_url, str(repo_folder)],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        error = (exc.stderr or exc.stdout or "Unknown git error").strip()
        raise RuntimeError(error)
    
    return repo_folder.as_posix()

# Deletes a repo's entire folder from disk, if it exists.
def delete_repository_files(repository_id: int) -> None:
    repo_folder = Path(REPO_STORAGE_DIR) / str(repository_id)

    if repo_folder.exists():
        shutil.rmtree(repo_folder, onexc=_force_delete_readonly)