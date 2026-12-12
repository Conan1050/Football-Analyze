"""model.py — โมเดลประตูแบบ Poisson และตัวประเมินราคา Asian Handicap / สูง-ต่ำ

แนวคิด: ประมาณจำนวนประตูที่คาดของแต่ละทีม (lambda) จากสถิติ 5 นัดหลังสุด (+ xG ถ้ามี)
แล้วหาความน่าจะเป็นของทุกสกอร์ จากนั้นคำนวณโอกาสของแต่ละราคาที่เจ้ามือเปิด
และเทียบกับราคาที่ต่อรอง (EV = ผลตอบแทนคาดหวังต่อเงินเดิมพัน 1 หน่วย)

ข้อจำกัด: ตัวอย่างแค่ 5 นัด จึงมีความไม่แน่นอนสูง โมเดลดึงค่ากลับเข้าหาค่าเฉลี่ยลีก
และ EV ที่ได้เป็นค่าประมาณ ไม่ใช่ค่ารับประกัน
"""
import math

MAXG = 10
BASE_HOME, BASE_AWAY = 1.45, 1.15  # ค่าเฉลี่ยประตูต่อทีมแบบกว้างๆ (ใช้เป็นจุดอ้างอิงตอนดึงค่า)
DC_RHO = -0.10  # พารามิเตอร์ Dixon-Coles ปรับแก้สกอร์ต่ำ/เสมอ (0-0, 1-0, 0-1, 1-1)


def _blend(a, b):
    vals = [v for v in (a, b) if v is not None]
    return sum(vals) / len(vals) if vals else None


def _venue_blend(overall, venue, n_venue):
    """ผสมสถิติรวมกับสถิติเฉพาะเหย้า/เยือน (ถ่วงตามจำนวนนัดเหย้า/เยือนที่มี)"""
    if overall is None:
        return venue
    if venue is None or n_venue == 0:
        return overall
    v_w = 0.5 * min(n_venue, 5) / 5
    return (1 - v_w) * overall + v_w * venue


def expected_goals(hf, af, hf_venue=None, af_venue=None, h_rank=None, a_rank=None, base_goals=None):
    """คืน (lambda_home, lambda_away) หรือ None ถ้าข้อมูลไม่พอ"""
    n = min(hf["n"], af["n"])
    if n == 0:
        return None
    h_att_all = _blend(hf["gf_avg"], hf["xg"])
    h_def_all = _blend(hf["ga_avg"], hf["xga"])
    a_att_all = _blend(af["gf_avg"], af["xg"])
    a_def_all = _blend(af["ga_avg"], af["xga"])
    if None in (h_att_all, h_def_all, a_att_all, a_def_all):
        return None

    hv_n = hf_venue["n"] if hf_venue else 0
    av_n = af_venue["n"] if af_venue else 0
    h_att = _venue_blend(h_att_all, _blend(hf_venue["gf_avg"], hf_venue["xg"]) if hv_n else None, hv_n)
    h_def = _venue_blend(h_def_all, _blend(hf_venue["ga_avg"], hf_venue["xga"]) if hv_n else None, hv_n)
    a_att = _venue_blend(a_att_all, _blend(af_venue["gf_avg"], af_venue["xg"]) if av_n else None, av_n)
    a_def = _venue_blend(a_def_all, _blend(af_venue["ga_avg"], af_venue["xga"]) if av_n else None, av_n)

    raw_h = (h_att + a_def) / 2
    raw_a = (a_att + h_def) / 2
    w = 0.45 * n / 5  # น้ำหนักที่ให้สถิติจริง (ที่เหลือดึงเข้าหาค่าเฉลี่ย เพื่อลดความมั่นใจเกินจริง)
    base_h, base_a = base_goals or (BASE_HOME, BASE_AWAY)
    lh = w * raw_h + (1 - w) * base_h
    la = w * raw_a + (1 - w) * base_a

    # ถ่วงอันดับตารางคะแนน (ถ้ามี): ทีมอันดับดีกว่าเล็กน้อย/มาก จะปรับสัดส่วนประตูคาดแบบระมัดระวัง
    if h_rank is not None and a_rank is not None:
        diff = max(-15, min(15, a_rank - h_rank))  # >0 แปลว่าเจ้าบ้านอันดับดีกว่า
        adj = diff * 0.012  # ต่าง 10 อันดับ -> ±12%
        lh *= 1.0 + adj
        la *= 1.0 - adj

    return min(max(lh, 0.3), 4.0), min(max(la, 0.3), 4.0)


def _pois(lam):
    return [math.exp(-lam) * lam ** k / math.factorial(k) for k in range(MAXG + 1)]


def score_matrix(lh, la, rho=DC_RHO):
    ph, pa = _pois(lh), _pois(la)
    m = [[ph[i] * pa[j] for j in range(MAXG + 1)] for i in range(MAXG + 1)]
    if rho:
        m[0][0] *= max(0.0, 1.0 - lh * la * rho)
        m[1][0] *= max(0.0, 1.0 + la * rho)
        m[0][1] *= max(0.0, 1.0 + lh * rho)
        m[1][1] *= max(0.0, 1.0 - rho)
    s = sum(map(sum, m))
    return [[c / s for c in row] for row in m]


def summary(m):
    """ความน่าจะเป็นพื้นฐานจากเมทริกซ์สกอร์"""
    ph = pd = pa = over25 = btts = 0.0
    for i, row in enumerate(m):
        for j, p in enumerate(row):
            if i > j:
                ph += p
            elif i == j:
                pd += p
            else:
                pa += p
            if i + j >= 3:
                over25 += p
            if i > 0 and j > 0:
                btts += p
    return {"p_home": ph, "p_draw": pd, "p_away": pa, "p_over25": over25, "p_btts": btts}


def _parts(shift):
    """เส้นควอเตอร์ (เช่น -0.25) แบ่งเงินเดิมพันครึ่งหนึ่งไปแต่ละเส้นข้างเคียง"""
    if abs(shift * 2 - round(shift * 2)) < 1e-9:
        return [shift]
    return [shift - 0.25, shift + 0.25]


def settle(m, q_fn, shift, odds):
    """คืน (win, push, lose, ev) โดย win/push/lose เป็นความน่าจะเป็นถัวตามส่วนเงินเดิมพัน"""
    parts = _parts(shift)
    win = push = lose = 0.0
    for s in parts:
        for i, row in enumerate(m):
            for j, p in enumerate(row):
                d = q_fn(i, j) + s
                if d > 1e-9:
                    win += p
                elif d < -1e-9:
                    lose += p
                else:
                    push += p
    k = len(parts)
    win, push, lose = win / k, push / k, lose / k
    return win, push, lose, win * (odds - 1) - lose


def _fmt_line(x):
    return "0" if abs(x) < 1e-9 else f"{x:+g}"


def evaluate(m, odds, home, away):
    """ประเมินราคา AH และสูง/ต่ำ

    odds = {"bookmaker": str, "ah": [{"line": L(มุมเจ้าบ้าน), "home": o, "away": o}],
            "ou": [{"line": x, "over": o, "under": o}]}
    พิจารณาเฉพาะเส้นที่ตลาดตั้งใกล้เคียงสมดุล (ความน่าจะเป็นตลาดหลังหักค่าน้ำ 40–60%)
    เพราะเส้นสุดโต่งจะให้ EV สูงลวงจากความคลาดเคลื่อนของโมเดล
    """
    out = {"ah": [], "ou": []}

    def add(kind, label, line, odd, opp, q_fn, shift):
        if not odd or not opp:
            return
        market_p = (1 / odd) / (1 / odd + 1 / opp)
        if not 0.40 <= market_p <= 0.65:
            return
        w, p, l, ev = settle(m, q_fn, shift, odd)
        mc = w / (w + l) if (w + l) else None
        out[kind].append({
            "label": label, "line": line, "odds": odd,
            "model_win": w, "push": p,
            "model_cond": mc,  # โอกาสชนะเมื่อไม่นับเสมอ/คืนทุน
            "fair_odds": round(1.0 / mc, 2) if mc else None,
            "market_cond": market_p, "ev": ev,
        })

    for r in odds.get("ah", []):
        L = r["line"]
        if abs(L) > 2.5:
            continue
        add("ah", f"{home} {_fmt_line(L)}", L, r.get("home"), r.get("away"),
            lambda i, j: i - j, L)
        add("ah", f"{away} {_fmt_line(-L)}", -L, r.get("away"), r.get("home"),
            lambda i, j: j - i, -L)

    for r in odds.get("ou", []):
        x = r["line"]
        add("ou", f"สูง {x:g}", x, r.get("over"), r.get("under"),
            lambda i, j: i + j, -x)
        add("ou", f"ต่ำ {x:g}", x, r.get("under"), r.get("over"),
            lambda i, j: -(i + j), x)

    for kind in out:
        out[kind].sort(key=lambda r: r["ev"], reverse=True)
        out[kind] = out[kind][:6]
    return out


def verdict(ev):
    if ev >= 0.05:
        return "มีแนวโน้มคุ้มค่าตามสถิติ"
    if ev >= 0.02:
        return "เอนเอียงเล็กน้อย"
    return "ไม่มีข้อได้เปรียบชัดเจน ราคาตลาดใกล้เคียงสถิติ"
