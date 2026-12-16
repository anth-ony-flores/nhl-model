"""Nightly tracking: model picks vs DraftKings closing lines (ESPN public feed), graded on final scores.
Usage: python track.py 2026-10-24   (run after that day's games finish; safe to rerun)
- tracking/log.csv: one row per finished game (idempotent by game key)
- tracking/summary.json: record by market, strong-edge subset, last 7 days, moneyline log loss
- site/data/record.json: summary + every graded pick, for the Pages site"""
import csv, json, sys, urllib.request
from datetime import date, timedelta
from pathlib import Path
import numpy as np
from picks import norm_odds, make_picks, grade, novig, STRONG, movement, open_picks, profit

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tracking" / "log.csv"
AB = {"LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL", "UTAH": "UTA", "WAS": "WSH", "MON": "MTL",
      "NAS": "NSH", "CLB": "CBJ", "CAL": "CGY", "VEG": "VGK", "LV": "VGK"}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
MKTS = ["su", "ml", "pl", "tot"]
NAMES = {"su": "Straight up", "ml": "Moneyline", "pl": "Puck line", "tot": "Total"}
FIELDS = (["date", "game", "espn_id", "away", "home", "away_score", "home_score", "final_type",
           "model_p_home", "model_total", "away_goalie", "home_goalie",
           "dk_ml_away", "dk_ml_home", "dk_p_home", "dk_pl_home_line", "dk_pl_home_odds", "dk_pl_away_odds",
           "dk_total", "dk_over", "dk_under"]
          + [f"{m}_{k}" for m in MKTS for k in (["pick", "result"] if m == "su" else ["pick", "odds", "edge", "model_p", "market_p", "result", "units", "open_odds", "open_p", "clv"])]
          # picks made from the locked morning projection against DraftKings' opening prices (primary record)
          + ["lock_time", "lock_p_home", "lock_total",
             "dk_open_ml_away", "dk_open_ml_home", "dk_open_total", "dk_open_over", "dk_open_under",
             "dk_open_pl_home_line", "dk_open_pl_home_odds", "dk_open_pl_away_odds"]
          + [f"o_{m}_{k}" for m in MKTS for k in (["pick", "result"] if m == "su" else ["pick", "odds", "edge", "model_p", "market_p", "close_p", "clv", "result", "units"])])


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fix(a):
    return AB.get(a, a)


def read_log():
    return list(csv.DictReader(open(LOG))) if LOG.exists() else []


def write_log(rows):
    LOG.parent.mkdir(exist_ok=True)
    rows = sorted(rows, key=lambda r: (r["date"], r["game"]))
    with open(LOG, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)


def load_lock(day, g):
    lp = ROOT / "out" / f"lock_{day}.json"
    if not lp.exists():
        return None
    return json.load(open(lp))["games"].get(str(g.get("id")))


def add_open(r, lk, p, hs, as_):
    """Fill the o_* fields: picks from the locked projection vs DraftKings' opening line, graded at open odds."""
    lg = {"home": r["home"], "away": r["away"], "p_home": lk["p_home"], "totals": lk["totals"], "puck_line": lk["puck_line"]}
    P, oo, _ = open_picks(lg, p, hs, as_)
    r.update({"lock_time": lk.get("locked"), "lock_p_home": lk["p_home"], "lock_total": lk.get("exp_total")})
    if not P:
        return
    r.update({"dk_open_ml_away": oo["ml"]["away"], "dk_open_ml_home": oo["ml"]["home"], "dk_open_total": oo["total"]["line"],
              "dk_open_over": oo["total"]["over"], "dk_open_under": oo["total"]["under"],
              "dk_open_pl_home_line": oo["spread"]["home"]["line"], "dk_open_pl_home_odds": oo["spread"]["home"]["odds"],
              "dk_open_pl_away_odds": oo["spread"]["away"]["odds"],
              "o_su_pick": P["su"]["pick"], "o_su_result": P["su"]["result"]})
    for m in ("ml", "pl", "tot"):
        x = P.get(m)
        if x:
            for k in ("pick", "odds", "edge", "model_p", "market_p", "close_p", "clv", "result", "units"):
                r[f"o_{m}_{k}"] = x.get(k)


def track(day, board=None, scoreboard=None, summaries=None, locks=None, redo=False):
    """board/scoreboard/summaries/locks can be injected for tests or backfill; otherwise read from disk and ESPN.
    redo=True regrades games already in the log (used to backfill the opening-line fields)."""
    board = board or json.load(open(ROOT / "out" / f"board_{day}.json"))
    games = {(g["away"], g["home"]): g for g in board["games"]}
    sb = scoreboard or get(f"{ESPN}/scoreboard?dates={day.replace('-', '')}")
    existing = {r["game"]: r for r in read_log()}
    added = 0
    for e in sb.get("events", []):
        c = e["competitions"][0]
        if not c["status"]["type"].get("completed"):
            continue
        side = {x["homeAway"]: x for x in c["competitors"]}
        H, A = fix(side["home"]["team"]["abbreviation"]), fix(side["away"]["team"]["abbreviation"])
        g = games.get((A, H))
        key = f"{day} {A}@{H}"
        if g is None or (key in existing and not redo):
            continue
        hs, as_ = int(side["home"]["score"]), int(side["away"]["score"])
        detail = c["status"]["type"].get("detail", "")
        ftype = "SO" if "SO" in detail else ("OT" if "OT" in detail else "REG")
        s = (summaries or {}).get(e["id"]) or get(f"{ESPN}/summary?event={e['id']}")
        pc = s.get("pickcenter") or []
        p = next((x for x in pc if "draftkings" in (x.get("provider") or {}).get("name", "").lower()), pc[0] if pc else None)
        o = norm_odds(p)
        P = grade(make_picks(g, o) if o else {"su": make_picks(g, None)["su"], "ml": None, "pl": None, "tot": None}, hs, as_)
        r = {"date": day, "game": key, "espn_id": e["id"], "away": A, "home": H, "away_score": as_, "home_score": hs,
             "final_type": ftype, "model_p_home": g["p_home"], "model_total": g["exp_total"],
             "away_goalie": (g.get("away_goalie") or {}).get("name"), "home_goalie": (g.get("home_goalie") or {}).get("name"),
             "su_pick": P["su"]["pick"], "su_result": P["su"]["result"]}
        if o:
            r.update({"dk_ml_away": o["ml"]["away"], "dk_ml_home": o["ml"]["home"],
                      "dk_p_home": round(novig(o["ml"]["home"], o["ml"]["away"]), 4) if novig(o["ml"]["home"], o["ml"]["away"]) is not None else "",
                      "dk_pl_home_line": o["spread"]["home"]["line"], "dk_pl_home_odds": o["spread"]["home"]["odds"],
                      "dk_pl_away_odds": o["spread"]["away"]["odds"], "dk_total": o["total"]["line"],
                      "dk_over": o["total"]["over"], "dk_under": o["total"]["under"]})
        MV = movement(p, P) if o else {}
        for m in ("ml", "pl", "tot"):
            x = P.get(m)
            if x:
                for k in ("pick", "odds", "edge", "model_p", "market_p", "result", "units"):
                    r[f"{m}_{k}"] = x[k]
                for k, v in MV.get(m, {}).items():
                    r[f"{m}_{k}"] = v
        lk = (locks or {}).get(str(g.get("id"))) if locks is not None else load_lock(day, g)
        if lk and p:
            add_open(r, lk, p, hs, as_)
        existing[key] = r
        added += 1
    write_log(list(existing.values()))
    summary = summarize(list(existing.values()))
    print(f"{day}: logged {added} new games, {len(existing)} total")
    return summary


def rec(rows, m, strong=False, pre=""):
    W = L = Pu = 0; units = 0.0
    for r in rows:
        if not r.get(f"{pre}{m}_result"):
            continue
        if strong and float(r.get(f"{pre}{m}_edge") or 0) < STRONG:
            continue
        res = r[f"{pre}{m}_result"]
        W += res == "W"; L += res == "L"; Pu += res == "P"
        if m != "su":
            units += float(r.get(f"{pre}{m}_units") or 0)
    n = W + L + Pu
    out = {"w": W, "l": L, "p": Pu, "pct": round(W / (W + L), 4) if W + L else None}
    if m != "su":
        out.update({"units": round(units, 2), "roi": round(units / n, 4) if n else None})
    return out


def rec_all(rows, strong=False, pre=""):
    """Combined record across moneyline, puck line and total (optionally strong-edge picks only)."""
    parts = [rec(rows, m, strong=strong, pre=pre) for m in ("ml", "pl", "tot")]
    W = sum(x["w"] for x in parts); L = sum(x["l"] for x in parts); Pu = sum(x["p"] for x in parts)
    u = round(sum(x["units"] for x in parts), 2); n = W + L + Pu
    return {"w": W, "l": L, "p": Pu, "pct": round(W / (W + L), 4) if W + L else None, "units": u,
            "roi": round(u / n, 4) if n else None}


def clv_stats(rows, m, strong=False, pre=""):
    """Closing line value: how the market moved on the picked side between DraftKings' open and close."""
    v = [float(r[f"{pre}{m}_clv"]) for r in rows if r.get(f"{pre}{m}_clv") not in (None, "")
         and (not strong or float(r.get(f"{pre}{m}_edge") or 0) >= STRONG)]
    if not v:
        return {"n": 0, "avg_pts": None, "beat_close_pct": None}
    return {"n": len(v), "avg_pts": round(100 * sum(v) / len(v), 2),
            "beat_close_pct": round(sum(x > 0 for x in v) / len(v), 4)}


def side_p_su(r, pick_col, p_col):
    """Model win probability of the straight-up pick's side."""
    try:
        ph = float(r[p_col])
    except (KeyError, TypeError, ValueError):
        return None
    return round(ph if r.get(pick_col) == r["home"] else 1 - ph, 4)


def summarize(rows):
    rows = sorted(rows, key=lambda r: (r["date"], r["game"]))
    last = max((r["date"] for r in rows), default=None)
    recent = [r for r in rows if last and r["date"] >= (date.fromisoformat(last) - timedelta(days=6)).isoformat()]
    both = [r for r in rows if r.get("dk_p_home") not in (None, "")]
    def ll(ps, ys):
        p = np.clip(np.array(ps, float), 1e-6, 1 - 1e-6); y = np.array(ys, float)
        return round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 4)
    ys = [int(int(r["home_score"]) > int(r["away_score"])) for r in both]
    S = {"updated": last, "games": len(rows),
         "record": {m: rec(rows, m) for m in MKTS},
         "strong": {m: rec(rows, m, strong=True) for m in ("ml", "pl", "tot")},
         "last7": {m: rec(recent, m) for m in MKTS},
         "logloss": {"games": len(both),
                     "model": ll([float(r["model_p_home"]) for r in both], ys) if both else None,
                     "market": ll([float(r["dk_p_home"]) for r in both], ys) if both else None},
         "rules": "One pick per market per game. Graded against DraftKings closing lines from ESPN's public feed; "
                  "1 unit risked per pick at the closing odds. Strong edge = 3.0 points or more.",
         "clv": {m: clv_stats(rows, m) for m in ("ml", "pl", "tot")},
         "clv_strong": {m: clv_stats(rows, m, strong=True) for m in ("ml", "pl", "tot")},
         "all_picks": rec_all(rows), "strong_all": rec_all(rows, strong=True),
         "names": NAMES}
    # primary record: locked morning projection vs DraftKings' opening line, graded at the opening odds
    orows = [r for r in rows if r.get("o_su_pick")]
    orecent = [r for r in recent if r.get("o_su_pick")]
    ob = [r for r in orows if r.get("dk_open_ml_home") not in (None, "") and novig(r["dk_open_ml_home"], r["dk_open_ml_away"]) is not None
          and r.get("dk_p_home") not in (None, "")]
    oy = [int(int(r["home_score"]) > int(r["away_score"])) for r in ob]
    S["open"] = {"games": len(orows),
                 "record": {m: rec(orows, m, pre="o_") for m in MKTS},
                 "strong": {m: rec(orows, m, strong=True, pre="o_") for m in ("ml", "pl", "tot")},
                 "last7": {m: rec(orecent, m, pre="o_") for m in MKTS},
                 "all_picks": rec_all(orows, pre="o_"), "strong_all": rec_all(orows, strong=True, pre="o_"),
                 "clv": {m: clv_stats(orows, m, pre="o_") for m in ("ml", "pl", "tot")},
                 "clv_strong": {m: clv_stats(orows, m, strong=True, pre="o_") for m in ("ml", "pl", "tot")},
                 "logloss": {"games": len(ob),
                             "model_lock": ll([float(r["lock_p_home"]) for r in ob], oy) if ob else None,
                             "market_open": ll([novig(r["dk_open_ml_home"], r["dk_open_ml_away"]) for r in ob], oy) if ob else None,
                             "market_close": ll([float(r["dk_p_home"]) for r in ob], oy) if ob else None},
                 "rules": "Picks are made from the day's first (morning) projection, locked, against DraftKings' opening "
                          "prices, and graded at those prices, 1 unit per pick. Line movement = closing vig-free probability "
                          "of the picked side minus its opening probability (positive: the market moved toward the pick)."}
    (ROOT / "tracking").mkdir(exist_ok=True)
    json.dump(S, open(ROOT / "tracking" / "summary.json", "w"), indent=1)
    picks = []
    fl = lambda v: float(v) if v not in (None, "") else None
    for r in reversed(rows):
        for m in MKTS:
            if not r.get(f"o_{m}_pick"):
                continue
            e = fl(r.get(f"o_{m}_edge"))
            picks.append({"basis": "open", "date": r["date"], "game": f"{r['away']} at {r['home']}",
                          "final": f"{r['away']} {r['away_score']}, {r['home']} {r['home_score']}" + ("" if r["final_type"] == "REG" else f" ({r['final_type']})"),
                          "market": m, "pick": r[f"o_{m}_pick"], "odds": r.get(f"o_{m}_odds") or None, "edge": e,
                          "strong": e is not None and e >= STRONG, "result": r[f"o_{m}_result"], "units": fl(r.get(f"o_{m}_units")),
                          "clv": fl(r.get(f"o_{m}_clv")), "locked": r.get("lock_time"),
                          "model_p": fl(r.get(f"o_{m}_model_p")) if m != "su" else side_p_su(r, "o_su_pick", "lock_p_home")})
        for m in MKTS:
            if not r.get(f"{m}_pick"):
                continue
            picks.append({"basis": "close", "date": r["date"], "game": f"{r['away']} at {r['home']}",
                          "final": f"{r['away']} {r['away_score']}, {r['home']} {r['home_score']}" + ("" if r["final_type"] == "REG" else f" ({r['final_type']})"),
                          "market": m, "pick": r[f"{m}_pick"], "odds": r.get(f"{m}_odds") or None,
                          "edge": float(r[f"{m}_edge"]) if r.get(f"{m}_edge") else None,
                          "strong": bool(r.get(f"{m}_edge")) and float(r[f"{m}_edge"]) >= STRONG,
                          "result": r[f"{m}_result"], "units": float(r[f"{m}_units"]) if r.get(f"{m}_units") not in (None, "") else None,
                          "open_odds": r.get(f"{m}_open_odds") or None,
                          "clv": float(r[f"{m}_clv"]) if r.get(f"{m}_clv") not in (None, "") else None,
                          "model_p": (float(r[f"{m}_model_p"]) if r.get(f"{m}_model_p") not in (None, "") else None) if m != "su"
                                     else side_p_su(r, "su_pick", "model_p_home")})
    site = ROOT / "site" / "data"
    site.mkdir(parents=True, exist_ok=True)
    json.dump({"summary": S, "picks": picks}, open(site / "record.json", "w"))
    return S


# ---------------- player props (off until out/props_config.json has "picks": true) ----------------
PLOG = ROOT / "tracking" / "props_log.csv"
PFIELDS = ["date", "game", "espn_id", "market", "player", "espn_player_id", "player_id", "team", "line", "pick",
           "odds", "model_p", "market_p", "edge", "strong", "actual", "result", "units"]
PSTAT = {"sog": "S", "goal": "G", "saves": "SV"}   # ESPN boxscore labels (S = shots on goal; SOG there is shootout goals)


def box_stats(summary):
    """ESPN game summary -> {athlete_id: {"S":..,"G":..,"A":..,"SV":..}} for players who dressed."""
    out = {}
    for t in (summary.get("boxscore") or {}).get("players", []):
        for st in t.get("statistics", []):
            lab = st.get("labels") or []
            for a in st.get("athletes", []):
                v = dict(zip(lab, a.get("stats") or []))
                d = out.setdefault(str(a["athlete"]["id"]), {})
                for k in ("S", "G", "A", "SV"):
                    if k in v:
                        try:
                            d[k] = int(float(v[k]))
                        except ValueError:
                            pass
    return out


def track_props(day, props=None, scoreboard=None, summaries=None):
    cfg_p = ROOT / "out" / "props_config.json"
    cfg = json.load(open(cfg_p)) if cfg_p.exists() else {}
    if not cfg.get("picks"):
        print("prop picks are off (out/props_config.json); nothing graded")
        return None
    pp = ROOT / "out" / f"props_{day}.json"
    if props is None and not pp.exists():
        print(f"no {pp.name}")
        return None
    props = props or json.load(open(pp))
    sb = scoreboard or get(f"{ESPN}/scoreboard?dates={day.replace('-', '')}")
    done = {e["id"] for e in sb.get("events", []) if e["competitions"][0]["status"]["type"].get("completed")}
    rows = {(r["date"], r["espn_id"], r["market"], r["espn_player_id"]): r
            for r in (csv.DictReader(open(PLOG)) if PLOG.exists() else [])}
    added = 0
    for g in props["games"]:
        if g.get("espn_id") not in done:
            continue
        s = (summaries or {}).get(g["espn_id"]) or get(f"{ESPN}/summary?event={g['espn_id']}")
        B = box_stats(s)
        for m, lst in g["markets"].items():
            for x in lst:
                if not x.get("lean") or x.get("edge") is None:
                    continue
                key = (day, g["espn_id"], m, x["espn_id"])
                if key in rows:
                    continue
                over = x["lean"] in ("Over", "Yes")
                odds = x["over"] if over else x["under"]
                st = B.get(str(x["espn_id"]))
                if st is None:
                    actual, res, u = "", "V", 0.0          # did not dress: void
                else:
                    actual = st.get("G", 0) + st.get("A", 0) if m == "pts" else st.get(PSTAT[m], 0)
                    L = float(x["line"])
                    if actual == L:
                        res = "P"
                    else:
                        res = "W" if (actual > L) == over else "L"
                    u = 0.0 if res == "P" else (profit(odds) if res == "W" else -1.0)
                mp = x.get("mkt_over")
                rows[key] = {"date": day, "game": f"{g['away']}@{g['home']}", "espn_id": g["espn_id"], "market": m,
                             "player": x["player"], "espn_player_id": x["espn_id"], "player_id": x.get("player_id"),
                             "team": x["team"], "line": x["line"], "pick": x["lean"], "odds": odds,
                             "model_p": x["p_over"] if over else round(1 - x["p_over"], 4),
                             "market_p": mp if over or mp is None else round(1 - mp, 4),
                             "edge": x["edge"], "strong": int(bool(x.get("strong"))), "actual": actual,
                             "result": res, "units": round(u, 4)}
                added += 1
    PLOG.parent.mkdir(exist_ok=True)
    allr = sorted(rows.values(), key=lambda r: (r["date"], r["game"], r["market"], r["player"]))
    with open(PLOG, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PFIELDS, extrasaction="ignore")
        w.writeheader(); w.writerows(allr)
    S = {}
    for m in ("all", "sog", "pts", "goal", "saves"):
        for strong in (False, True):
            rr = [r for r in allr if (m == "all" or r["market"] == m) and (not strong or str(r["strong"]) == "1") and r["result"] in ("W", "L", "P")]
            W = sum(r["result"] == "W" for r in rr); L_ = sum(r["result"] == "L" for r in rr); u = sum(float(r["units"]) for r in rr)
            S[m + ("_strong" if strong else "")] = {"w": W, "l": L_, "p": len(rr) - W - L_, "units": round(u, 2),
                                                     "roi": round(u / len(rr), 4) if rr else None}
    json.dump({"updated": day, "record": S}, open(ROOT / "tracking" / "props_summary.json", "w"), indent=1)
    print(f"props {day}: graded {added} new picks, {len(allr)} total")
    return S


if __name__ == "__main__":
    track(sys.argv[1])
    track_props(sys.argv[1])
