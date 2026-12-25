"""Local Telegram activity. Each operation owns a short-lived SQLite connection."""

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from countries import country_for


def search_country(question: str) -> str:
    """Count only one identifiable country per search, including detailed questions."""
    direct = country_for(question)
    if direct:
        return direct
    words = re.findall(r"[\w\u064b-\u065f-]+", question)
    found = set()
    i = 0
    while i < len(words):
        for size in range(min(4, len(words) - i), 0, -1):
            name = " ".join(words[i:i + size])
            code = country_for(name)
            if not code and name.startswith(("و", "ب")):
                code = country_for(name[1:])
            if code:
                found.add(code)
                if len(found) > 1:
                    return ""
                break
        i += size
    return found.pop() if found else ""


class Database:
    def __init__(self, path: Path = Path(__file__).with_name("bot.db")):
        self.path = path
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                    username TEXT, last_seen INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS searches (
                    update_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
                    searched_at INTEGER NOT NULL, question TEXT NOT NULL, country TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS recent_users ON users(last_seen);
                CREATE INDEX IF NOT EXISTS recent_searches ON searches(searched_at);
                CREATE INDEX IF NOT EXISTS countries ON searches(country);
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=2)

    def record(self, user_id: int, name: str, username: str | None, timestamp: int,
               update_id: int, question: str | None = None) -> None:
        country = search_country(question) if question else ""
        with closing(self.connect()) as db, db:
            db.execute("""
                INSERT INTO users(user_id, name, username, last_seen) VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,
                    username=excluded.username, last_seen=excluded.last_seen
                WHERE excluded.last_seen >= users.last_seen
            """, (user_id, name, username, timestamp))
            if question:
                db.execute("""
                    INSERT INTO searches(update_id, user_id, searched_at, question, country)
                    VALUES (?, ?, ?, ?, ?) ON CONFLICT(update_id) DO NOTHING
                """, (update_id, user_id, timestamp, question, country))

    def counts(self, midnight: int):
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM searches),
                       (SELECT count(*) FROM users WHERE last_seen >= ?),
                       (SELECT count(*) FROM searches WHERE searched_at >= ?)
            """, (midnight, midnight)).fetchone()

    def users(self, limit: int, offset: int):
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT user_id, name, username, last_seen FROM users
                ORDER BY last_seen DESC, user_id DESC LIMIT ? OFFSET ?
            """, (limit, offset)).fetchall()

    def searches(self, limit: int, offset: int, since: int = 0):
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT user_id, name, username, searched_at, question
                FROM searches JOIN users USING(user_id) WHERE searched_at >= ?
                ORDER BY searched_at DESC, update_id DESC LIMIT ? OFFSET ?
            """, (since, limit, offset)).fetchall()

    def top(self):
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT country, count(*) AS total FROM searches WHERE country != ''
                GROUP BY country ORDER BY total DESC, country LIMIT 10
            """).fetchall()
