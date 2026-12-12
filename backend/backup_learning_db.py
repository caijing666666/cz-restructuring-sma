from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path


SOURCES = {
    "learning": Path(os.environ.get("LEARNING_DB_PATH", "/var/lib/restructuring-agent/learning.db")),
    "research": Path(os.environ.get("RESEARCH_DB_PATH", "/var/lib/restructuring-agent/research.db")),
}
BACKUP_DIR = Path(os.environ.get("LEARNING_BACKUP_DIR", "/var/backups/restructuring-agent"))


def main() -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    targets = []
    for label, source_path in SOURCES.items():
        if not source_path.exists():
            continue
        target = BACKUP_DIR / f"{label}-{timestamp}.db"
        with sqlite3.connect(source_path) as source, sqlite3.connect(target) as backup:
            source.backup(backup)
        targets.append(target)
    if not targets:
        raise SystemExit("no learning or research database found")
    cutoff = datetime.now() - timedelta(days=30)
    for label in SOURCES:
        for path in BACKUP_DIR.glob(f"{label}-*.db"):
            if datetime.fromtimestamp(path.stat().st_mtime) < cutoff:
                path.unlink()
    print("\n".join(str(path) for path in targets))


if __name__ == "__main__":
    main()
