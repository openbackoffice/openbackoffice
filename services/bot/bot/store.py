"""The bot's own state: which messenger account holds which token.

One SQLite file in the state directory, which lies inside the instance's
directory, so the instance's backup carries it (encrypted, like everything in a
snapshot). The tokens in it are the users' read credentials: the file is 600,
and the directory 700, set by the process itself (umask) on first start.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import Optional


@dataclass
class Binding:
    messenger: str
    account_id: str
    chat_id: str
    token: str
    user_name: str
    last_reminder: str = ""  # ISO date of the last reminder round for this account


class Store:
    def __init__(self, path: str):
        new = not os.path.exists(path)
        self.db = sqlite3.connect(path)
        if new:
            os.chmod(path, 0o600)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS bindings (messenger TEXT, account_id TEXT, chat_id TEXT, "
            "token TEXT, user_name TEXT, last_reminder TEXT DEFAULT '', "
            "PRIMARY KEY (messenger, account_id))"
        )
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self.db.commit()

    def get(self, messenger: str, account_id: str) -> Optional[Binding]:
        row = self.db.execute(
            "SELECT messenger, account_id, chat_id, token, user_name, last_reminder FROM bindings "
            "WHERE messenger = ? AND account_id = ?", (messenger, account_id)).fetchone()
        return Binding(*row) if row else None

    def put(self, b: Binding) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO bindings VALUES (?, ?, ?, ?, ?, ?)",
            (b.messenger, b.account_id, b.chat_id, b.token, b.user_name, b.last_reminder))
        self.db.commit()

    def drop(self, messenger: str, account_id: str) -> None:
        self.db.execute("DELETE FROM bindings WHERE messenger = ? AND account_id = ?", (messenger, account_id))
        self.db.commit()

    def all(self, messenger: str) -> list[Binding]:
        rows = self.db.execute(
            "SELECT messenger, account_id, chat_id, token, user_name, last_reminder FROM bindings "
            "WHERE messenger = ?", (messenger,)).fetchall()
        return [Binding(*r) for r in rows]

    def meta_get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
        self.db.commit()
