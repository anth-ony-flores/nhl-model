"""PWHL expected goals. Fit on shots on goal and goals (missed shots are not in the feed), excluding empty-net
goals and shootouts. Features: distance and angle to the attacked net, shot type, strength state, rebound
(team shot within 3 s), overtime. Logistic regression with distance splines.
Writes pwhl/data/shots_xg.parquet (every shot event with xg; blocked shots get 0) and pwhl/out/xg_report.json."""
import json
from pathlib import Path
import numpy as np, pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import SplineTransformer

ROOT = Path(__file__).resolve().parent.parent
FT = 3.0                       # feed coordinates: 600 x 300 image of a 200 x 85 ft rink, so 3 units per foot
NETS = {1: (33.0, 150.0), 0: (567.0, 150.0)}   # goal lines 11 ft from the end boards; key: attacking left net?


def features(s):
    s = s.sort_values(["game_id", "sec"]).copy()
    # attacked net: the side where the team's shots cluster in that game and period
    side = s.groupby(["game_id", "period", "team_id"]).x.transform("median")
    left = (side < 300).astype(int)
    gx = np.where(left == 1, NETS[1][0], NETS[0][0])
    dx = np.abs(s.x - gx) / FT; dy = (s.y - 150.0) / FT
    s["dist"] = np.sqrt(dx ** 2 + dy ** 2)
    s["angle"] = np.degrees(np.arctan2(np.abs(dy), np.maximum(dx, 0.1)))
    s["behind"] = (np.where(left == 1, s.x < gx, s.x > gx)).astype(int)
    prev_t = s.groupby(["game_id", "team_id"]).sec.shift(1)
    s["rebound"] = ((s.sec - prev_t) <= 3).fillna(False).astype(int)
    s["pp"] = ((s.skaters_for > s.skaters_against) | (s.pp == 1)).astype(int)
    s["shs"] = ((s.skaters_for < s.skaters_against) | (s.sh == 1)).astype(int)
    s["ot"] = (s.period >= 4).astype(int)
    s["typ"] = s.shot_type.fillna("Other").replace({"": "Other"})
    return s


TYPES = ["Wrist", "Snap", "Slap", "Backhand", "Tip", "Deflection", "Wraparound"]


def design(s, spl=None):
    if spl is None:
        spl = SplineTransformer(n_knots=6, degree=3, include_bias=False).fit(s[["dist"]].clip(0, 80))
    X = [spl.transform(s[["dist"]].clip(0, 80)), s[["angle"]].values / 90, (s[["angle"]].values / 90) ** 2,
         s[["behind", "rebound", "pp", "shs", "ot"]].values]
    X += [(s.typ == t).astype(int).values[:, None] for t in TYPES]
    return np.hstack(X), spl


def main():
    s = features(pd.read_parquet(ROOT / "data" / "shots.parquet"))
    fit = s[(s.event != "blocked_shot") & (s.en == 0)]
    rep = {}
    # out-of-sample check: each season predicted from the seasons before it
    for test in ["2025", "2026", "2027"]:
        tr, te = fit[fit.season < test], fit[fit.season == test]
        if te.empty: continue
        Xtr, spl = design(tr); Xte, _ = design(te, spl)
        m = LogisticRegression(C=1.0, max_iter=2000).fit(Xtr, tr.goal)
        p = np.clip(m.predict_proba(Xte)[:, 1], 1e-4, 1 - 1e-4); base = tr.goal.mean()
        ll = lambda q: float(-np.mean(te.goal * np.log(q) + (1 - te.goal) * np.log(1 - q)))
        rep[test] = {"shots": int(len(te)), "goals": int(te.goal.sum()), "xg": round(float(p.sum()), 1),
                     "logloss_model": round(ll(p), 4), "logloss_base_rate": round(ll(np.full(len(te), base)), 4)}
    X, spl = design(fit); m = LogisticRegression(C=1.0, max_iter=2000).fit(X, fit.goal)
    s["xg"] = 0.0
    on = (s.event != "blocked_shot")
    Xa, _ = design(s[on], spl); s.loc[on, "xg"] = m.predict_proba(Xa)[:, 1]
    s.loc[s.en == 1, "xg"] = 0.0     # empty-net goals handled by the game model
    s.to_parquet(ROOT / "data" / "shots_xg.parquet")
    rep["all"] = {"shots_fit": int(len(fit)), "goals": int(fit.goal.sum()), "xg": round(float(s.loc[fit.index, "xg"].sum()), 1)}
    json.dump(rep, open(ROOT / "out" / "xg_report.json", "w"), indent=1)
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
