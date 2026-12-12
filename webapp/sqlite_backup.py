"""Create a consistent SQLite backup while the caller holds a reserved write lock."""
from contextlib import closing
import os
import sqlite3
from uuid import uuid4


def backup_before_migration(path, change):
    backup = path.with_name(f"{path.stem}.before-{change}.{uuid4().hex}.sqlite")
    temporary = backup.with_suffix(".partial")
    try:
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(temporary)) as target:
            source.backup(target)
        os.replace(temporary, backup)
    finally:
        temporary.unlink(missing_ok=True)
