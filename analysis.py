"""analysis.py — คำนวณสถิติ 5 นัดหลังสุด + H2H และสร้างคอมเมนต์ภาษาไทย

ใช้เฉพาะข้อมูลที่ provider ส่งมา ไม่มีการเดาตัวเลขที่ไม่มีในข้อมูล
ค่าที่ไม่มี (เช่น xG ของบางลีก) จะเป็น None และถูกข้ามในการหาค่าเฉลี่ย
"""


from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import model
from providers import ProviderError

THAI_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
_BANGKOK = timezone(timedelta(hours=7))


def thai_date(s, with_time=False):
    """แปลงวันที่แบบ YYYY-MM-DD หรือแบบ HTTP (เช่น Mon, 07 Dec 2026 23:29:00 GMT) เป็นวันที่ไทย เช่น 7 ธ.ค. 2569"""
    if not s:
        return None
    try:
        if len(s) == 10 and s[4] == "-":
            d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=_BANGKOK)
        else:
            d = parsedate_to_datetime(s).astimezone(_BANGKOK)
    except (ValueError, TypeError):
        return s  # อ่านไม่ได้ก็คืนค่าเดิม ดีกว่าแสดงผิด
    txt = f"{d.day} {THAI_MONTHS[d.month - 1]} {d.year + 543}"
    if with_time:
        txt += f" {d:%H:%M} น."
    return txt


REST_SHORT_DAYS = 3.5  # พัก <= 3.5 วัน (เช่น เพิ่งเตะกลางสัปดาห์) -> ล้าเล็กน้อย
REST_ATT_MULT = 0.96
REST_DEF_MULT = 1.04
SAFE_PROB_MIN = 0.55   # เกณฑ์โอกาสเข้าสูง (>= 55%)
SAFE_EV_FLOOR = -0.02  # ไม่แนะนำราคาที่ค่าน้ำเสียเปรียบเกินไป


def _avg(values, nd=2):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), nd) if vals else None


def perspective(match, team_id):
    """ดูนัดนี้ในมุมมองของทีม team_id"""
    is_home = match["home"]["id"] == team_id
    gf, ga = (match["hg"], match["ag"]) if is_home else (match["ag"], match["hg"])
    gf, ga = gf or 0, ga or 0
    st = match.get("stats") or {}
    me = st.get("home" if is_home else "away") or {}
    op = st.get("away" if is_home else "home") or {}
    return {
        "date": match["date"][:10],
        "venue": "H" if is_home else "A",
        "opponent": (match["away"] if is_home else match["home"])["name"],
        "gf": gf,
        "ga": ga,
        "res": "W" if gf > ga else "D" if gf == ga else "L",
        "shots_on": me.get("shots_on"),
        "shots_on_against": op.get("shots_on"),
        "corners": me.get("corners"),
        "corners_against": op.get("corners"),
        "yellow": me.get("yellow"),
        "possession": me.get("possession"),
        "xg": me.get("xg"),
        "xga": op.get("xg"),
    }


def team_form(team_id, matches):
    rows = [perspective(m, team_id) for m in matches]
    n = len(rows)
    return {
        "n": n,
        "form": "".join(r["res"] for r in rows),  # ใหม่สุดอยู่ซ้าย
        "w": sum(r["res"] == "W" for r in rows),
        "d": sum(r["res"] == "D" for r in rows),
        "l": sum(r["res"] == "L" for r in rows),
        "gf_avg": _avg([r["gf"] for r in rows]),
        "ga_avg": _avg([r["ga"] for r in rows]),
        "clean_sheets": sum(r["ga"] == 0 for r in rows),
        "failed_to_score": sum(r["gf"] == 0 for r in rows),
        "over25": sum(r["gf"] + r["ga"] >= 3 for r in rows),
        "btts": sum(r["gf"] > 0 and r["ga"] > 0 for r in rows),
        "shots_on": _avg([r["shots_on"] for r in rows]),
        "shots_on_against": _avg([r["shots_on_against"] for r in rows]),
        "corners": _avg([r["corners"] for r in rows]),
        "corners_against": _avg([r["corners_against"] for r in rows]),
        "yellow": _avg([r["yellow"] for r in rows]),
        "possession": _avg([r["possession"] for r in rows], 1),
        "xg": _avg([r["xg"] for r in rows]),
        "xga": _avg([r["xga"] for r in rows]),
        "matches": rows,
    }


def h2h_summary(matches, home_id, away_id):
    """สรุป H2H ในมุมมองของทีมเจ้าบ้านของนัดที่กำลังจะแข่ง"""
    n = len(matches)
    home_w = away_w = draws = 0
    rows = []
    for m in matches:
        p = perspective(m, home_id)
        if p["res"] == "W":
            home_w += 1
        elif p["res"] == "L":
            away_w += 1
        else:
            draws += 1
        st = m.get("stats") or {}
        total = lambda k: (
            None
            if st.get("home", {}).get(k) is None or st.get("away", {}).get(k) is None
            else st["home"][k] + st["away"][k]
        )
        rows.append({
            "date": m["date"][:10],
            "home": m["home"]["name"], "away": m["away"]["name"],
            "hg": m["hg"], "ag": m["ag"],
            "corners_total": total("corners"), "yellow_total": total("yellow"),
        })
    totals = [(m["hg"] or 0) + (m["ag"] or 0) for m in matches]
    return {
        "n": n,
        "home_w": home_w, "draws": draws, "away_w": away_w,
        "goals_avg": _avg(totals),
        "over25": sum(t >= 3 for t in totals),
        "btts": sum((m["hg"] or 0) > 0 and (m["ag"] or 0) > 0 for m in matches),
        "corners_avg": _avg([r["corners_total"] for r in rows]),
        "yellow_avg": _avg([r["yellow_total"] for r in rows]),
        "matches": rows,
    }


def _pct(k, n):
    return round(100 * k / n) if n else None


def make_picks(mdl, market):
    """สรุปคำแนะนำหลักสำหรับกรอบใหญ่บนหน้าเว็บ

    level: strong (EV ≥ 5%) | lean (EV ≥ 2%) | none (ไม่มีข้อได้เปรียบ) | no_odds (ยังไม่มีราคา)
    """
    if mdl is None:
        return None
    if market is None:
        s = mdl["summary"]
        side = "สูง" if s["p_over25"] >= 0.5 else "ต่ำ"
        p = s["p_over25"] if side == "สูง" else 1 - s["p_over25"]
        return {
            "no_odds": True,
            "ou": {"level": "no_odds", "label": f"{side} 2.5", "model_cond": p,
                   "fair_odds": round(1.0 / p, 2) if p else None},
            "ah": {"level": "no_odds", "margin": mdl["lh"] - mdl["la"]},
        }
    picks = {}
    for kind in ("ah", "ou"):
        rows = market[kind]
        if not rows:
            picks[kind] = None
            continue
        best = rows[0]
        level = "strong" if best["ev"] >= 0.05 else "lean" if best["ev"] >= 0.02 else "none"
        safe_cands = [r for r in rows if (r.get("model_cond") or 0) >= SAFE_PROB_MIN and r["ev"] >= SAFE_EV_FLOOR]
        safe = None
        if safe_cands:
            srow = max(safe_cands, key=lambda r: (r["model_cond"], r["ev"]))
            safe = {**srow, "same_as_best": srow["label"] == best["label"]}
        picks[kind] = {**best, "level": level, "verdict": model.verdict(best["ev"]), "safe": safe}
    return picks


def split_injuries(raw, home_id, away_id):
    """แยกรายชื่อผู้เล่นที่ขาดตามทีม คืน None ถ้าดึงข้อมูลไม่ได้"""
    if raw is None:
        return None
    return {
        "home": [r for r in raw if r["team_id"] == home_id],
        "away": [r for r in raw if r["team_id"] == away_id],
    }


def market_comments(home_name, away_name, mdl, market):
    out = []
    if mdl is None:
        return out
    s = mdl["summary"]
    out.append(
        f"🧮 โมเดลสถิติคาดประตู {home_name} {mdl['lh']:.2f} – {mdl['la']:.2f} {away_name} "
        f"(รวม {mdl['lh'] + mdl['la']:.2f}) · ชนะ/เสมอ/แพ้ {s['p_home']*100:.0f}/{s['p_draw']*100:.0f}/{s['p_away']*100:.0f}% "
        f"· สูง 2.5 = {s['p_over25']*100:.0f}% · BTTS = {s['p_btts']*100:.0f}%"
    )
    if market is None:
        out.append("💱 ยังไม่มีอัตราต่อรองของแมตช์นี้ (เจ้ามือมักเปิดราคาใกล้วันแข่ง) จึงยังเทียบราคาไม่ได้")
        return out
    for kind, name in (("ah", "แฮนดิแคป (AH)"), ("ou", "สูง/ต่ำ")):
        rows = market[kind]
        if not rows:
            out.append(f"💱 {name}: ไม่พบเส้นราคาที่ตลาดตั้งสมดุลพอจะเทียบได้")
            continue
        b = rows[0]
        out.append(
            f"💱 {name}: {b['label']} @ {b['odds']:.2f} — โมเดลให้โอกาสชนะ {b['model_cond']*100:.0f}% "
            f"เทียบตลาด {b['market_cond']*100:.0f}% (EV {b['ev']*100:+.1f}%) · {model.verdict(b['ev'])}"
        )
    out.append("⚠️ ตัวอย่างแค่ 5 นัดต่อทีม ค่า EV จึงคลาดเคลื่อนได้มาก ตลาดมักรวมข้อมูลที่เราไม่มี (ไลน์อัป ข่าว) ใช้เป็นข้อมูลประกอบเท่านั้น")
    return out


def build_comments(home_name, away_name, hf, af, h2h, inj=None, mdl=None, market=None, data_through=None, data_updated=None,
                   extra=None):
    """คอมเมนต์ภาษาไทยจากกฎง่ายๆ — เป็นแนวโน้มทางสถิติ ไม่ใช่การรับประกันผล"""
    out = []
    if data_through:
        upd = f" · ไฟล์ต้นทางแก้ไขล่าสุดเมื่อ {thai_date(data_updated, True)}" if data_updated else ""
        out.append(f"📅 ข้อมูลสถิติในไฟล์ถึงนัดวันที่ {thai_date(data_through)}{upd} นัดหลังจากนั้นอาจยังไม่รวม")

    # ความครบถ้วนของข้อมูล
    for name, f in ((home_name, hf), (away_name, af)):
        if f["n"] < 5:
            out.append(f"⚠️ {name} มีข้อมูลย้อนหลังเพียง {f['n']} นัด ตัวเลขอาจคลาดเคลื่อนได้")

    # ฟอร์ม
    for name, f in ((home_name, hf), (away_name, af)):
        if f["n"] == 0:
            continue
        if f["w"] >= 4:
            out.append(f"🔥 {name} ฟอร์มร้อนแรง ชนะ {f['w']} จาก {f['n']} นัดหลังสุด")
        elif f["l"] >= 3:
            out.append(f"📉 {name} แพ้ {f['l']} จาก {f['n']} นัดหลังสุด")
        elif f["w"] == 0:
            out.append(f"❄️ {name} ยังไม่ชนะใครใน {f['n']} นัดหลังสุด")

    # ประตูรวมที่คาดแบบง่าย ใช้เฉพาะตอนไม่มีโมเดล (ถ้ามีโมเดล ใช้ค่าจากโมเดลบรรทัด 🧮 เพื่อไม่ให้ตัวเลขขัดกัน)
    if mdl is None and None not in (hf["gf_avg"], hf["ga_avg"], af["gf_avg"], af["ga_avg"]):
        exp_h = (hf["gf_avg"] + af["ga_avg"]) / 2
        exp_a = (af["gf_avg"] + hf["ga_avg"]) / 2
        total = round(exp_h + exp_a, 2)
        if total >= 3.0:
            tone = "ค่อนไปทางประตูมาก (สูง)"
        elif total <= 2.2:
            tone = "ค่อนไปทางประตูน้อย (ต่ำ)"
        else:
            tone = "อยู่ในระดับกลางๆ"
        out.append(
            f"⚽ ประตูรวมที่คาดจากสถิติ ≈ {total} ลูก "
            f"({home_name} {exp_h:.2f} – {exp_a:.2f} {away_name}) {tone}"
        )

    # Over 2.5 / BTTS จากทั้งสองทีม
    games = hf["n"] + af["n"]
    if games:
        o = _pct(hf["over25"] + af["over25"], games)
        b = _pct(hf["btts"] + af["btts"], games)
        out.append(f"📊 สกอร์รวม 3 ลูกขึ้นไปใน {o}% ของนัดล่าสุดของทั้งสองทีม")
        out.append(f"📊 ทั้งสองทีมยิงได้ทั้งคู่ (BTTS) ใน {b}% ของนัดล่าสุด")

    # xG
    if None not in (hf["xg"], af["xg"], hf["xga"], af["xga"]):
        diff = (hf["xg"] - hf["xga"]) - (af["xg"] - af["xga"])
        if abs(diff) >= 0.4:
            better = home_name if diff > 0 else away_name
            out.append(f"🎯 xG สุทธิ (สร้าง − เสีย) ของ {better} ดีกว่าอีกฝั่งชัดเจน ({abs(diff):.2f} ต่อเกม)")
        else:
            out.append("🎯 xG สุทธิของทั้งสองทีมใกล้เคียงกัน")

    # เตะมุม / ใบเหลือง
    if None not in (hf["corners"], hf["corners_against"], af["corners"], af["corners_against"]):
        c = (hf["corners"] + af["corners_against"]) / 2 + (af["corners"] + hf["corners_against"]) / 2
        out.append(f"🚩 เตะมุมรวมที่คาดจากสถิติ ≈ {c:.1f} ลูก")
    if None not in (hf["yellow"], af["yellow"]):
        out.append(f"🟨 ใบเหลืองรวมเฉลี่ยของสองทีม ≈ {hf['yellow'] + af['yellow']:.1f} ใบ/นัด")

    # H2H
    if h2h["n"]:
        out.append(
            f"🤝 H2H ไม่เกิน 2 ปี {h2h['n']} นัด: {home_name} ชนะ {h2h['home_w']} "
            f"เสมอ {h2h['draws']} {away_name} ชนะ {h2h['away_w']} "
            f"(เฉลี่ย {h2h['goals_avg']} ประตู/นัด)"
        )
    else:
        out.append("🤝 ไม่พบการพบกันในช่วง 2 ปีที่ผ่านมา จึงไม่มีข้อมูล H2H")

    out += market_comments(home_name, away_name, mdl, market)
    out += extra or []

    # ผู้เล่นที่ขาด
    if inj is not None:
        nh, na = len(inj["home"]), len(inj["away"])
        if nh == 0 and na == 0:
            out.append("🩹 แหล่งข้อมูลยังไม่รายงานผู้เล่นขาดของทั้งสองทีม (อาจยังไม่อัปเดต)")
        else:
            out.append(f"🩹 ผู้เล่นที่ขาด/สงสัยว่าจะขาด: {home_name} {nh} คน, {away_name} {na} คน")
            if abs(nh - na) >= 3:
                worse = home_name if nh > na else away_name
                out.append(f"⚠️ {worse} มีผู้เล่นขาดมากกว่าอีกฝั่งอย่างชัดเจน")
        out.append("ℹ️ ยังไม่รวมไลน์อัปตัวจริงและข่าวล่าสุดก่อนเกม ซึ่งจะประกาศใกล้เวลาแข่ง ควรเช็กก่อนตัดสินใจ")
    else:
        out.append("ℹ️ ไม่มีข้อมูลผู้เล่นบาดเจ็บ/โดนแบนจากแหล่งข้อมูลนี้ ผลนี้จึงอิงสถิติย้อนหลังและราคาเท่านั้น ควรเช็กข่าวทีมก่อนเกม")
    out.append("ℹ️ ทั้งหมดเป็นแนวโน้มจากสถิติย้อนหลัง ไม่ใช่คำทำนายหรือการรับประกันผล")
    return out


def availability_extras(home_name, away_name, rep, avail_err, mdl, picks):
    """คอมเมนต์และคำเตือนจากข้อมูลผู้เล่นขาด คืน (comments, warnings)"""
    comments, warnings = [], []
    if rep is None:
        if avail_err:
            comments.append(f"ℹ️ ดึงข้อมูลผู้เล่นขาดจาก FPL ไม่สำเร็จ ({avail_err}) ผลนี้จึงไม่ได้ปรับตามผู้เล่นขาด")
        return comments, warnings
    for name, side in ((home_name, rep["home"]), (away_name, rep["away"])):
        top = [p for p in side["players"]
               if p["miss_prob"] >= 0.5 and (p["share"] >= 0.05 or p["starter"])][:3]  # ไม่ลิสต์ตัวสำรองที่แทบไม่ลงเล่น
        if top:
            txt = ", ".join(p["player"] + (f" ({p['note']})" if p.get("note") else "") for p in top)
            comments.append(f"🩹 {name} ขาด/มีโอกาสขาดสูง: {txt}")
    if mdl and mdl.get("adjusted"):
        fac = f" [{', '.join(mdl['factors'])}]" if mdl.get("factors") else ""
        comments.append(
            f"🔧 ปรับประตูคาดตามตัวแปร{fac}: {home_name} {mdl['lh0']:.2f}→{mdl['lh']:.2f} · "
            f"{away_name} {mdl['la0']:.2f}→{mdl['la']:.2f} (ค่าปรับเป็นการประมาณแบบระมัดระวัง)"
        )
    if rep.get("note"):
        warnings.append(rep["note"])
    if (rep["home"]["key_absence"] or rep["away"]["key_absence"]) and picks:
        levels = {p["level"] for p in picks.values() if p}
        if levels & {"strong", "lean"}:
            who = " และ ".join(n for n, s in ((home_name, rep["home"]), (away_name, rep["away"])) if s["key_absence"])
            warnings.append(f"มีผู้เล่นหลักขาด ({who}) ราคาตลาดน่าจะรู้ข้อมูลนี้และปรับไปแล้ว "
                            "ถ้าโมเดลเจอข้อได้เปรียบ ให้ระวังว่าอาจเป็นเพราะตลาดรู้มากกว่าเรา")
    return comments, warnings


def _rest_days(matches, kickoff_iso):
    """จำนวนวันพักตั้งแต่เกมล่าสุดจนถึงเวลาเตะ (หรือ None ถ้าคำนวณไม่ได้)"""
    if not matches or not kickoff_iso:
        return None
    try:
        k = datetime.fromisoformat(str(kickoff_iso).replace("Z", "+00:00"))
        last = datetime.fromisoformat(str(matches[0]["date"]).replace("Z", "+00:00"))
        if k.tzinfo is None:
            k = k.replace(tzinfo=timezone.utc)
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        days = (k - last).total_seconds() / 86400.0
        return round(days, 1) if days >= 0 else None
    except (ValueError, TypeError):
        return None


def _demo_xi(team_id):
    """สร้าง Starting XI ตัวอย่างสำหรับโหมดเดโม"""
    import random
    rng = random.Random(team_id * 313)
    formations = [(4, 3, 3), (4, 4, 2), (3, 4, 3), (4, 2, 3)]
    d_cnt, m_cnt, f_cnt = rng.choice(formations)
    # ถ้าเป็น 4-2-3 ให้ปรับรวมเป็น 10 outfield (4-5-1)
    if d_cnt + m_cnt + f_cnt != 10:
        d_cnt, m_cnt, f_cnt = 4, 5, 1
    specs = [("GK", 1, 1)] + [("DEF", 2, d_cnt)] + [("MID", 3, m_cnt)] + [("FWD", 4, f_cnt)]
    players, idx = [], 1
    for pos, pos_id, cnt in specs:
        for _ in range(cnt):
            doubt = rng.random() < 0.15
            players.append({
                "id": team_id * 100 + idx,
                "name": f"Player {idx}",
                "pos": pos,
                "pos_id": pos_id,
                "minutes": rng.randint(450, 1350),
                "play_prob": rng.choice([50, 75]) if doubt else 100,
                "doubtful": doubt,
                "goals": rng.randint(0, 6) if pos_id >= 3 else rng.randint(0, 1),
                "assists": rng.randint(0, 5) if pos_id >= 2 else 0,
                "xgi": round(rng.uniform(0.2, 5.5), 2) if pos_id >= 3 else round(rng.uniform(0.0, 1.2), 2),
            })
            idx += 1
    return {"formation": f"{d_cnt}-{m_cnt}-{f_cnt}", "strength": rng.randint(86, 100), "players": players, "bench": []}


def _data_confidence(hf, af, market, rep):
    """ประเมินความสมบูรณ์ของข้อมูลนัดนี้ (high / medium / low)"""
    total_m = hf["n"] + af["n"]
    xg_n = sum(1 for m in hf["matches"] + af["matches"] if m.get("xg") is not None and m.get("xga") is not None)
    key_abs = bool(rep and (rep["home"]["key_absence"] or rep["away"]["key_absence"]))
    notes = []
    score = 0
    if hf["n"] >= 5 and af["n"] >= 5:
        score += 2
    else:
        notes.append(f"ข้อมูลฟอร์ม {hf['n']}+{af['n']} นัด")
    if total_m > 0 and xg_n >= total_m - 2:
        score += 2
        notes.append(f"xG ครบ {xg_n}/{total_m} นัด")
    elif xg_n > 0:
        score += 1
        notes.append(f"xG มี {xg_n}/{total_m} นัด")
    else:
        notes.append("ไม่มี xG")
    if market is not None:
        score += 1
    else:
        notes.append("ยังไม่มีราคาตลาด")
    if key_abs:
        score -= 1
        notes.append("มีผู้เล่นหลักขาด (ผันผวนสูง)")

    level = "high" if score >= 4 else "medium" if score >= 2 else "low"
    label = {"high": "ความพร้อมข้อมูล: สูง", "medium": "ความพร้อมข้อมูล: ปานกลาง", "low": "ความพร้อมข้อมูล: ต่ำ"}[level]
    return {"level": level, "label": label, "notes": notes}


def _human_story(chosen, action, mdl, hf, af, h2h, rep, h_rest, a_rest, h_rank, a_rank, home_name, away_name):
    """เขียนเหตุผลแบบคนคุยกับเพื่อน ไม่เน้นตัวเลขเยอะ"""
    if action == "skip":
        return (
            "คู่นี้บอกตรงๆ ว่ายังหาจุดที่ได้เปรียบชัดๆ ไม่เจอ ฟอร์มกับราคามันก้ำกึ่งกันไปหมด "
            "เหมือนหุ้นที่ราคาเต็มมูลค่าแล้ว ไม่รู้จะลุ้นขึ้นทางไหน ข้ามไปหาคู่ที่ชัดกว่านี้ดีกว่า"
        )
    if chosen is None:
        return (
            "ทรงบอลพอเห็นภาพแล้ว แต่ตอนนี้ยังไม่เห็นราคาตลาดเปิดออกมา "
            "เหมือนอยากเข้าตัวนี้แต่ยังไม่เห็นราคาหน้ากระดาน รอราคาเปิดใกล้เตะค่อยมาดูอีกทีดีกว่า"
        )

    lbl = chosen["label"]
    fair = f"{chosen['fair_odds']:.2f}" if chosen.get("fair_odds") else None
    parts = []

    if lbl.startswith("สูง ") or lbl.startswith("ต่ำ "):
        is_over = lbl.startswith("สูง ")
        if is_over:
            parts.append(
                f"คู่นี้ทรงบอลน่าจะเปิดหน้าแลกกัน ทั้ง {home_name} กับ {away_name} ช่วงหลังสร้างโอกาสยิงได้เรื่อยๆ แถมหลังบ้านก็พร้อมเสียด้วยกันทั้งคู่"
            )
            if h2h and h2h.get("n", 0) >= 2 and (h2h.get("goals_avg") or 0) >= 2.8:
                parts.append("สถิติเจอกันช่วงหลังสกอร์ก็ไหลตลอด ไม่ค่อยเล่นกันแบบเกร็ง")
            parts.append("ดูทรงแล้วเกมไม่น่าตื้อ โอกาสเห็นสกอร์รวมไหลมีสูง")
        else:
            parts.append(
                f"คู่นี้ดูทรงน่าจะเล่นกันแบบระวังตัว เกมรับทั้งสองฝั่งช่วงหลังค่อนข้างรัดกุม โอกาสจะเปิดแลกยิงกันกระจายดูน้อย"
            )
            if h2h and h2h.get("n", 0) >= 2 and (h2h.get("goals_avg") or 9) <= 2.3:
                parts.append("เจอกันช่วงหลังก็มักจะอึดอัด สกอร์ไม่ค่อยขาด")
            parts.append("ถือฝั่งต่ำไว้ดูอุ่นใจกว่าเยอะ")
    else:
        is_home = lbl.startswith(home_name + " ")
        backed, opp = (home_name, away_name) if is_home else (away_name, home_name)
        bf, of = (hf, af) if is_home else (af, hf)
        br, or_ = (h_rank, a_rank) if is_home else (a_rank, h_rank)
        brest, orest = (h_rest, a_rest) if is_home else (a_rest, h_rest)

        if bf["w"] >= 3 or ((bf.get("xg") or 0) - (bf.get("xga") or 0)) > ((of.get("xg") or 0) - (of.get("xga") or 0)) + 0.3:
            parts.append(f"ช่วงหลังทรงบอลของ {backed} ดูดีกว่าชัดเจน เกมรุกสร้างโอกาสได้น้ำได้เนื้อ")
        elif of["l"] >= 3 or of["w"] == 0:
            parts.append(f"จุดหลักที่ชอบคู่นี้คือฝั่ง {backed} ช่วงหลังฟอร์มของ {opp} ยังไม่นิ่งนัก")
        else:
            parts.append(f"เทียบฟอร์มกับราคาที่เปิดมาแล้ว ฝั่ง {backed} ดูมีภาษีดีกว่าหน่อย")

        if is_home:
            parts.append("แถมได้เล่นในบ้านตัวเองด้วย ปกติในรังมักคุมจังหวะเกมได้ดีกว่า")
        if br is not None and or_ is not None and (or_ - br) >= 4:
            parts.append(f"อันดับในตารางก็เหนือกว่าพอสมควร")
        if brest is not None and orest is not None and brest - orest >= 3:
            parts.append(f"ที่สำคัญได้พักมาเต็มกว่า {opp} ท้ายเกมน่าจะได้เปรียบกว่า")
        if chosen.get("line", 0) > 0:
            parts.append("อีกอย่างได้แต้มต่อรองติดมืออยู่ด้วย ไม่ต้องชนะก็ยังลุ้นกินได้")

    if fair:
        parts.append(f"ราคานี้ถือว่าน่าถือหาง แค่เช็กตอนกดจริงอย่าให้ค่าน้ำไหลต่ำกว่า {fair} ก็พอ")
    return " ".join(parts)


def make_tip(mdl, market, picks, confidence, rep, h_rest, a_rest, home_name, away_name,
             hf=None, af=None, h2h=None, h_rank=None, a_rank=None):
    """สรุปทิปส์ฟันธงสำหรับผู้ที่ต้องการตัวเลือกเดียวที่ชัดเจนที่สุด (ไม่การันตี 100%)"""
    if mdl is None or picks is None:
        return {
            "action": "skip",
            "title": "แนะนำข้ามคู่นี้",
            "pick": None,
            "story": "ข้อมูลยังไม่พอให้ประเมินทรงบอล เหมือนหุ้นที่ยังไม่มีงบให้ดู ข้ามไปก่อนดีกว่า",
            "reasons": ["ข้อมูลสถิติไม่เพียงพอสำหรับสร้างโมเดล"],
            "caution": "ไม่มีข้อมูลชี้ชัด ไม่ควรวางเงิน",
        }
    if market is None or picks.get("no_odds"):
        return {
            "action": "watch",
            "title": "รอดูราคาตลาดก่อน",
            "pick": None,
            "story": _human_story(None, "watch", mdl, hf, af, h2h, rep, h_rest, a_rest, h_rank, a_rank, home_name, away_name),
            "reasons": [
                f"โมเดลคาดประตู {home_name} {mdl['lh']:.2f} – {mdl['la']:.2f} {away_name}",
                "ยังไม่มีอัตราต่อรองจากเจ้ามือ จึงยังวัดความคุ้มค่า (EV) ไม่ได้",
            ],
            "caution": "ควรรอราคาเปิดใกล้เตะแล้วนำมาเทียบกับราคาแฟร์",
        }

    cands = []
    for kind in ("ah", "ou"):
        pk = picks.get(kind)
        if not pk:
            continue
        cands.append(pk)
        if pk.get("safe") and not pk["safe"].get("same_as_best"):
            cands.append(pk["safe"])

    if not cands:
        return {
            "action": "skip",
            "title": "แนะนำข้ามคู่นี้",
            "pick": None,
            "story": _human_story(None, "skip", mdl, hf, af, h2h, rep, h_rest, a_rest, h_rank, a_rank, home_name, away_name),
            "reasons": ["ไม่พบเส้นราคาที่ตลาดตั้งสมดุลพอจะเทียบได้"],
            "caution": "ราคาตลาดสุดโต่งเกินไป เสี่ยงความคลาดเคลื่อนสูง",
        }

    # จัดลำดับตามเกณฑ์ที่ผ่านการทดสอบใน Backtest (safe55 + EV>=2% ดีที่สุด)
    tier1 = [c for c in cands if (c.get("model_cond") or 0) >= 0.55 and c["ev"] >= 0.02]
    tier2 = [c for c in cands if (c.get("model_cond") or 0) >= 0.52 and c["ev"] >= 0.03]
    tier3 = [c for c in cands if (c.get("model_cond") or 0) >= 0.55 and c["ev"] >= 0.0]

    chosen = None
    action = "skip"
    if confidence["level"] != "low":
        if tier1:
            chosen = max(tier1, key=lambda c: (c["ev"] + 0.5 * (c["model_cond"] - 0.55)))
            action = "play"
        elif tier2:
            chosen = max(tier2, key=lambda c: c["ev"])
            action = "play"
        elif tier3:
            chosen = max(tier3, key=lambda c: (c["model_cond"], c["ev"]))
            action = "watch"

    if not chosen:
        best_any = max(cands, key=lambda c: c["ev"])
        reasons = ["ข้อมูลความพร้อมต่ำเกินไป" if confidence["level"] == "low" else "ยังไม่มีเส้นราคาที่ทั้งโอกาสเข้าสูงและคุ้มค่าพอ"]
        reasons.append(f"ใกล้เคียงสุดคือ {best_any['label']} (โมเดล {round((best_any['model_cond'] or 0)*100)}% · EV {best_any['ev']*100:+.1f}%)")
        return {
            "action": "skip",
            "title": "แนะนำข้ามคู่นี้ — ยังไม่น่าเสี่ยง",
            "pick": None,
            "story": _human_story(None, "skip", mdl, hf, af, h2h, rep, h_rest, a_rest, h_rank, a_rank, home_name, away_name),
            "reasons": reasons,
            "caution": "การข้ามคู่ที่ไม่ชัดเจนคือวิธีรักษาทุนที่ดีที่สุด",
        }

    reasons = [
        f"โมเดลให้โอกาสเข้า {round(chosen['model_cond']*100)}% เทียบตลาด {round(chosen['market_cond']*100)}% (EV {chosen['ev']*100:+.1f}%)",
        f"ราคาหน้ากระดานควรมากกว่าหรือเท่ากับราคาแฟร์ {chosen['fair_odds']:.2f}" if chosen.get("fair_odds") else "ราคาอยู่ในเกณฑ์สมดุล",
    ]
    if h_rest is not None and a_rest is not None and abs(h_rest - a_rest) >= 3:
        more = home_name if h_rest > a_rest else away_name
        reasons.append(f"{more} ได้พักมากกว่าชัดเจน ({max(h_rest, a_rest)} vs {min(h_rest, a_rest)} วัน)")

    key_abs = bool(rep and (rep["home"]["key_absence"] or rep["away"]["key_absence"]))
    caution = (
        "มีผู้เล่นหลักขาด — ตลาดอาจรู้ข่าวลึกกว่าเรา ควรเช็ก 11 ตัวจริงก่อนกด"
        if key_abs else
        "ไม่มีอะไรชัวร์ 100% ควรแบ่งงบเล่นให้พอดีมือ"
    )
    title = f"ทิปส์น่าเล่น: {chosen['label']}" if action == "play" else f"พอเล่นได้ถ้าราคาถึง: {chosen['label']}"
    story = _human_story(chosen, action, mdl, hf, af, h2h, rep, h_rest, a_rest, h_rank, a_rank, home_name, away_name)
    return {
        "action": action,
        "title": title,
        "pick": chosen["label"],
        "odds": chosen["odds"],
        "fair_odds": chosen.get("fair_odds"),
        "prob": chosen["model_cond"],
        "ev": chosen["ev"],
        "story": story,
        "reasons": reasons,
        "caution": caution,
    }


def analyze(provider, home, away, fixture_id=None, kickoff=None, avail=None, league_id=None):
    """home/away = {"id":..., "name":...}; avail = FplAvailability หรือ None"""
    n_hist = 5 if getattr(provider, "name", "") == "api-football" else 10
    h_matches = provider.recent(home["id"], n_hist)
    a_matches = provider.recent(away["id"], n_hist)
    h2h_matches = provider.h2h(home["id"], away["id"], 730)
    use_fpl = avail is not None and league_id in (None, 39)
    if use_fpl and hasattr(avail, "enrich_xg"):
        try:
            avail.enrich_xg(h_matches + a_matches)
        except ProviderError:
            pass
    hf = team_form(home["id"], h_matches[:5])
    af = team_form(away["id"], a_matches[:5])
    hf_home = team_form(home["id"], [m for m in h_matches if m["home"]["id"] == home["id"]][:5])
    af_away = team_form(away["id"], [m for m in a_matches if m["away"]["id"] == away["id"]][:5])
    h2h = h2h_summary(h2h_matches, home["id"], away["id"])
    try:
        tbl = provider.standings(league_id) if hasattr(provider, "standings") else {}
    except TypeError:
        tbl = provider.standings() if hasattr(provider, "standings") else {}
    h_st = tbl.get(home["id"])
    a_st = tbl.get(away["id"])
    h_rank = h_st["rank"] if h_st else None
    a_rank = a_st["rank"] if a_st else None
    inj = None
    odds_raw = None
    if fixture_id is not None:
        inj = split_injuries(provider.injuries(fixture_id), home["id"], away["id"])
        odds_raw = provider.odds(fixture_id)

    rep = avail_err = None
    predicted_xi = None
    if use_fpl:
        try:
            rep = avail.report(home["name"], away["name"], kickoff)
            inj = {"home": rep["home"]["players"], "away": rep["away"]["players"]}
            predicted_xi = rep.get("xi")
        except ProviderError as e:
            avail_err = str(e)
    elif getattr(provider, "name", None) == "demo":
        predicted_xi = {"home": _demo_xi(home["id"]), "away": _demo_xi(away["id"])}

    data_through = provider.freshness() if hasattr(provider, "freshness") else None
    data_updated = provider.source_updated() if hasattr(provider, "source_updated") else None

    h_rest = _rest_days(h_matches[:5], kickoff)
    a_rest = _rest_days(a_matches[:5], kickoff)

    base_goals = provider.league_avg(league_id) if hasattr(provider, "league_avg") else None
    mdl = market = None
    xg = model.expected_goals(hf, af, hf_home, af_away, h_rank, a_rank, base_goals=base_goals)
    if xg:
        lh0, la0 = xg
        lh, la = lh0, la0
        factors = []
        if rep:
            if abs(rep["home"]["attack_mult"] - 1) > 0.005 or abs(rep["away"]["attack_mult"] - 1) > 0.005 or \
               abs(rep["home"]["def_mult"] - 1) > 0.005 or abs(rep["away"]["def_mult"] - 1) > 0.005:
                factors.append("ผู้เล่นขาด")
            lh *= rep["home"]["attack_mult"] * rep["away"]["def_mult"]
            la *= rep["away"]["attack_mult"] * rep["home"]["def_mult"]

        if predicted_xi:
            hs = (predicted_xi.get("home") or {}).get("strength")
            as_ = (predicted_xi.get("away") or {}).get("strength")
            if hs is not None and hs < 92:
                lh *= 1.0 - min(0.06, 0.25 * (1.0 - hs / 100.0))
                factors.append(f"ความพร้อม XI {home['name']} {hs}%")
            if as_ is not None and as_ < 92:
                la *= 1.0 - min(0.06, 0.25 * (1.0 - as_ / 100.0))
                factors.append(f"ความพร้อม XI {away['name']} {as_}%")

        if h_rest is not None and h_rest <= REST_SHORT_DAYS:
            lh *= REST_ATT_MULT
            la *= REST_DEF_MULT
            factors.append(f"{home['name']} พักน้อย {h_rest} วัน")
        if a_rest is not None and a_rest <= REST_SHORT_DAYS:
            la *= REST_ATT_MULT
            lh *= REST_DEF_MULT
            factors.append(f"{away['name']} พักน้อย {a_rest} วัน")

        lh, la = min(max(lh, 0.3), 4.0), min(max(la, 0.3), 4.0)
        mat = model.score_matrix(lh, la)
        mdl = {"lh": lh, "la": la, "lh0": lh0, "la0": la0,
               "factors": factors,
               "adjusted": abs(lh - lh0) > 0.005 or abs(la - la0) > 0.005,
               "summary": model.summary(mat)}
        if odds_raw:
            market = model.evaluate(mat, odds_raw, home["name"], away["name"])
            market["bookmaker"] = odds_raw.get("bookmaker")
    picks = make_picks(mdl, market)
    extra_comments, warnings = availability_extras(home["name"], away["name"], rep, avail_err, mdl, picks)
    if h_rest is not None and a_rest is not None and abs(h_rest - a_rest) >= 3:
        more, less = (home["name"], away["name"]) if h_rest > a_rest else (away["name"], home["name"])
        extra_comments.append(f"⏱️ ความสด: {more} ได้พัก {max(h_rest, a_rest)} วัน เทียบ {less} ที่พัก {min(h_rest, a_rest)} วัน")
    if h_rank is not None and a_rank is not None and abs(h_rank - a_rank) >= 5:
        better = f"{home['name']} (อันดับ {h_rank})" if h_rank < a_rank else f"{away['name']} (อันดับ {a_rank})"
        worse = f"{away['name']} (อันดับ {a_rank})" if h_rank < a_rank else f"{home['name']} (อันดับ {h_rank})"
        extra_comments.append(f"🏆 อันดับตารางคะแนน: {better} เหนือกว่า {worse} ชัดเจน")
    conf = _data_confidence(hf, af, market, rep)
    tip = make_tip(mdl, market, picks, conf, rep, h_rest, a_rest, home["name"], away["name"],
                   hf=hf, af=af, h2h=h2h, h_rank=h_rank, a_rank=a_rank)
    return {
        "model": mdl,
        "market": market,
        "picks": picks,
        "tip": tip,
        "warnings": warnings,
        "injuries_source": "Fantasy Premier League" if rep else None,
        "home": {
            "id": home["id"], "name": home["name"], "form": hf,
            "venue_form": {"n": hf_home["n"], "form": hf_home["form"], "gf_avg": hf_home["gf_avg"], "ga_avg": hf_home["ga_avg"]},
            "standing": h_st, "rest_days": h_rest,
        },
        "away": {
            "id": away["id"], "name": away["name"], "form": af,
            "venue_form": {"n": af_away["n"], "form": af_away["form"], "gf_avg": af_away["gf_avg"], "ga_avg": af_away["ga_avg"]},
            "standing": a_st, "rest_days": a_rest,
        },
        "h2h": h2h,
        "injuries": inj,
        "predicted_xi": predicted_xi,
        "confidence": conf,
        "data_through": data_through,
        "data_updated": data_updated,
        "comments": build_comments(home["name"], away["name"], hf, af, h2h, inj, mdl, market, data_through,
                                   data_updated, extra_comments),
    }
