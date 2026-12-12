"""server.py — เว็บเซิร์ฟเวอร์ (ใช้ไลบรารีมาตรฐานของ Python อย่างเดียว ไม่ต้องติดตั้งอะไรเพิ่ม)

วิธีรัน:
    python3 server.py                 # ใช้ API-Football ถ้ามีตัวแปร API_FOOTBALL_KEY ไม่งั้นใช้โหมดเดโม
    python3 server.py --demo          # บังคับโหมดเดโม (ข้อมูลสุ่ม ไม่ใช่ข้อมูลจริง)
    python3 server.py --port 8080 --host 0.0.0.0
"""
import argparse
import json
import mimetypes
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from analysis import analyze
from cache import Cache
from providers import ApiFootballProvider, DemoProvider, FootballDataCsvProvider, ProviderError

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

PROVIDER = None
AVAIL = None  # ตัวดึงข้อมูลผู้เล่นขาด (FPL) หรือ None ถ้าปิดใช้งาน


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (STATIC / rel).resolve()
        if STATIC not in target.parents and target != STATIC / "index.html":
            return self._json({"error": "not found"}, 404)
        if not target.is_file():
            return self._json({"error": "not found"}, 404)
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text/") else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/api/status":
                return self._json({"provider": PROVIDER.name, "demo": PROVIDER.name == "demo"})

            if url.path == "/api/refresh":
                getattr(PROVIDER, "refresh", lambda: None)()
                return self._json({"ok": True})

            if url.path == "/api/fixtures":
                day = q.get("date", "")
                if not DATE_RE.match(day):
                    return self._json({"error": "รูปแบบวันที่ต้องเป็น YYYY-MM-DD"}, 400)
                return self._json({"date": day, "fixtures": PROVIDER.fixtures(day)})

            if url.path == "/api/analysis":
                try:
                    home = {"id": int(q["home"]), "name": q.get("home_name", "เจ้าบ้าน")}
                    away = {"id": int(q["away"]), "name": q.get("away_name", "ทีมเยือน")}
                except (KeyError, ValueError):
                    return self._json({"error": "ต้องระบุ home และ away เป็นตัวเลข"}, 400)
                fid = int(q["fixture"]) if q.get("fixture", "").isdigit() else None
                lid = int(q["league"]) if q.get("league", "").isdigit() else None
                return self._json(analyze(PROVIDER, home, away, fid, q.get("kickoff"), AVAIL, league_id=lid))

            return self._static(url.path)
        except ProviderError as e:
            return self._json({"error": str(e)}, 502)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"เกิดข้อผิดพลาดภายใน: {e}"}, 500)

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))


def main():
    global PROVIDER
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--source", choices=["csv", "api", "demo"], default="csv",
                    help="csv = football-data.co.uk (ฟรี ไม่ใช้ key, ค่าเริ่มต้น) | "
                         "api = API-Football (ต้องมี API_FOOTBALL_KEY) | demo = ข้อมูลตัวอย่าง")
    ap.add_argument("--demo", action="store_true", help="เหมือน --source demo")
    ap.add_argument("--no-fpl", action="store_true", help="ปิดการดึงข้อมูลผู้เล่นขาดจาก FPL")
    args = ap.parse_args()
    source = "demo" if args.demo else args.source

    if source == "demo":
        PROVIDER = DemoProvider()
        print("โหมดเดโม: ข้อมูลเป็นตัวอย่างที่สุ่มขึ้น ไม่ใช่ข้อมูลจริง")
    elif source == "api":
        key = os.environ.get("API_FOOTBALL_KEY", "").strip()
        if not key:
            raise SystemExit("ต้องตั้งค่า API_FOOTBALL_KEY ก่อนใช้ --source api")
        PROVIDER = ApiFootballProvider(key, Cache(str(ROOT / "cache.sqlite3")))
        print("ใช้ข้อมูลจริงจาก API-Football")
    else:
        PROVIDER = FootballDataCsvProvider(Cache(str(ROOT / "cache.sqlite3")))
        print("ใช้ข้อมูลจริงจาก football-data.co.uk (พรีเมียร์ลีก)")

    global AVAIL
    if source != "demo" and not args.no_fpl:
        from availability import FplAvailability
        AVAIL = FplAvailability(Cache(str(ROOT / "cache.sqlite3")))
        print("ผู้เล่นบาดเจ็บ/โดนแบน: ใช้ข้อมูลจาก Fantasy Premier League API")

    print(f"เปิดที่ http://{args.host}:{args.port}")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
