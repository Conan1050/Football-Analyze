"""cache.py — แคชผลลัพธ์ลง SQLite เพื่อประหยัดโควตา API

ข้อมูลของนัดที่จบแล้ว (เช่น สถิติรายนัด) จะไม่เปลี่ยนอีก จึงเก็บถาวรได้ (ttl=None)
"""
import json
import sqlite3
import threading
import time


class Cache:
    def __init__(self, path="cache.sqlite3"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS cache ("
                "k TEXT PRIMARY KEY, v TEXT NOT NULL, expires REAL)"
            )
            self._db.commit()

    def get(self, key):
        with self._lock:
            row = self._db.execute(
                "SELECT v, expires FROM cache WHERE k = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        value, expires = row
        if expires is not None and expires < time.time():
            return None
        return json.loads(value)

    def set(self, key, value, ttl=None):
        expires = None if ttl is None else time.time() + ttl
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO cache (k, v, expires) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), expires),
            )
            self._db.commit()
