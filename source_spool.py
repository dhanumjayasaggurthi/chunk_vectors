"""Private, byte-budgeted temporary source spool for remote intake.

Only this namespace may be reclaimed. Per-download locks protect active
spawned readers if the coordinator dies. No S3 writes or source deletion.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
import errno
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time

from source_intake import SourceError, classify_s3_error, parse_s3_uri, version_metadata

LOG = logging.getLogger(__name__)
NAME = re.compile(r"download-[a-z0-9_]+")
FILES = {".lease", "source.pdf", "source.docx", "source.part"}


def _lock(path, *, shared=False, blocking=False, create=False):
    import fcntl
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe spool lock")
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) |
                    (0 if blocking else fcntl.LOCK_NB))
        return fd
    except BaseException:
        os.close(fd)
        raise


def _safe_dir(path, parent):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_dev != parent.stat().st_dev
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError("Unsafe spool directory")


def _size(folder):
    size = 0
    for path in folder.iterdir():
        info = path.lstat()
        if (path.name not in FILES or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or info.st_dev != folder.stat().st_dev):
            raise ValueError("Unsafe spool member")
        if path.name != ".lease":
            size += info.st_size
    return size


def _remove(folder, root):
    _safe_dir(folder, root)
    size = _size(folder)
    # The root is a dedicated private directory; refuse unknown members.
    for path in folder.iterdir():
        if path.name != ".lease":
            path.unlink()
    (folder / ".lease").unlink(missing_ok=True)
    folder.rmdir()
    return size


@contextmanager
def source_reader(row):
    """A spawned worker must acquire this lease before opening remote bytes."""
    if not row.get("download_dir"):
        yield
        return
    folder = Path(row["download_dir"])
    fd = _lock(folder / ".lease", shared=True, blocking=True)
    try:
        if not Path(row["local_path"]).is_file():
            raise SourceError("SOURCE_TEMPORARY_FILE_MISSING")
        yield
    finally:
        os.close(fd)


class DownloadSpool:
    def __init__(self, settings, *, floor, excluded=()):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
            raise RuntimeError("Remote spool requires POSIX fd-safe locks")
        parent = Path(settings["temp_dir"])
        if parent.is_symlink():
            raise ValueError("S3.temp_dir must not be a symlink")
        parent = parent.resolve(strict=True)
        if not parent.is_dir() or parent == parent.parent:
            raise ValueError("Invalid S3.temp_dir")
        for other in excluded:
            if other is None:
                continue
            other = Path(other).resolve(strict=True)
            if parent == other or parent in other.parents or other in parent.parents:
                raise ValueError("Download spool must be disjoint from evidence, receipts and source")
        self.root = parent / ".unified-ingestion-downloads-v1"
        self.root.mkdir(mode=0o700, exist_ok=True)
        _safe_dir(self.root, parent)
        self.limit = settings["temp_max_bytes"]
        self.chunk = settings["download_chunk_bytes"]
        self.attempts=settings.get("download_attempts",3)
        self.backoff=settings.get("download_backoff_seconds",1)
        self.running=0
        self.peak_running=0
        self.floor = floor
        self.guard = threading.RLock()
        self.reservations = {}
        self.orphan_bytes = 0
        self.reclaimed = 0
        self.downloaded = 0
        self.download_seconds = 0.0
        self.cleanup_success = 0
        self.cleanup_failed = 0
        self.peak = 0
        self.fd = None

    def __enter__(self):
        self.fd = _lock(self.root / ".coordinator", create=True)
        try:
            self.reconcile()
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise
        return self

    def __exit__(self, typ, value, tb):
        errors=[]
        try:
            for folder in list(self.reservations):
                try:
                    self.release({"download_dir": str(folder)})
                except (OSError,ValueError) as exc:
                    errors.append(exc)
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
        if errors and typ is None:
            raise errors[0]

    def reconcile(self):
        """Recover only known private download directories with no live reader."""
        self.orphan_bytes = 0
        for folder in self.root.iterdir():
            if folder.name == ".coordinator" or folder in self.reservations:
                continue
            if not NAME.fullmatch(folder.name):
                raise ValueError("Unknown spool entry; operator review required")
            _safe_dir(folder, self.root)
            try:
                fd = _lock(folder / ".lease", create=True)
            except BlockingIOError:
                self.orphan_bytes += _size(folder)
                continue
            try:
                self.reclaimed += _remove(folder, self.root)
                self.cleanup_success += 1
            finally:
                os.close(fd)

    def reserve(self, size):
        if size > self.limit:
            raise SourceError("SOURCE_EXCEEDS_TEMP_BYTE_BUDGET")
        with self.guard:
            if self.orphan_bytes:
                self.reconcile()
            used = sum(self.reservations.values()) + self.orphan_bytes
            # The free-space check includes future writes by reserved workers.
            if used + size > self.limit or shutil.disk_usage(self.root).free < self.floor + used + size:
                return None
            folder = Path(tempfile.mkdtemp(prefix="download-", dir=self.root))
            fd = _lock(folder / ".lease", create=True)
            os.close(fd)
            self.reservations[folder] = size
            self.peak = max(self.peak, used + size)
            return folder

    def release(self, row):
        if not row.get("download_dir"):
            return
        folder = Path(row["download_dir"])
        with self.guard:
            if folder.parent != self.root or folder not in self.reservations:
                return
            if not folder.exists() and not folder.is_symlink():
                del self.reservations[folder]
                self.cleanup_success += 1
                return
            try:
                fd = _lock(folder / ".lease")
                try:
                    reclaimed = _remove(folder, self.root)
                finally:
                    os.close(fd)
                self.reclaimed += reclaimed
                self.cleanup_success += 1
                del self.reservations[folder]
            except (OSError, ValueError):
                self.cleanup_failed += 1
                LOG.error("temporary source cleanup failed; capacity remains reserved")
                raise

    def download(self, row, folder, client):
        """Read a conditional object response, stream hash and enforce reservation."""
        bucket, key = parse_s3_uri(row["path"])
        version = row["source_version"]
        expected = version["size"]
        path = folder / ("source." + row["format"])
        partial = folder / "source.part"
        params = {"Bucket": bucket, "Key": key, "IfMatch": version["etag"]}
        if version.get("version_id") not in (None, "", "null"):
            params["VersionId"] = version["version_id"]
        started = time.monotonic()
        fd = _lock(folder / ".lease", shared=True, blocking=True)
        with self.guard:
            self.running+=1
            self.peak_running=max(self.peak_running,self.running)
        try:
            # SDK retries handle request errors. A broken streaming body must
            # restart the entire conditional GET; never append uncertain bytes.
            for attempt in range(self.attempts):
                count = 0
                digest = hashlib.sha256()
                try:
                    response = client.get_object(**params)
                    with closing(response["Body"]) as body:
                        observed = version_metadata(response)
                        for field in ("etag", "size", "last_modified"):
                            if observed[field] != version[field]:
                                raise SourceError("SOURCE_VERSION_CHANGED")
                        if version.get("version_id") and observed.get("version_id") != version["version_id"]:
                            raise SourceError("SOURCE_VERSION_CHANGED")
                        with partial.open("xb") as out:
                            while True:
                                block = body.read(self.chunk)
                                if not block:
                                    break
                                count += len(block)
                                if count > expected:
                                    raise SourceError("SOURCE_VERSION_CHANGED")
                                out.write(block)
                                digest.update(block)
                            if count != expected:
                                raise SourceError("SOURCE_TRANSIENT")
                            out.flush()
                            # Temporary downloads need not survive a crash.
                        os.replace(partial, path)
                    with self.guard:
                        self.downloaded += count
                        self.download_seconds += time.monotonic() - started
                    return {**row, "local_path": str(path), "download_dir": str(folder),
                            "source_version": observed, "source_sha256": digest.hexdigest()}
                except Exception as exc:
                    partial.unlink(missing_ok=True)
                    if isinstance(exc,OSError) and exc.errno in (errno.ENOSPC,errno.EDQUOT):
                        raise SourceError("SOURCE_TEMP_STORAGE_PRESSURE") from exc
                    error = exc if isinstance(exc, SourceError) else classify_s3_error(exc)
                    if error.code != "SOURCE_TRANSIENT" or attempt+1 == self.attempts:
                        raise error from exc
                    time.sleep(min(60,self.backoff*2 ** attempt))
        finally:
            with self.guard:
                self.running-=1
            os.close(fd)

    def report(self):
        with self.guard:
            return {"downloaded_bytes": self.downloaded,
                    "download_seconds": round(self.download_seconds, 3),
                    "reclaimed_bytes": self.reclaimed,
                    "cleanup_successes": self.cleanup_success,
                    "cleanup_failures": self.cleanup_failed,
                    "reserved_bytes": sum(self.reservations.values()),
                    "orphan_active_bytes": self.orphan_bytes,
                    "peak_reserved_bytes": self.peak,
                    "peak_concurrent_downloads":self.peak_running,
                    "temp_max_bytes": self.limit,
                    "free_bytes": shutil.disk_usage(self.root).free}
