"""availability.py — ผู้เล่นขาด/สงสัย และผลกระทบต่อประตูคาด (ระดับ 1)

แหล่งข้อมูล: Fantasy Premier League API (bootstrap-static) ไม่ต้องใช้ key
  * เป็น API ที่ไม่เป็นทางการ ไม่มีสัญญารับประกัน อาจเปลี่ยนโครงสร้างได้
  * สถานะบาดเจ็บ/โดนแบนอัปเดตช้ากว่าข่าวจริงเล็กน้อย
  * "chance_of_playing_*" ใช้กับสัปดาห์ (gameweek) ปัจจุบัน/ถัดไปเท่านั้น

ค่าคงที่ด้านล่างเป็น "ค่าประมาณแบบระมัดระวังที่ผู้เขียนตั้งเอง" ยังไม่ได้พิสูจน์ด้วยข้อมูลย้อนหลัง
ปรับได้ตามต้องการ
"""
import json
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from providers import ProviderError

URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
CACHE_TTL = 600  # วินาที

ATTACK_DAMPEN = 0.5      # ผู้เล่นที่ทำ 20% ของประตูทีมขาด -> ประตูคาดลด 10% (ที่เหลือมีตัวสำรองมาทดแทน)
ATTACK_CAP = 0.15        # ลดสูงสุดไม่เกิน 15%
DEF_PENALTY = {1: 0.04, 2: 0.025}  # ผู้รักษาประตู/กองหลังตัวจริงขาด -> คู่แข่งได้ประตูคาดเพิ่ม 4% / 2.5% ต่อคน
DEF_CAP = 0.10
OFF_WEEK_FACTOR = 0.5    # นัดที่ไม่ใช่สัปดาห์ถัดไปของ FPL สถานะอาจเปลี่ยน -> ลดน้ำหนักลงครึ่งหนึ่ง
STARTER_MIN_SHARE = 0.6  # ลงเล่นอย่างน้อย 60% ของนาทีสูงสุดในทีม = ตัวจริงประจำ
KEY_SHARE = 0.15         # สร้างประตู ≥ 15% ของทีม = ผู้เล่นหลัก

POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}

ALIASES = {
    "man utd": "man united", "manchester united": "man united",
    "manchester city": "man city",
    "spurs": "tottenham", "tottenham hotspur": "tottenham",
    "wolverhampton wanderers": "wolves", "wolverhampton": "wolves",
    "nottingham forest": "nottm forest", "nott'm forest": "nottm forest", "nottm forest": "nottm forest",
    "newcastle united": "newcastle", "newcastle utd": "newcastle",
    "brighton & hove albion": "brighton", "brighton and hove albion": "brighton",
    "west ham united": "west ham", "leeds united": "leeds", "leicester city": "leicester",
    "ipswich town": "ipswich", "afc bournemouth": "bournemouth", "sheffield utd": "sheffield united",
}


def norm_team(name):
    s = re.sub(r"[^a-z'& ]", "", str(name).lower().replace("’", "'")).strip()
    return ALIASES.get(s, s)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _dt(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


class FplAvailability:
    def __init__(self, cache, fetch=None):
        self.cache = cache
        self._fetch = fetch or self._http

    # ---- ดึงข้อมูล -----------------------------------------------------------
    def _http(self):
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (football-analyzer, personal use)"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = json.load(r)
        except urllib.error.HTTPError as e:
            raise ProviderError(f"FPL API ตอบกลับ HTTP {e.code}")
        except (urllib.error.URLError, json.JSONDecodeError) as e:
            raise ProviderError(f"ดึงข้อมูล FPL ไม่สำเร็จ: {getattr(e, 'reason', e)}")
        keep = ("id", "web_name", "team", "element_type", "status", "news", "minutes", "starts", "goals_scored", "assists",
                "expected_goals", "expected_assists", "chance_of_playing_this_round", "chance_of_playing_next_round")
        try:
            return {
                "teams": [{"id": t["id"], "name": t["name"]} for t in raw["teams"]],
                "events": [{k: e.get(k) for k in ("id", "deadline_time", "is_next", "is_current", "finished")}
                           for e in raw["events"]],
                "elements": [{k: e.get(k) for k in keep} for e in raw["elements"]],
            }
        except KeyError as e:
            raise ProviderError(f"โครงสร้างข้อมูล FPL เปลี่ยนไป (ไม่พบฟิลด์ {e})")

    def _data(self):
        d = self.cache.get("fpl:bootstrap")
        if d is None:
            d = self._fetch()
            self.cache.set("fpl:bootstrap", d, CACHE_TTL)
        return d

    def _element_summary(self, elem_id):
        ckey = f"fpl:es:{elem_id}"
        cached = self.cache.get(ckey)
        if cached is not None:
            return cached
        url = f"https://fantasy.premierleague.com/api/element-summary/{elem_id}/"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (football-analyzer, personal use)"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = json.load(r)
        except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
            return None
        hist = [
            {
                "fixture": h.get("fixture"),
                "opponent_team": h.get("opponent_team"),
                "was_home": h.get("was_home"),
                "kickoff_time": h.get("kickoff_time"),
                "minutes": h.get("minutes"),
                "xgc": _f(h.get("expected_goals_conceded")),
            }
            for h in raw.get("history", [])
        ]
        self.cache.set(ckey, hist, 3600)
        return hist

    def enrich_xg(self, matches):
        """เติมค่า xG/xGA รายนัดจาก FPL element-summary ของผู้รักษาประตู (ฟรี ไม่ต้องใช้ key)"""
        need = [m for m in matches if not (m.get("stats") or {}).get("home", {}).get("xg")]
        if not need:
            return
        d = self._data()
        teams = {norm_team(t["name"]): t["id"] for t in d["teams"]}

        # หา GK ที่มีนาทีลงเล่นสูงสุด 2 อันดับแรกของแต่ละทีมที่เกี่ยวข้อง (เผื่อมือ 1 ไม่ได้ลงบางนัด)
        gk_ids = {}
        for m in need:
            for side in ("home", "away"):
                tid = teams.get(norm_team(m[side]["name"]))
                if tid and tid not in gk_ids:
                    gks = sorted(
                        [e for e in d["elements"] if e["team"] == tid and e["element_type"] == 1 and _f(e.get("minutes")) > 0],
                        key=lambda e: _f(e.get("minutes")),
                        reverse=True,
                    )
                    gk_ids[tid] = [g["id"] for g in gks[:2]]

        all_gids = [(tid, gid) for tid, gids in gk_ids.items() for gid in gids]
        if not all_gids:
            return

        with ThreadPoolExecutor(max_workers=4) as ex:
            summaries = list(ex.map(lambda tg: self._element_summary(tg[1]), all_gids))

        # สร้างดัชนี (team_id, opp_id, was_home) -> list of (kickoff_dt, minutes, xgc)
        idx = {}
        for (tid, _), hist in zip(all_gids, summaries):
            if not hist:
                continue
            for h in hist:
                if _f(h.get("minutes")) < 80 or not h.get("kickoff_time"):
                    continue
                try:
                    dt = _dt(h["kickoff_time"])
                except ValueError:
                    continue
                idx.setdefault((tid, h["opponent_team"], bool(h["was_home"])), []).append((dt, _f(h["minutes"]), h["xgc"]))

        def find_xgc(tid, opp_id, was_home, match_dt):
            cands = idx.get((tid, opp_id, was_home), [])
            best = None
            for dt, mins, xgc in cands:
                if abs((match_dt - dt).total_seconds()) <= 36 * 3600:
                    if best is None or mins > best[0]:
                        best = (mins, xgc)
            return round(best[1], 2) if best else None

        for m in need:
            hid = teams.get(norm_team(m["home"]["name"]))
            aid = teams.get(norm_team(m["away"]["name"]))
            if not hid or not aid:
                continue
            try:
                mdt = _dt(m["date"])
                if mdt.tzinfo is None:
                    mdt = mdt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            home_xg = find_xgc(aid, hid, False, mdt)  # xG เจ้าบ้าน = xGC ของโกลทีมเยือน
            away_xg = find_xgc(hid, aid, True, mdt)   # xG ทีมเยือน = xGC ของโกลเจ้าบ้าน
            if home_xg is None and away_xg is None:
                continue
            st = m.get("stats") or {"home": {}, "away": {}}
            if home_xg is not None:
                st.setdefault("home", {})["xg"] = home_xg
            if away_xg is not None:
                st.setdefault("away", {})["xg"] = away_xg
            m["stats"] = st

    # ---- นัดนี้อยู่ในสัปดาห์ที่สถานะยังใช้ได้ไหม -----------------------------------
    @staticmethod
    def _gameweek(events, kickoff_iso):
        """คืน (ok, use_this_round, note)"""
        if not kickoff_iso:
            return True, False, None
        try:
            t = _dt(kickoff_iso)
            evs = sorted(((_dt(e["deadline_time"]), e) for e in events if e.get("deadline_time")), key=lambda x: x[0])
        except (ValueError, TypeError):
            return True, False, None
        gw = None
        for d, e in evs:
            if d <= t:
                gw = e
        if gw is None:
            return False, False, "ไม่พบสัปดาห์ FPL ของนัดนี้ จึงลดน้ำหนักข้อมูลผู้เล่นขาดลงครึ่งหนึ่ง"
        if gw.get("is_next"):
            return True, False, None
        if gw.get("is_current") and not gw.get("finished"):
            return True, True, None
        return False, False, ("นัดนี้ไม่อยู่ในสัปดาห์ถัดไปของ FPL สถานะบาดเจ็บอาจเปลี่ยนก่อนเกม "
                              "จึงลดน้ำหนักข้อมูลผู้เล่นขาดลงครึ่งหนึ่ง")

    @staticmethod
    def _miss_prob(e, use_this):
        c = e.get("chance_of_playing_this_round" if use_this else "chance_of_playing_next_round")
        if c is None and use_this:
            c = e.get("chance_of_playing_next_round")
        if c is not None:
            return max(0.0, min(1.0, 1 - _f(c) / 100))
        st = e.get("status")
        if st in ("i", "s"):
            return 1.0
        if st == "d":
            return 0.5
        return 0.0

    # ---- รายงานของ 1 ทีม ---------------------------------------------------------
    def _team(self, elements, team_id, scale, use_this):
        pl = [e for e in elements if e["team"] == team_id and e.get("status") not in ("u", "n")]
        val = {e["id"]: _f(e.get("expected_goals")) + _f(e.get("expected_assists")) for e in pl}
        if sum(val.values()) == 0:  # ไม่มี xG/xA ใช้ประตู+แอสซิสต์แทน
            val = {e["id"]: _f(e.get("goals_scored")) + _f(e.get("assists")) for e in pl}
        total = sum(val.values())
        max_min = max([_f(e.get("minutes")) for e in pl] or [0])

        players, att_loss, def_pen, key = [], 0.0, 0.0, False
        for e in pl:
            mp = self._miss_prob(e, use_this) * scale
            if mp <= 0:
                continue
            share = val[e["id"]] / total if total else 0.0
            starter = max_min > 0 and _f(e.get("minutes")) >= STARTER_MIN_SHARE * max_min
            if e["element_type"] != 1:
                att_loss += mp * share
            if starter:
                def_pen += mp * DEF_PENALTY.get(e["element_type"], 0.0)
            if mp >= 0.5 and (share >= KEY_SHARE or (starter and e["element_type"] == 1)):
                key = True
            notes = []
            if share >= 0.05:
                notes.append(f"สร้างประตูประมาณ {share * 100:.0f}% ของทีม")
            if starter:
                notes.append("ตัวจริงประจำ")
            players.append({
                "player": e["web_name"], "pos": POS.get(e["element_type"], "?"),
                "type": "Missing Fixture" if mp >= 0.75 else "Questionable",
                "reason": (e.get("news") or "").strip() or "ไม่ระบุสาเหตุ",
                "miss_prob": round(mp, 2), "share": round(share, 3), "starter": starter,
                "note": " · ".join(notes) or None,
                "_rank": mp * (share + (0.05 if starter else 0.0)),
            })
        players.sort(key=lambda p: p["_rank"], reverse=True)
        for p in players:
            del p["_rank"]
        return {
            "players": players[:8],
            "attack_mult": 1 - min(ATTACK_CAP, ATTACK_DAMPEN * att_loss),
            "def_mult": 1 + min(DEF_CAP, def_pen),   # ตัวคูณที่ใช้กับประตูคาดของ "คู่แข่ง"
            "key_absence": key,
        }

    def _predict_xi(self, elements, team_id, scale, use_this):
        """คาดการณ์ 11 ตัวจริง (1 GK + 10 outfield) พร้อมแผนการเล่นจากนาทีลงเล่นและโอกาสลงสนาม"""
        pl = [e for e in elements if e["team"] == team_id and e.get("status") not in ("u", "n")]
        if not pl:
            return None

        scored = []
        for e in pl:
            mp = self._miss_prob(e, use_this) * scale
            play_prob = max(0.0, 1.0 - mp)
            mins = _f(e.get("minutes"))
            starts = _f(e.get("starts"))
            # ใช้ starts ผสม minutes (ถ้าแคชเก่าไม่มี starts จะ fallback เป็น minutes อย่างเดียว)
            base_score = starts * 90.0 + mins if starts > 0 else mins
            rank = play_prob * (base_score + 1e-3 * (_f(e.get("expected_goals")) + _f(e.get("expected_assists"))))
            scored.append({
                "id": e["id"],
                "name": e["web_name"],
                "pos": POS.get(e["element_type"], "?"),
                "pos_id": e["element_type"],
                "minutes": int(mins),
                "play_prob": round(play_prob * 100),
                "doubtful": mp > 0,
                "goals": int(_f(e.get("goals_scored"))),
                "assists": int(_f(e.get("assists"))),
                "xgi": round(_f(e.get("expected_goals")) + _f(e.get("expected_assists")), 2),
                "_rank": rank,
                "_base": base_score,
                "_avail": play_prob,
            })

        # กรองคนที่แทบไม่มีโอกาสลง (เช่น เจ็บ/แบนชัดเจน < 25%) ออกก่อน ถ้าไม่พอค่อยดึงมาเติม
        fit = [p for p in scored if p["_avail"] >= 0.25]
        pool = fit if len(fit) >= 11 else scored

        gks = sorted([p for p in pool if p["pos_id"] == 1], key=lambda p: p["_rank"], reverse=True)
        if not gks:
            return None
        gk = gks[0]

        # เลือก 10 ผู้เล่นเอาต์ฟิลด์ โดยบังคับสัดส่วนตามตำแหน่งฟุตบอลจริง: 3<=DEF<=5, 2<=MID<=5, 1<=FWD<=3
        mins_req = {2: 3, 3: 2, 4: 1}
        max_lim = {2: 5, 3: 5, 4: 3}
        outfield = sorted([p for p in pool if p["pos_id"] in (2, 3, 4)], key=lambda p: p["_rank"], reverse=True)

        chosen = []
        counts = {2: 0, 3: 0, 4: 0}
        used = set()

        # ขั้นที่ 1: เติมขั้นต่ำของแต่ละตำแหน่งก่อน
        for pos_id, need in mins_req.items():
            for p in outfield:
                if p["pos_id"] == pos_id and counts[pos_id] < need:
                    chosen.append(p)
                    used.add(p["id"])
                    counts[pos_id] += 1

        # ขั้นที่ 2: เติมคนที่เหลือจากอันดับคะแนนสูงสุดภายใต้เพดานแต่ละตำแหน่ง
        for p in outfield:
            if len(chosen) >= 10:
                break
            if p["id"] in used:
                continue
            if counts[p["pos_id"]] < max_lim[p["pos_id"]]:
                chosen.append(p)
                used.add(p["id"])
                counts[p["pos_id"]] += 1

        # ถ้ายังไม่ครบ 10 (กรณีข้อมูลไม่พอ) เติมจากคนที่เหลือ
        if len(chosen) < 10:
            for p in outfield:
                if len(chosen) >= 10:
                    break
                if p["id"] not in used:
                    chosen.append(p)
                    used.add(p["id"])
                    counts[p["pos_id"]] += 1

        xi = [gk] + chosen
        # เทียบความแข็งแกร่งของชุดที่คาดว่าจะลง (ถ่วงด้วยโอกาสลง) กับชุด 11 ตัวจริงในอุดมคติ
        ideal_gk = max((p["_base"] for p in scored if p["pos_id"] == 1), default=0.0)
        ideal_out = sorted((p["_base"] for p in scored if p["pos_id"] in (2, 3, 4)), reverse=True)[:10]
        ideal_total = ideal_gk + sum(ideal_out)
        pred_total = sum(p["_base"] * p["_avail"] for p in xi)
        strength = round(min(100.0, 100.0 * pred_total / ideal_total)) if ideal_total > 0 else 100

        bench = [p for p in outfield if p["id"] not in used and p["_avail"] >= 0.5][:4]
        for p in xi + bench:
            p.pop("_rank", None)
            p.pop("_base", None)
            p.pop("_avail", None)

        formation = f"{counts[2]}-{counts[3]}-{counts[4]}"
        return {
            "formation": formation,
            "strength": strength,
            "players": xi,
            "bench": bench,
        }

    def report(self, home_name, away_name, kickoff_iso=None):
        d = self._data()
        teams = {norm_team(t["name"]): t["id"] for t in d["teams"]}
        ids = []
        for n in (home_name, away_name):
            tid = teams.get(norm_team(n))
            if tid is None:
                raise ProviderError(f"จับคู่ชื่อทีม '{n}' กับข้อมูล FPL ไม่ได้")
            ids.append(tid)
        ok, use_this, note = self._gameweek(d["events"], kickoff_iso)
        scale = 1.0 if ok else OFF_WEEK_FACTOR
        return {
            "note": note,
            "home": self._team(d["elements"], ids[0], scale, use_this),
            "away": self._team(d["elements"], ids[1], scale, use_this),
            "xi": {
                "home": self._predict_xi(d["elements"], ids[0], scale, use_this),
                "away": self._predict_xi(d["elements"], ids[1], scale, use_this),
            },
        }
