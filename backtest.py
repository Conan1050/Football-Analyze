"""backtest.py — ทดสอบโมเดลย้อนหลัง (Walk-Forward Backtest) บนข้อมูลพรีเมียร์ลีก 3 ซีซัน

จำลองแบบเดินหน้าทีละนัด (ไม่ใช้ข้อมูลอนาคต) ด้วยข้อมูลใน cache.sqlite3:
  1. วัดความแม่นยำ (Log-loss / Brier Score) เทียบระหว่าง โมเดล vs ราคาตลาดปิด
  2. วัดผลตอบแทน (ROI) ของกลยุทธ์ EV >= 5%, EV >= 2%, และ High Prob >= 55%
  3. ตรวจสอบ Calibration (โมเดลทาย 55-60% เข้าจริงกี่ %)
"""
import csv
import io
import math
from collections import defaultdict
from datetime import datetime, timezone

import model
from analysis import REST_ATT_MULT, REST_DEF_MULT, REST_SHORT_DAYS, _rest_days, make_picks, team_form
from cache import Cache
from providers import FootballDataCsvProvider, _num


def _load_csv_matches(provider):
    """โหลดแมตช์ที่จบแล้วพร้อมราคาปิดตลาด (Avg / B365) เรียงตามเวลาจากเก่าไปใหม่"""
    today = datetime.now(provider.BANGKOK).date()
    cur = today.year if today.month >= 7 else today.year - 1
    rows = []
    for i, s in enumerate((cur, cur - 1, cur - 2)):
        code = f"{s % 100:02d}{(s + 1) % 100:02d}"
        try:
            text = provider._download(
                f"{provider.BASE}/mmz4281/{code}/E0.csv",
                provider.LIVE_REVALIDATE if i == 0 else 7 * 24 * 3600,
            )
        except Exception:
            continue
        for r in csv.DictReader(io.StringIO(text)):
            m = provider._match(r, finished=True)
            if not m:
                continue
            # ดึงราคาปิดตลาด (E0.csv ใช้ AHh เป็นเส้นหลักทั้ง Avg และ B365)
            ah, ou = [], []
            L = _num(r.get("AHh"))
            for tag in ("Avg", "B365"):
                if not ah and L is not None:
                    h, a = _num(r.get(f"{tag}AHH")), _num(r.get(f"{tag}AHA"))
                    if None not in (h, a):
                        ah = [{"line": L, "home": h, "away": a}]
                if not ou:
                    o, u = _num(r.get(f"{tag}>2.5")), _num(r.get(f"{tag}<2.5"))
                    if None not in (o, u):
                        ou = [{"line": 2.5, "over": o, "under": u}]
            odds_1x2 = None
            oh, od, oa = _num(r.get("AvgH")) or _num(r.get("B365H")), _num(r.get("AvgD")) or _num(r.get("B365D")), _num(r.get("AvgA")) or _num(r.get("B365A"))
            if None not in (oh, od, oa):
                inv = 1 / oh + 1 / od + 1 / oa
                odds_1x2 = ((1 / oh) / inv, (1 / od) / inv, (1 / oa) / inv)
            odds = {"bookmaker": "Closing", "ah": ah, "ou": ou} if (ah or ou) else None
            rows.append((m, odds, odds_1x2))
    rows.sort(key=lambda x: x[0]["date"])
    return rows


def _actual_pnl(q_fn, shift, hg, ag, odds):
    """คำนวณกำไร/ขาดทุนจริงต่อ 1 หน่วย (รองรับ quarter line เช่น -0.25, +0.75)"""
    parts = model._parts(shift)
    pnl = 0.0
    wins = pushes = losses = 0.0
    for s in parts:
        d = q_fn(hg, ag) + s
        if d > 1e-9:
            pnl += odds - 1.0
            wins += 1.0
        elif d < -1e-9:
            pnl -= 1.0
            losses += 1.0
        else:
            pushes += 1.0
    k = len(parts)
    return pnl / k, wins / k, pushes / k, losses / k


def _match_pick_settlement(pick, home_name, away_name, odds_raw, hg, ag):
    """จับคู่ label ของ pick กับ q_fn และ shift เพื่อคิดผลจริง"""
    lbl = pick["label"]
    if lbl.startswith("สูง "):
        x = pick["line"]
        return _actual_pnl(lambda i, j: i + j, -x, hg, ag, pick["odds"])
    if lbl.startswith("ต่ำ "):
        x = pick["line"]
        return _actual_pnl(lambda i, j: -(i + j), x, hg, ag, pick["odds"])
    if lbl.startswith(home_name + " "):
        L = pick["line"]
        return _actual_pnl(lambda i, j: i - j, L, hg, ag, pick["odds"])
    if lbl.startswith(away_name + " "):
        L = pick["line"]
        return _actual_pnl(lambda i, j: j - i, L, hg, ag, pick["odds"])
    raise ValueError(f"Unknown pick label: {lbl}")


def _log_loss(p, y):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -math.log(p) if y else 0.0


def run_backtest(use_rest=True):
    c = Cache("cache.sqlite3")
    p = FootballDataCsvProvider(c)
    rows = _load_csv_matches(p)

    history = defaultdict(list)  # team_id -> list of matches (oldest -> newest)
    season_tbl = defaultdict(lambda: defaultdict(lambda: {"played": 0, "pts": 0, "gd": 0, "gf": 0}))
    n_eval = 0
    ll_mdl_1x2 = ll_mkt_1x2 = 0.0
    brier_mdl_1x2 = brier_mkt_1x2 = 0.0
    n_1x2 = 0

    stats = {
        "ev5": {"n": 0, "pnl": 0.0, "w": 0.0, "l": 0.0},
        "ev2": {"n": 0, "pnl": 0.0, "w": 0.0, "l": 0.0},
        "safe55": {"n": 0, "pnl": 0.0, "w": 0.0, "l": 0.0},
        "safe55_ev2": {"n": 0, "pnl": 0.0, "w": 0.0, "l": 0.0},
    }
    calib = defaultdict(lambda: {"n": 0, "pred_sum": 0.0, "w": 0.0, "l": 0.0})

    for m, odds_raw, odds_1x2 in rows:
        hid, aid = m["home"]["id"], m["away"]["id"]
        h_all = history[hid][-10:][::-1]
        a_all = history[aid][-10:][::-1]
        h_rec = h_all[:5]
        a_rec = a_all[:5]
        # ซีซันของนัดนี้ (ก.ค.-ธ.ค. = ปีนั้น, ม.ค.-มิ.ย. = ปีก่อน)
        mdt = datetime.fromisoformat(m["date"][:10])
        skey = mdt.year if mdt.month >= 7 else mdt.year - 1
        stbl = season_tbl[skey]
        h_rank = a_rank = None
        if len(stbl) >= 10:
            ordered = sorted(stbl.items(), key=lambda kv: (kv[1]["pts"], kv[1]["gd"], kv[1]["gf"]), reverse=True)
            ranks = {tid: i + 1 for i, (tid, _) in enumerate(ordered)}
            h_rank, a_rank = ranks.get(hid), ranks.get(aid)

        if len(h_rec) >= 5 and len(a_rec) >= 5:
            hf = team_form(hid, h_rec)
            af = team_form(aid, a_rec)
            hf_home = team_form(hid, [x for x in h_all if x["home"]["id"] == hid][:5])
            af_away = team_form(aid, [x for x in a_all if x["away"]["id"] == aid][:5])
            xg = model.expected_goals(hf, af, hf_home, af_away, h_rank, a_rank)
            if xg:
                lh, la = xg
                if use_rest:
                    hr = _rest_days(h_rec, m["date"])
                    ar = _rest_days(a_rec, m["date"])
                    if hr is not None and hr <= REST_SHORT_DAYS:
                        lh *= REST_ATT_MULT
                        la *= REST_DEF_MULT
                    if ar is not None and ar <= REST_SHORT_DAYS:
                        la *= REST_ATT_MULT
                        lh *= REST_DEF_MULT
                    lh, la = min(max(lh, 0.3), 4.0), min(max(la, 0.3), 4.0)

                mat = model.score_matrix(lh, la)
                s = model.summary(mat)
                n_eval += 1

                # 1X2 Log-loss & Brier comparison vs Market
                if odds_1x2:
                    n_1x2 += 1
                    hg, ag = m["hg"], m["ag"]
                    y = (1, 0, 0) if hg > ag else (0, 1, 0) if hg == ag else (0, 0, 1)
                    pm = (s["p_home"], s["p_draw"], s["p_away"])
                    ll_mdl_1x2 += sum(_log_loss(pi, yi) for pi, yi in zip(pm, y))
                    ll_mkt_1x2 += sum(_log_loss(pi, yi) for pi, yi in zip(odds_1x2, y))
                    brier_mdl_1x2 += sum((pi - yi) ** 2 for pi, yi in zip(pm, y))
                    brier_mkt_1x2 += sum((pi - yi) ** 2 for pi, yi in zip(odds_1x2, y))

                # Betting simulation
                if odds_raw:
                    mkt = model.evaluate(mat, odds_raw, m["home"]["name"], m["away"]["name"])
                    picks = make_picks({"lh": lh, "la": la, "summary": s}, mkt)
                    for kind in ("ah", "ou"):
                        pk = picks.get(kind)
                        if not pk:
                            continue
                        pnl, w, _, l = _match_pick_settlement(pk, m["home"]["name"], m["away"]["name"], odds_raw, m["hg"], m["ag"])
                        if pk["ev"] >= 0.05:
                            stats["ev5"]["n"] += 1
                            stats["ev5"]["pnl"] += pnl
                            stats["ev5"]["w"] += w
                            stats["ev5"]["l"] += l
                        if pk["ev"] >= 0.02:
                            stats["ev2"]["n"] += 1
                            stats["ev2"]["pnl"] += pnl
                            stats["ev2"]["w"] += w
                            stats["ev2"]["l"] += l
                        # Calibration bucket (ทุก best pick ที่ไม่นับ push)
                        if pk["model_cond"] is not None and (w + l) > 0:
                            b = int(pk["model_cond"] * 20) * 5  # bucket 5% เช่น 45, 50, 55, 60
                            calib[b]["n"] += 1
                            calib[b]["pred_sum"] += pk["model_cond"]
                            calib[b]["w"] += w
                            calib[b]["l"] += l

                        sp = pk.get("safe")
                        if sp:
                            spnl, sw, _, sl = _match_pick_settlement(sp, m["home"]["name"], m["away"]["name"], odds_raw, m["hg"], m["ag"])
                            stats["safe55"]["n"] += 1
                            stats["safe55"]["pnl"] += spnl
                            stats["safe55"]["w"] += sw
                            stats["safe55"]["l"] += sl
                            if sp["ev"] >= 0.02:
                                stats["safe55_ev2"]["n"] += 1
                                stats["safe55_ev2"]["pnl"] += spnl
                                stats["safe55_ev2"]["w"] += sw
                                stats["safe55_ev2"]["l"] += sl

        history[hid].append(m)
        history[aid].append(m)
        hg, ag = m["hg"], m["ag"]
        for tid, gf, ga in ((hid, hg, ag), (aid, ag, hg)):
            st = stbl[tid]
            st["played"] += 1
            st["gf"] += gf
            st["gd"] += gf - ga
            st["pts"] += 3 if gf > ga else 1 if gf == ga else 0

    print(f"=== Walk-Forward Backtest (use_rest={use_rest}) ===")
    print(f"Matches evaluated: {n_eval} / {len(rows)}")
    if n_1x2:
        print(f"1X2 Log-Loss (n={n_1x2}): Model = {ll_mdl_1x2/n_1x2:.4f} | Market = {ll_mkt_1x2/n_1x2:.4f}")
        print(f"1X2 Brier    (n={n_1x2}): Model = {brier_mdl_1x2/n_1x2:.4f} | Market = {brier_mkt_1x2/n_1x2:.4f}")
    print("\n--- Betting Simulation (1 unit flat stake, AH + O/U 2.5) ---")
    for name, st in stats.items():
        n = st["n"]
        if not n:
            print(f"  {name:12s}: 0 bets")
            continue
        wr = 100 * st["w"] / (st["w"] + st["l"]) if (st["w"] + st["l"]) else 0.0
        roi = 100 * st["pnl"] / n
        print(f"  {name:12s}: {n:4d} bets | WinRate(ex-push)={wr:5.1f}% | PnL={st['pnl']:+6.2f}u | ROI={roi:+5.2f}%")

    print("\n--- Calibration (Model Prob vs Actual Win Rate) ---")
    for b in sorted(calib):
        d = calib[b]
        if d["n"] < 10:
            continue
        pred = 100 * d["pred_sum"] / d["n"]
        act = 100 * d["w"] / (d["w"] + d["l"]) if (d["w"] + d["l"]) else 0.0
        print(f"  {b:2d}-{b+5:2d}% (n={d['n']:3d}): Pred={pred:5.1f}% -> Actual={act:5.1f}%")


if __name__ == "__main__":
    run_backtest(use_rest=False)
    print()
    run_backtest(use_rest=True)
