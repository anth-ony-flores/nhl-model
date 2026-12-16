"""Walk-forward backtest of the PWHL model. Usage: python backtest.py [--tune]
Every game is predicted from data before its date only. Tune on the 2024-25 season, test on 2025-26 and
2026-27 (regular season and playoffs). Baselines: constant home win rate, and team points percentage.
Writes pwhl/out/backtest.json and pwhl/out/backtest_games.parquet; --tune also writes pwhl/out/params.json."""
import itertools, json, sys
from pathlib import Path
import numpy as np, pandas as pd
from model import Model, game_probs, DEFAULT

ROOT = Path(__file__).resolve().parent.parent


def predict_all(M, seasons):
    P = M.P
    f = M.f[M.f.season.isin(seasons)].sort_values("date")
    L = M.L
    out = []
    for day, gd in f.groupby("date"):
        vals, _ = M.player_values(day)
        priors = {}
        lus = {}
        for r in gd.itertuples():
            for t in (r.home_id, r.away_id):
                ids = L[(L.game_id == r.game_id) & (L.team_id == t) & (L.pos != "G")].player_id.tolist()
                lus[(r.game_id, t)] = ids
                priors[t] = P["beta"] * M.roster_prior(ids, vals)
        priors = M.center(priors, day)
        mu, off, dfn = M.ratings(day, priors)
        gq = M.goalie_q(day)
        sc = M.scoring_scale(day) * P["scale"]
        for r in gd.itertuples():
            st = M.G[(M.G.game_id == r.game_id) & (M.G.start == 1)]
            gh = st[st.team_id == r.home_id].goalie_id; ga = st[st.team_id == r.away_id].goalie_id
            qh = gq.get(int(gh.iloc[0]), 0.0) if len(gh) else 0.0
            qa = gq.get(int(ga.iloc[0]), 0.0) if len(ga) else 0.0
            # in-game priors for teams with no rating history fall back to roster priors
            oh = off.get(r.home_id, priors.get(r.home_id, 0.0)); oa = off.get(r.away_id, priors.get(r.away_id, 0.0))
            dh = dfn.get(r.home_id, 0.0); da = dfn.get(r.away_id, 0.0)
            xh = max(0.6, mu + oh + da + getattr(M, "home_xg", 0.0) * 0.5 + P["home"])
            xa = max(0.6, mu + oa + dh - getattr(M, "home_xg", 0.0) * 0.5)
            lh = sc * xh * (1 - qa); la = sc * xa * (1 - qh)
            pr = game_probs(lh, la, P)
            out.append({"game_id": r.game_id, "date": r.date, "season": r.season, "playoff": r.playoff,
                        "home": r.home, "away": r.away, "p_home": pr["p_home"], "exp_total": pr["exp_total"],
                        "p_tie": pr["p_tie"], "home_win": int(r.home_goals > r.away_goals),
                        "total": r.home_goals + r.away_goals, "tie_reg": int(r.reg_home == r.reg_away),
                        "over45": pr["totals"]["4.5"]["over"], "over55": pr["totals"]["5.5"]["over"]})
    return pd.DataFrame(out)


def ll(p, y):
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6); y = np.asarray(y, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def baselines(M, df):
    """Constant home rate from prior games; points-percentage log5 from prior games (same season, else 0.5)."""
    f = M.f.sort_values("date")
    hb, pb = [], []
    for r in df.itertuples():
        prior = f[f.date < r.date]
        hb.append(prior.eval("home_goals > away_goals").mean() if len(prior) else 0.55)
        cur = prior[prior.season == r.season]
        def pct(code):
            x = cur[(cur.home == code) | (cur.away == code)]
            if len(x) < 3:
                return 0.5
            w = ((x.home == code) & (x.home_goals > x.away_goals)) | ((x.away == code) & (x.away_goals > x.home_goals))
            return (w.sum() + 2.5) / (len(x) + 5)
        a, b = pct(r.home), pct(r.away)
        p = a * (1 - b) / (a * (1 - b) + b * (1 - a))
        pb.append(min(0.85, max(0.15, p + 0.03)))
    return np.array(hb), np.array(pb)


def score(df):
    return ll(df.p_home, df.home_win)


def main(tune=False):
    P = dict(DEFAULT)
    pp = ROOT / "out" / "params.json"
    if pp.exists() and not tune:
        P.update(json.load(open(pp)))
    if tune:
        M = Model(P)
        best = None
        grid = {"beta": [1.2, 1.8, 2.6], "ridge": [12.0, 25.0, 50.0], "hl": [8.0, 15.0], "carry": [0.6, 0.9]}
        for vals in itertools.product(*grid.values()):
            M.P = dict(P, **dict(zip(grid, vals)))
            s = score(predict_all(M, ["2025"]))
            if best is None or s < best[0]:
                best = (s, dict(zip(grid, vals)))
            print(vals, round(s, 4), flush=True)
        P.update(best[1])
        # distribution: tie inflation and scale on the tuning season
        M.P = P; d = predict_all(M, ["2025"])
        P["tie_k"] = round(float(P["tie_k"] * d.tie_reg.mean() / d.p_tie.mean()), 3)
        P["scale"] = round(float(P["scale"] * d.total.mean() / d.exp_total.mean()), 3)
        json.dump({k: P[k] for k in ["beta", "ridge", "hl", "carry", "tie_k", "scale"]}, open(pp, "w"), indent=1)
        print("tuned", best, "tie_k", P["tie_k"], "scale", P["scale"])
    M = Model(P)
    rep = {}
    allp = []
    for name, seas in (("tune_2024_25", ["2025"]), ("test_2025_26", ["2026"]), ("test_2026_27", ["2027"])):
        d = predict_all(M, seas)
        if d.empty:
            continue
        hb, pb = baselines(M, d)
        rep[name] = {"games": len(d), "model": round(ll(d.p_home, d.home_win), 4), "home_rate": round(ll(hb, d.home_win), 4),
                     "points_pct": round(ll(pb, d.home_win), 4), "accuracy": round(float(((d.p_home > 0.5) == (d.home_win == 1)).mean()), 3),
                     "pred_total": round(float(d.exp_total.mean()), 2), "actual_total": round(float(d.total.mean()), 2),
                     "pred_tie": round(float(d.p_tie.mean()), 3), "actual_tie": round(float(d.tie_reg.mean()), 3)}
        d["phase"] = name; allp.append(d)
    pd.concat(allp).to_parquet(ROOT / "out" / "backtest_games.parquet")
    json.dump({"params": {k: P[k] for k in ["beta", "ridge", "hl", "carry", "tie_k", "scale"]}, "results": rep},
              open(ROOT / "out" / "backtest.json", "w"), indent=1)
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main("--tune" in sys.argv)
