"""providers.py — แหล่งข้อมูลสถิติฟุตบอล

มี 2 ตัว:
  * ApiFootballProvider : ดึงจาก API-Football (api-sports.io) ต้องมี API key
  * DemoProvider        : สร้างข้อมูลตัวอย่างแบบสุ่มคงที่ ใช้ทดสอบหน้าเว็บโดยไม่ต้องมี key

ทั้งสองคืนข้อมูลในรูปแบบเดียวกัน (normalized):

  fixture = {id, date(ISO), status, league_id, league, country,
             home:{id,name}, away:{id,name}, hg, ag}
  match   = fixture + stats = {"home": {...}, "away": {...}} หรือ None
  stats   = {shots_on, shots, corners, yellow, possession, xg}  (ค่าที่ไม่มี = None)
"""
import csv
import io
import json
import math
import random
import re
import time
import zlib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_cls
from datetime import datetime, timedelta, timezone

STAT_KEYS = ("shots_on", "shots", "corners", "yellow", "possession", "xg")
FINISHED = "FT-AET-PEN"


class ProviderError(Exception):
    pass


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().rstrip("%"))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# API-Football
# --------------------------------------------------------------------------
class ApiFootballProvider:
    name = "api-football"
    BASE = "https://v3.football.api-sports.io"
    STAT_MAP = {
        "Shots on Goal": "shots_on",
        "Total Shots": "shots",
        "Corner Kicks": "corners",
        "Yellow Cards": "yellow",
        "Ball Possession": "possession",
        "expected_goals": "xg",
    }

    def __init__(self, api_key, cache):
        self.key = api_key
        self.cache = cache

    # ---- HTTP + แคช ------------------------------------------------------
    def _get(self, path, params, ttl):
        query = urllib.parse.urlencode(sorted(params.items()))
        url = f"{self.BASE}{path}?{query}"
        ckey = "af:" + url
        cached = self.cache.get(ckey)
        if cached is not None:
            return cached
        req = urllib.request.Request(url, headers={"x-apisports-key": self.key})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            raise ProviderError(f"API ตอบกลับ HTTP {e.code}")
        except urllib.error.URLError as e:
            raise ProviderError(f"เชื่อมต่อ API ไม่ได้: {e.reason}")
        errors = data.get("errors")
        if errors:  # API-Football ส่ง errors เป็น list ว่าง หรือ dict เมื่อมีปัญหา
            msg = "; ".join(errors.values()) if isinstance(errors, dict) else str(errors)
            raise ProviderError(f"API แจ้งข้อผิดพลาด: {msg}")
        self.cache.set(ckey, data["response"], ttl)
        return data["response"]

    @staticmethod
    def _norm(f):
        return {
            "id": f["fixture"]["id"],
            "date": f["fixture"]["date"],
            "status": f["fixture"]["status"]["short"],
            "league_id": f["league"]["id"],
            "league": f["league"]["name"],
            "country": f["league"].get("country"),
            "home": {"id": f["teams"]["home"]["id"], "name": f["teams"]["home"]["name"]},
            "away": {"id": f["teams"]["away"]["id"], "name": f["teams"]["away"]["name"]},
            "hg": f["goals"]["home"],
            "ag": f["goals"]["away"],
        }

    def _stats(self, fixture):
        """สถิติรายนัด (นัดจบแล้ว เก็บแคชถาวร) ถ้าดึงไม่ได้คืน None"""
        try:
            resp = self._get("/fixtures/statistics", {"fixture": fixture["id"]}, None)
        except ProviderError:
            return None
        out = {}
        for block in resp:
            side = "home" if block["team"]["id"] == fixture["home"]["id"] else "away"
            d = {k: None for k in STAT_KEYS}
            for s in block.get("statistics", []):
                key = self.STAT_MAP.get(s["type"])
                if key:
                    d[key] = _num(s["value"])
            out[side] = d
        return out if len(out) == 2 else None

    def _with_stats(self, fixtures):
        with ThreadPoolExecutor(max_workers=4) as ex:
            stats = list(ex.map(self._stats, fixtures))
        for f, s in zip(fixtures, stats):
            f["stats"] = s
        return fixtures

    # ---- ฟังก์ชันที่เว็บเรียกใช้ ---------------------------------------------
    def fixtures(self, day):
        resp = self._get(
            "/fixtures", {"date": day, "timezone": "Asia/Bangkok"}, ttl=30 * 60
        )
        return sorted((self._norm(f) for f in resp), key=lambda x: x["date"])

    def recent(self, team_id, n=5):
        # แผนฟรีใช้พารามิเตอร์ "last" ไม่ได้ จึงดึงตามช่วงวันที่แล้วเลือก n นัดล่าสุดเอง
        today = date_cls.today()
        start = today - timedelta(days=120)

        def season_of(d):  # ซีซันเริ่มราวเดือนส.ค. ใช้ปีที่เริ่มซีซัน (ก.ค.–ธ.ค. = ปีนั้น, ม.ค.–มิ.ย. = ปีก่อน)
            return d.year if d.month >= 7 else d.year - 1

        resp, seen = [], set()
        for season in sorted({season_of(start), season_of(today)}):
            part = self._get(
                "/fixtures",
                {
                    "team": team_id,
                    "season": season,
                    "from": start.isoformat(),
                    "to": today.isoformat(),
                    "status": FINISHED,
                    "timezone": "Asia/Bangkok",
                },
                ttl=3 * 3600,
            )
            for f in part:
                if f["fixture"]["id"] not in seen:
                    seen.add(f["fixture"]["id"])
                    resp.append(f)
        fx = sorted((self._norm(f) for f in resp), key=lambda x: x["date"], reverse=True)
        return self._with_stats(fx[:n])

    PREFERRED_BOOKS = (8, 1, 11)  # Bet365, 10Bet, 1xBet ตามลำดับ ถ้าไม่มีใช้รายแรกที่มีครบ

    @staticmethod
    def _parse_book(book):
        ah, ou = {}, {}
        for bet in book.get("bets", []):
            if bet.get("id") == 4:  # Asian Handicap: "Home -0.5" / "Away +0.5"
                for v in bet["values"]:
                    m = re.match(r"^(Home|Away)\s*([+-]?\d+(?:\.\d+)?)$", str(v["value"]).strip())
                    o = _num(v["odd"])
                    if not m or o is None:
                        continue
                    side, x = m.group(1).lower(), float(m.group(2))
                    line = x if side == "home" else -x  # แปลงเป็นมุมเจ้าบ้านเสมอ
                    ah.setdefault(line, {})[side] = o
            elif bet.get("id") == 5:  # Goals Over/Under: "Over 2.5" / "Under 2.5"
                for v in bet["values"]:
                    m = re.match(r"^(Over|Under)\s*(\d+(?:\.\d+)?)$", str(v["value"]).strip())
                    o = _num(v["odd"])
                    if not m or o is None:
                        continue
                    ou.setdefault(float(m.group(2)), {})[m.group(1).lower()] = o
        return (
            [{"line": k, "home": v.get("home"), "away": v.get("away")} for k, v in sorted(ah.items())],
            [{"line": k, "over": v.get("over"), "under": v.get("under")} for k, v in sorted(ou.items())],
        )

    def odds(self, fixture_id):
        """อัตราต่อรองก่อนเกม (AH + สูง/ต่ำ) จากเจ้ามือ 1 ราย; คืน None ถ้าไม่มีหรือดึงไม่ได้"""
        try:
            resp = self._get("/odds", {"fixture": fixture_id}, ttl=1800)
        except ProviderError:
            return None
        if not resp:
            return None
        books = resp[0].get("bookmakers", [])
        books = sorted(books, key=lambda b: (self.PREFERRED_BOOKS.index(b["id"])
                                              if b["id"] in self.PREFERRED_BOOKS else 99))
        for b in books:
            ah, ou = self._parse_book(b)
            if ah and ou:
                return {"bookmaker": b.get("name"), "ah": ah, "ou": ou}
        return None

    def injuries(self, fixture_id):
        """ผู้เล่นที่ขาด/สงสัยว่าจะขาดในนัดนี้ (บาดเจ็บ โดนแบน) จาก API-Football"""
        try:
            resp = self._get("/injuries", {"fixture": fixture_id}, ttl=3600)
        except ProviderError:
            return None  # None = ดึงไม่ได้ (ต่างจาก [] = ไม่มีใครขาด)
        return [
            {
                "team_id": r["team"]["id"],
                "player": r["player"]["name"],
                "type": r["player"].get("type"),
                "reason": r["player"].get("reason"),
            }
            for r in resp
        ]

    def h2h(self, a, b, days=730):
        today = date_cls.today()
        resp = self._get(
            "/fixtures/headtohead",
            {
                "h2h": f"{a}-{b}",
                "from": (today - timedelta(days=days)).isoformat(),
                "to": today.isoformat(),
                "status": FINISHED,
            },
            ttl=12 * 3600,
        )
        fx = sorted((self._norm(f) for f in resp), key=lambda x: x["date"], reverse=True)
        return self._with_stats(fx)


# --------------------------------------------------------------------------
# football-data.co.uk (ไฟล์ CSV ฟรี ไม่ต้องใช้ key) — พรีเมียร์ลีกเท่านั้น
#   * ผลการแข่งขัน + สถิติ (ยิง ยิงเข้ากรอบ เตะมุม ใบเหลือง) 3 ซีซันล่าสุด
#   * โปรแกรม + ราคา (AH, สูง/ต่ำ 2.5) จาก fixtures.csv
#   * ไม่มี xG, ครองบอล, ผู้เล่นบาดเจ็บ
#   * ไฟล์ผลอัปเดตไม่ทันทีหลังเกม จึงมี freshness() บอกวันที่ข้อมูลล่าสุด
# --------------------------------------------------------------------------
class FootballDataCsvProvider:
    name = "football-data.co.uk"
    BASE = "https://www.football-data.co.uk"
    BANGKOK = timezone(timedelta(hours=7))
    LEAGUES = {
        "E0": (39, "Premier League", "England"),
        "SP1": (140, "La Liga", "Spain"),
        "I1": (135, "Serie A", "Italy"),
        "D1": (78, "Bundesliga", "Germany"),
        "F1": (61, "Ligue 1", "France"),
    }
    LID_TO_DIV = {v[0]: k for k, v in LEAGUES.items()}

    LIVE_REVALIDATE = 300  # วินาที: ไฟล์ซีซันปัจจุบัน/ตารางแข่ง ถามเซิร์ฟเวอร์ว่ามีของใหม่ไหมทุก 5 นาที

    def __init__(self, cache):
        self.cache = cache
        self._force_after = 0.0  # refresh() ตั้งค่านี้เพื่อบังคับให้ถามเซิร์ฟเวอร์อีกครั้งทันที
        self._mem = {}  # in-memory cache: div -> (ts, matches)
        self._team_div = {}  # team_id -> div

    def refresh(self):
        """ให้การโหลดครั้งถัดไปถามเซิร์ฟเวอร์ใหม่ทุกไฟล์ (ใช้กับปุ่ม 'อัปเดตข้อมูล')"""
        self._force_after = time.time()
        self._mem.clear()

    # ---- ดาวน์โหลด + แคช (ถามแบบมีเงื่อนไข ETag / Last-Modified) -------------------
    def _entry(self, url, revalidate):
        """คืน (entry, ใหม่พอจะใช้ได้เลยไหม)"""
        e = self.cache.get("csv:" + url)
        if not isinstance(e, dict) or "text" not in e:
            return None, False
        fresh = e["checked"] > self._force_after and time.time() - e["checked"] < revalidate
        return e, fresh

    def _download(self, url, revalidate):
        entry, fresh = self._entry(url, revalidate)
        if fresh:
            return entry["text"]
        headers = {"User-Agent": "Mozilla/5.0 (football-analyzer, personal use)"}
        if entry and entry.get("etag"):
            headers["If-None-Match"] = entry["etag"]
        if entry and entry.get("lm"):
            headers["If-Modified-Since"] = entry["lm"]
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                new = {
                    "text": r.read().decode("utf-8-sig", errors="replace"),
                    "etag": r.headers.get("ETag"), "lm": r.headers.get("Last-Modified"),
                    "checked": time.time(),
                }
        except urllib.error.HTTPError as e:
            if e.code == 304 and entry:  # ไม่มีของใหม่ ใช้ไฟล์เดิม แค่บันทึกว่าเพิ่งเช็ก
                entry["checked"] = time.time()
                self.cache.set("csv:" + url, entry)
                return entry["text"]
            if entry:
                return entry["text"]  # ถ้าเซิร์ฟเวอร์ขัดข้อง ใช้ไฟล์เก่าที่มีดีกว่าล้มทั้งหน้า
            raise ProviderError(f"โหลดไฟล์ CSV ไม่ได้ (HTTP {e.code}): {url}")
        except urllib.error.URLError as e:
            if entry:
                return entry["text"]
            raise ProviderError(f"เชื่อมต่อ football-data.co.uk ไม่ได้: {e.reason}")
        self.cache.set("csv:" + url, new)
        return new["text"]

    def source_updated(self):
        """เวลาที่เซิร์ฟเวอร์ระบุว่าไฟล์ซีซันปัจจุบันถูกแก้ล่าสุด (Last-Modified) หรือ None"""
        today = datetime.now(self.BANGKOK).date()
        s = today.year if today.month >= 7 else today.year - 1
        e = self.cache.get(f"csv:{self.BASE}/mmz4281/{s % 100:02d}{(s + 1) % 100:02d}/E0.csv")
        return e.get("lm") if isinstance(e, dict) else None

    # ---- แปลงแถว CSV ---------------------------------------------------------
    @staticmethod
    def _tid(name, div="E0"):
        key = name if div == "E0" else f"{div}:{name}"
        return zlib.crc32(key.encode("utf-8")) & 0x7FFFFFFF

    def _when(self, d, t):
        dd, mm, yy = d.strip().split("/")
        yy = int(yy)
        yy += 2000 if yy < 100 else 0
        hh, mi = ((t or "").strip() or "00:00").split(":")[:2]
        naive = datetime(yy, int(mm), int(dd), int(hh), int(mi))
        try:
            from zoneinfo import ZoneInfo
            aware = naive.replace(tzinfo=ZoneInfo("Europe/London"))
        except Exception:  # noqa: BLE001  (บางเครื่อง Windows ไม่มีฐานข้อมูลเขตเวลา)
            aware = naive.replace(tzinfo=timezone.utc)
        return aware.astimezone(self.BANGKOK)

    def _match(self, r, finished, div="E0"):
        home, away = (r.get("HomeTeam") or "").strip(), (r.get("AwayTeam") or "").strip()
        if not home or not away or not (r.get("Date") or "").strip():
            return None
        try:
            when = self._when(r["Date"], r.get("Time"))
        except (ValueError, KeyError):
            return None
        lid, lname, country = self.LEAGUES.get(div, (39, "Premier League", "England"))
        hid, aid = self._tid(home, div), self._tid(away, div)
        self._team_div[hid] = div
        self._team_div[aid] = div
        m = {
            "id": zlib.crc32(f"{div}|{r['Date'].strip()}|{home}|{away}".encode("utf-8")) & 0x7FFFFFFF,
            "date": when.isoformat(),
            "status": "FT" if finished else "NS",
            "league_id": lid, "league": lname, "country": country,
            "home": {"id": hid, "name": home},
            "away": {"id": aid, "name": away},
            "hg": None, "ag": None,
        }
        if finished:
            hg, ag = _num(r.get("FTHG")), _num(r.get("FTAG"))
            if hg is None or ag is None:
                return None
            m["hg"], m["ag"] = int(hg), int(ag)

            def side(p):
                return {
                    "shots_on": _num(r.get(f"{p}ST")), "shots": _num(r.get(f"{p}S")),
                    "corners": _num(r.get(f"{p}C")), "yellow": _num(r.get(f"{p}Y")),
                    "possession": None, "xg": None,
                }
            h, a = side("H"), side("A")
            has = any(v is not None for v in (*h.values(), *a.values()))
            m["stats"] = {"home": h, "away": a} if has else None
        return m

    @staticmethod
    def _odds_from_row(r):
        ah, ou, ah_src, ou_src = [], [], None, None
        for tag, label, line_col in (("Avg", "ค่าเฉลี่ยตลาด", "AHh"), ("B365", "Bet365", "B365AH")):
            if not ah:
                L, h, a = _num(r.get(line_col)), _num(r.get(f"{tag}AHH")), _num(r.get(f"{tag}AHA"))
                if None not in (L, h, a):
                    ah, ah_src = [{"line": L, "home": h, "away": a}], label
            if not ou:
                o, u = _num(r.get(f"{tag}>2.5")), _num(r.get(f"{tag}<2.5"))
                if None not in (o, u):
                    ou, ou_src = [{"line": 2.5, "over": o, "under": u}], label
        if not ah and not ou:
            return None
        return {"bookmaker": " / ".join(sorted({s for s in (ah_src, ou_src) if s})), "ah": ah, "ou": ou}

    # ---- ข้อมูลผลการแข่งขัน --------------------------------------------------
    def _results_div(self, div="E0"):
        cached = self._mem.get(div)
        if cached and cached[0] > self._force_after and time.time() - cached[0] < self.LIVE_REVALIDATE:
            return cached[1]
        today = datetime.now(self.BANGKOK).date()
        cur = today.year if today.month >= 7 else today.year - 1
        out, last_err = [], None
        for i, s in enumerate((cur, cur - 1, cur - 2)):
            code = f"{s % 100:02d}{(s + 1) % 100:02d}"
            try:
                text = self._download(f"{self.BASE}/mmz4281/{code}/{div}.csv",
                                      self.LIVE_REVALIDATE if i == 0 else 7 * 24 * 3600)
            except ProviderError as e:
                last_err = e  # ต้นซีซันไฟล์ใหม่อาจยังไม่มี ข้ามไปได้
                continue
            for r in csv.DictReader(io.StringIO(text)):
                m = self._match(r, finished=True, div=div)
                if m:
                    out.append(m)
        if not out:
            raise last_err or ProviderError(f"ไม่พบข้อมูลผลการแข่งขัน ({div})")
        self._mem[div] = (time.time(), out)
        return out

    def _results(self):
        return self._results_div("E0")

    def _div_of_team(self, team_id):
        if team_id in self._team_div:
            return self._team_div[team_id]
        for div in self.LEAGUES:
            try:
                self._results_div(div)
            except ProviderError:
                continue
            if team_id in self._team_div:
                return self._team_div[team_id]
        return "E0"

    def freshness(self):
        """วันที่ของนัดล่าสุดที่มีในไฟล์ (YYYY-MM-DD)"""
        return max(m["date"] for m in self._results_div("E0"))[:10]

    def league_avg(self, league_id=None):
        """ค่าเฉลี่ยประตู (เจ้าบ้าน, ทีมเยือน) ของลีกนั้นจาก 3 ซีซันล่าสุด"""
        div = self.LID_TO_DIV.get(league_id, "E0")
        try:
            ms = self._results_div(div)
        except ProviderError:
            return None
        if not ms:
            return None
        return (sum(m["hg"] for m in ms) / len(ms), sum(m["ag"] for m in ms) / len(ms))

    def standings(self, league_id=None):
        """ตารางคะแนนซีซันปัจจุบัน {team_id: {rank, played, pts, gd}}"""
        div = self.LID_TO_DIV.get(league_id, "E0")
        today = datetime.now(self.BANGKOK).date()
        cur = today.year if today.month >= 7 else today.year - 1
        code = f"{cur % 100:02d}{(cur + 1) % 100:02d}"
        try:
            text = self._download(f"{self.BASE}/mmz4281/{code}/{div}.csv", self.LIVE_REVALIDATE)
        except ProviderError:
            return {}
        tbl = {}
        for r in csv.DictReader(io.StringIO(text)):
            m = self._match(r, finished=True, div=div)
            if not m:
                continue
            hg, ag = m["hg"], m["ag"]
            for tid, gf, ga in ((m["home"]["id"], hg, ag), (m["away"]["id"], ag, hg)):
                st = tbl.setdefault(tid, {"played": 0, "pts": 0, "gd": 0, "gf": 0})
                st["played"] += 1
                st["gf"] += gf
                st["gd"] += gf - ga
                st["pts"] += 3 if gf > ga else 1 if gf == ga else 0
        ordered = sorted(tbl.items(), key=lambda kv: (kv[1]["pts"], kv[1]["gd"], kv[1]["gf"]), reverse=True)
        return {tid: {**st, "rank": i + 1} for i, (tid, st) in enumerate(ordered)}

    def recent(self, team_id, n=5):
        div = self._div_of_team(team_id)
        ms = [m for m in self._results_div(div) if team_id in (m["home"]["id"], m["away"]["id"])]
        return sorted(ms, key=lambda x: x["date"], reverse=True)[:n]

    def h2h(self, a, b, days=730):
        div = self._div_of_team(a)
        cutoff = (datetime.now(self.BANGKOK) - timedelta(days=days)).isoformat()
        ms = [m for m in self._results_div(div)
              if {m["home"]["id"], m["away"]["id"]} == {a, b} and m["date"] >= cutoff]
        return sorted(ms, key=lambda x: x["date"], reverse=True)

    # ---- โปรแกรม + ราคา ------------------------------------------------------
    def _fixture_rows(self):
        text = self._download(f"{self.BASE}/fixtures.csv", self.LIVE_REVALIDATE)
        out = []
        for r in csv.DictReader(io.StringIO(text)):
            div = (r.get("Div") or "").strip()
            if div not in self.LEAGUES:
                continue
            # ไฟล์ fixtures มีคอลัมน์สกอร์ (FTHG/FTAG) เมื่อแมตช์จบแล้ว จึงถือว่าเป็นนัดที่จบ
            finished = _num(r.get("FTHG")) is not None and _num(r.get("FTAG")) is not None
            m = self._match(r, finished=finished, div=div)
            if m:
                out.append((m, self._odds_from_row(r)))
        return out

    def fixtures(self, day):
        rows = {}
        for m, o in self._fixture_rows():
            if m["date"][:10] == day:
                m = dict(m)
                m["has_odds"] = bool(o)  # มีอัตราต่อรองจริงของแมตช์นี้หรือไม่
                rows[self._key(m)] = m
        # นัดที่จบแล้วมีสกอร์อยู่ในไฟล์ผลการแข่งขันของแต่ละลีก จึงเติมเข้ามา (ถ้าซ้ำกับนัดที่ยังไม่แข่ง ให้ใช้ตัวที่มีสกอร์)
        for div in self.LEAGUES:
            try:
                results = self._results_div(div)
            except ProviderError:
                continue
            for m in results:
                if m["date"][:10] == day and m["hg"] is not None:
                    m = dict(m)
                    m["has_odds"] = False
                    rows[self._key(m)] = m
        return sorted(rows.values(), key=lambda x: x["date"])

    @staticmethod
    def _key(m):
        return (m["date"][:10], m["home"]["name"], m["away"]["name"])


    def odds(self, fixture_id):
        for m, o in self._fixture_rows():
            if m["id"] == fixture_id:
                return o
        return None

    def injuries(self, fixture_id):
        return None  # แหล่งข้อมูลนี้ไม่มีข้อมูลผู้เล่นบาดเจ็บ


# --------------------------------------------------------------------------
# Demo (ข้อมูลสุ่มคงที่ — ไม่ใช่ข้อมูลจริง)
# --------------------------------------------------------------------------
def _poisson(rng, lam):
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


class DemoProvider:
    name = "demo"
    TEAMS = {
        1: "Bangkok Lions", 2: "Chiang Mai Eagles", 3: "Phuket Sharks", 4: "Korat Bulls",
        5: "Pattaya Storm", 6: "Ayutthaya Kings", 7: "Hat Yai Tigers", 8: "Rayong Falcons",
        9: "Nan River FC", 10: "Surin Elephants", 11: "Krabi Waves", 12: "Udon Phoenix",
        13: "Lampang Wolves", 14: "Trang Rhinos", 15: "Samui United", 16: "Hua Hin Rovers",
    }
    LEAGUES = {1: ("Demo League A", "Thailand"), 2: ("Demo League B", "Thailand")}

    @staticmethod
    def _rating(tid):
        r = random.Random(tid * 7919)
        return r.uniform(0.8, 1.9), r.uniform(0.7, 1.6)  # attack, defence-weakness

    def _team(self, tid):
        return {"id": tid, "name": self.TEAMS[tid]}

    def _match(self, rng, mid, when, home, away, league_id=1):
        ha, hd = self._rating(home)
        aa, ad = self._rating(away)
        lam_h, lam_a = ha * ad * 1.1, aa * hd * 0.9
        hg, ag = _poisson(rng, lam_h), _poisson(rng, lam_a)

        def side(lam, goals, poss):
            shots = max(goals, int(round(lam * 6 + rng.gauss(0, 2))))
            return {
                "shots_on": float(max(goals, min(shots, int(round(shots * rng.uniform(0.3, 0.5)))))),
                "shots": float(shots),
                "corners": float(max(0, int(round(lam * 2.6 + rng.gauss(2.5, 1.8))))),
                "yellow": float(max(0, int(round(rng.gauss(2.0, 1.2))))),
                "possession": poss,
                "xg": round(max(0.1, lam * rng.uniform(0.75, 1.25)), 2),
            }

        poss = max(30.0, min(70.0, round(50 + (lam_h - lam_a) * 6 + rng.gauss(0, 4))))
        name, country = self.LEAGUES[league_id]
        return {
            "id": mid, "date": when.isoformat(), "status": "FT",
            "league_id": league_id, "league": name, "country": country,
            "home": self._team(home), "away": self._team(away), "hg": hg, "ag": ag,
            "stats": {"home": side(lam_h, hg, poss), "away": side(lam_a, ag, 100 - poss)},
        }

    def fixtures(self, day):
        d = datetime.strptime(day, "%Y-%m-%d")
        rng = random.Random(int(d.strftime("%Y%m%d")))
        ids = list(self.TEAMS)
        rng.shuffle(ids)
        out = []
        for i in range(8):
            h, a = ids[2 * i], ids[2 * i + 1]
            kick = (d + timedelta(hours=15 + (i % 4) * 2, minutes=30 if i % 2 else 0))
            kick = kick.replace(tzinfo=timezone(timedelta(hours=7)))
            out.append({
                "id": 900000 + int(d.strftime("%m%d")) * 10 + i,
                "date": kick.isoformat(), "status": "NS",
                "league_id": 1 + (i % 2),
                "league": self.LEAGUES[1 + (i % 2)][0], "country": "Thailand",
                "home": self._team(h), "away": self._team(a), "hg": None, "ag": None,
            })
        return sorted(out, key=lambda x: x["date"])

    def recent(self, team_id, n=5):
        out = []
        for i in range(1, n + 1):
            rng = random.Random(team_id * 1000 + i)
            opp = rng.choice([t for t in self.TEAMS if t != team_id])
            home, away = (team_id, opp) if i % 2 else (opp, team_id)
            when = datetime.now(timezone.utc) - timedelta(days=4 + 7 * i)
            out.append(self._match(rng, team_id * 100 + i, when, home, away))
        return out

    def odds(self, fixture_id):
        # ราคาตัวอย่างที่สุ่มขึ้น ไม่ใช่ราคาจริง
        rng = random.Random(fixture_id * 31)
        lh, la = rng.uniform(1.0, 2.2), rng.uniform(0.8, 1.8)
        from model import score_matrix, settle  # นำเข้าตรงนี้เพื่อเลี่ยง circular
        m = score_matrix(lh, la)

        def price(q_fn, shift):
            w, _, l, _ = settle(m, q_fn, shift, 2.0)
            p = w / (w + l) if (w + l) else 0.5
            return round(max(1.05, 1 / (p * 1.05)), 2)

        ah = [{"line": L / 4, "home": price(lambda i, j: i - j, L / 4),
               "away": price(lambda i, j: j - i, -L / 4)} for L in range(-6, 7)]
        ou = [{"line": x / 4, "over": price(lambda i, j: i + j, -x / 4),
               "under": price(lambda i, j: -(i + j), x / 4)} for x in range(6, 15)]
        return {"bookmaker": "Demo Book", "ah": ah, "ou": ou}

    def injuries(self, fixture_id):
        # ข้อมูลตัวอย่างเท่านั้น (ชื่อสมมติ)
        rng = random.Random(fixture_id)
        ids = list(self.TEAMS)
        out = []
        for i in range(rng.randint(2, 5)):
            out.append({
                "team_id": rng.choice(ids),
                "player": f"Demo Player {rng.randint(1, 99)}",
                "type": rng.choice(["Missing Fixture", "Questionable"]),
                "reason": rng.choice(["Knee Injury", "Suspended", "Hamstring", "Illness"]),
            })
        return out

    def h2h(self, a, b, days=730):
        lo, hi = sorted((a, b))
        rng0 = random.Random(lo * 100 + hi)
        out = []
        for i in range(rng0.randint(2, 5)):
            rng = random.Random(lo * 10000 + hi * 100 + i)
            home, away = (a, b) if i % 2 == 0 else (b, a)
            when = datetime.now(timezone.utc) - timedelta(days=60 + i * rng0.randint(110, 150))
            if (datetime.now(timezone.utc) - when).days > days:
                break
            out.append(self._match(rng, 500000 + lo * 1000 + hi * 10 + i, when, home, away))
        return out
