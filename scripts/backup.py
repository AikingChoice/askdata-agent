#!/usr/bin/env python
"""打包 data/ 目录做备份，保留最近 N 份。

用法：python scripts/backup.py --keep 7
"""

from __future__ import annotations

import argparse
import tarfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
BACKUP_DIR = DATA_DIR / "backups"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", type=int, default=7)
    args = parser.parse_args()

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"askdata-data-{stamp}.tar.gz"
    with tarfile.open(target, "w:gz") as archive:
        for path in sorted(DATA_DIR.glob("*")):
            if path.name == "backups":
                continue
            archive.add(path, arcname=f"data/{path.name}")
    print(f"backup written: {target}")

    archives = sorted(BACKUP_DIR.glob("askdata-data-*.tar.gz"))
    for old in archives[: max(0, len(archives) - args.keep)]:
        old.unlink()
        print(f"removed old backup: {old}")


if __name__ == "__main__":
    main()
