"""Back up Trabot's SQLite databases, check the copies, and upload them off the server.

Uses SQLite's online backup, so Trabot keeps running. Secrets are not included.
Set BACKUP_UPLOAD_URL (an Oracle Object Storage write-only link) in /etc/trabot/ops.env.
"""
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.getenv("TRABOT_DATA_DIR", "/var/lib/trabot"))
DEST = Path(os.getenv("TRABOT_BACKUP_DIR", "/var/backups/trabot"))
KEEP_DAYS = 14


def copy_database(source: Path, target: Path) -> None:
    src = sqlite3.connect(source, timeout=30)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        # A single self-contained file is easier to restore than one with a WAL beside it.
        dst.execute("PRAGMA journal_mode=DELETE")
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"{source.name} failed its integrity check: {result}")
    finally:
        dst.close()
        src.close()


def upload(archive: Path, base_url: str) -> None:
    if not base_url.startswith("https://") or not base_url.endswith("/o/"):
        raise RuntimeError("BACKUP_UPLOAD_URL must start with https:// and end with /o/")
    request = urllib.request.Request(
        base_url + archive.name, data=archive.read_bytes(), method="PUT",
        headers={"Content-Type": "application/gzip"})
    # HTTP errors raise; the URL is a secret, so never print it.
    with urllib.request.urlopen(request, timeout=120):
        pass


def main() -> int:
    databases = sorted(DATA.glob("*.db"))
    if not databases:
        print("No databases found; nothing to back up.", file=sys.stderr)
        return 1
    DEST.mkdir(parents=True, exist_ok=True)
    DEST.chmod(0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = DEST / f"trabot-{stamp}.tar.gz"
    with tempfile.TemporaryDirectory(dir=DEST) as tmp:
        partial = Path(tmp) / archive.name
        with tarfile.open(partial, "w:gz") as tar:
            for db in databases:
                copy = Path(tmp) / db.name
                copy_database(db, copy)
                tar.add(copy, arcname=db.name)
        partial.chmod(0o600)
        partial.rename(archive)
    print(f"Saved {archive} ({', '.join(d.name for d in databases)})")

    url = os.getenv("BACKUP_UPLOAD_URL", "").strip()
    if url:
        try:
            upload(archive, url)
        except Exception as exc:
            print(f"Upload failed: {type(exc).__name__} {getattr(exc, 'code', '')}", file=sys.stderr)
            return 1
        print("Uploaded to Object Storage.")
    else:
        print("BACKUP_UPLOAD_URL is not set, so this backup exists only on this server.")

    (DEST / "last-success").write_text(stamp)
    cutoff = time.time() - KEEP_DAYS * 86400
    for old in DEST.glob("trabot-*.tar.gz"):
        if old != archive and old.stat().st_mtime < cutoff:
            old.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
