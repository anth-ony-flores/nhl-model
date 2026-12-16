"""PWHL game model.

Team strength: weighted ridge regression of each team's regulation xG for and against per game (empty-net shots
excluded), time-decayed, shrunk toward a roster prior instead of the league mean. The roster prior is what
handles expansion and offseason moves: a team's offense prior is the league average plus beta times the excess
individual xG per game of the skaters it dresses (measured wherever they played before). Goalies: goals saved
above expected per xG, shrunk. Game: Poisson regulation scores with tie inflation, then overtime/shootout.
All inputs for a game use only data from before its date (walk-forward)."""
import json
from pathlib import Path
import numpy as np, pandas as pd
from scipy.stats import poisson

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "data"

DEFAULT = {"hl": 25.0, "carry": 0.5, "ridge": 6.0, "beta": 0.8, "k_player": 15.0, "k_goalie": 400.0,
           "home": 0.04, "tie_k": 1.30, "scale": 1.0, "ot_home": 0.52, "en_q": 0.35, "hl_scale": 60}


def load():
    g = pd.read_parquet(D / "games.parquet")
    s = pd.read_parquet(D / "shots_xg.parquet")
    L = pd.read_parquet(D / "lineups.parquet")
    G = pd.read_parquet(D / "goalies.parquet")
    g["date"] = pd.to_datetime(g["date"])
    for x in (L, G):
        x["date"] = pd.to_datetime(x["date"])
    reg = s[(s.period <= 3) & (s.en == 0)]
    tg = reg.groupby(["game_id", "team_id"]).agg(xgf=("xg", "sum"), gf=("goal", "sum")).reset_index()
    return g, s, L, G, tg


class Model:
    def __init__(self, P=None):
        self.P = dict(DEFAULT, **(P or {}))
        self.g, self.s, self.L, self.G, self.tg = load()
        f = self.g[self.g.final].copy()
        # per-team rows: xGF and xGA in regulation
        rows = []
        tg = self.tg.set_index(["game_id", "team_id"])
        for r in f.itertuples():
            for t, o, h in ((r.home_id, r.away_id, 1), (r.away_id, r.home_id, 0)):
                xf = tg.xgf.get((r.game_id, t), 0.0); xa = tg.xgf.get((r.game_id, o), 0.0)
                rows.append((r.game_id, r.date, r.season, t, o, h, xf, xa))
        self.tr = pd.DataFrame(rows, columns=["game_id", "date", "season", "team", "opp", "home", "xgf", "xga"])
        self.f = f
        # individual skater xG by game (shooter), used for player values
        ind = self.s[(self.s.en == 0)].groupby(["game_id", "shooter"]).xg.sum().rename("ixg").reset_index()
        Ls = self.L[self.L.pos != "G"].merge(ind, left_on=["game_id", "player_id"], right_on=["game_id", "shooter"], how="left")
        Ls["ixg"] = Ls["ixg"].fillna(0.0)
        Ls["posg"] = np.where(Ls.pos.str.contains("D", na=False), "D", "F")
        self.Ls = Ls.sort_values("date")
        gs = self.s[(self.s.event != "blocked_shot") & (self.s.en == 0) & self.s.goalie.notna()]
        self.gk = gs.groupby(["game_id", "goalie"]).agg(xga=("xg", "sum"), ga=("goal", "sum")).reset_index().merge(
            self.g[["game_id", "date"]], on="game_id")

    # ---------- player values ----------
    def player_values(self, before):
        P = self.P
        h = self.Ls[self.Ls.date < before]
        if h.empty:
            return {}, 0.0
        age = (before - h.date).dt.days.values
        w = 0.5 ** (age / 365.0)                      # one-year half-life for individual production
        h = h.assign(w=w, wx=w * h.ixg)
        agg = h.groupby(["player_id", "posg"]).agg(wg=("w", "sum"), wx=("wx", "sum")).reset_index()
        pos_mean = h.groupby("posg").apply(lambda x: x.wx.sum() / x.w.sum()).to_dict()
        agg["v"] = (agg.wx + P["k_player"] * agg.posg.map(pos_mean)) / (agg.wg + P["k_player"]) - agg.posg.map(pos_mean)
        return dict(zip(agg.player_id, agg.v)), pos_mean

    def center(self, priors, before):
        """Roster priors are relative: subtract the league average so they move teams apart, not the league level.
        League average = mean prior over every team's most recent lineup before this date (current season)."""
        if not hasattr(self, "_ctr"):
            self._ctr = {}
        h = self.L[(self.L.date < before) & (self.L.pos != "G")]
        if h.empty:
            return priors
        cur = h[h.season == h.season.max()]
        last = cur.sort_values("date").groupby("team_id").game_id.last()
        vals, _ = self.player_values(before)
        lp = [self.P["beta"] * sum(vals.get(p, 0.0) for p in cur[(cur.game_id == gid) & (cur.team_id == t)].player_id)
              for t, gid in last.items()]
        m = float(np.mean(lp)) if lp else 0.0
        return {t: v - m for t, v in priors.items()}

    def roster_prior(self, lineup_ids, vals):
        return float(sum(vals.get(p, 0.0) for p in lineup_ids))

    # ---------- team ratings ----------
    def ratings(self, before, priors):
        """priors: team -> offense prior (xG per game above league average). Returns mu, off, dfn, home."""
        P = self.P
        d = self.tr[self.tr.date < before]
        teams = sorted(set(priors) | set(d.team) | set(d.opp))
        ix = {t: i for i, t in enumerate(teams)}; n = len(teams)
        if d.empty:
            mu = 2.4
            return mu, {t: priors.get(t, 0.0) for t in teams}, {t: 0.0 for t in teams}
        cur = d.season.max()
        gd = d.drop_duplicates("game_id").sort_values("date")
        order = {gid: i for i, gid in enumerate(gd.game_id)}
        age = (len(order) - 1 - d.game_id.map(order).values) / max(1, len(teams) / 2)   # in team-games
        w = 0.5 ** (age / P["hl"]) * np.where(d.season.values == cur, 1.0, P["carry"])
        # y = mu + off[team] + dfn[opp] + home*h ; ridge toward off prior, dfn 0
        m = len(d)
        X = np.zeros((m, 2 * n + 2)); X[:, 0] = 1
        X[np.arange(m), 1 + d.team.map(ix).values] = 1
        X[np.arange(m), 1 + n + d.opp.map(ix).values] = 1
        X[:, -1] = d.home.values
        y = d.xgf.values
        lam = P["ridge"]
        R = np.zeros((2 * n, 2 * n + 2)); r = np.zeros(2 * n)
        for t, i in ix.items():
            R[i, 1 + i] = np.sqrt(lam); r[i] = np.sqrt(lam) * priors.get(t, 0.0)
            R[n + i, 1 + n + i] = np.sqrt(lam)
        sw = np.sqrt(w)
        A = np.vstack([X * sw[:, None], R]); b = np.concatenate([y * sw, r])
        coef, *_ = np.linalg.lstsq(A, b, rcond=None)
        mu = coef[0]
        off = {t: coef[1 + i] for t, i in ix.items()}; dfn = {t: coef[1 + n + i] for t, i in ix.items()}
        self.home_xg = coef[-1]
        return mu, off, dfn

    def goalie_q(self, before):
        P = self.P
        h = self.gk[self.gk.date < before]
        w = 0.5 ** ((before - h.date).dt.days.values / 365.0)
        h = h.assign(wx=w * h.xga, wg=w * h.ga)
        a = h.groupby("goalie").agg(wx=("wx", "sum"), wg=("wg", "sum"))
        # GSAx per xG, shrunk: positive = better than expected
        q = (a.wx - a.wg) / (a.wx + P["k_goalie"] / 10)
        st = self.G[(self.G.start == 1) & (self.G.date < before)].tail(60)
        m = float(st.goalie_id.map(q).fillna(0).mean()) if len(st) else 0.0
        return (q - m).to_dict()

    def scoring_scale(self, before):
        """League goals per xG over recent games (regulation, no empty net), decayed."""
        r = self.s[(self.s.period <= 3) & (self.s.en == 0)].merge(self.g[["game_id", "date"]], on="game_id")
        r = r[r.date < before]
        if r.empty:
            return 1.0
        w = 0.5 ** ((before - r.date).dt.days.values / self.P["hl_scale"])
        return float((w * r.goal).sum() / (w * r.xg).sum())


def game_probs(lh, la, P, max_goals=12):
    """Regulation Poisson with tie inflation; overtime/shootout split; totals include the OT/SO goal."""
    i = np.arange(max_goals + 1)
    M = np.outer(poisson.pmf(i, lh), poisson.pmf(i, la))
    M[np.diag_indices_from(M)] *= P["tie_k"]
    M /= M.sum()
    p_tie = np.trace(M)
    ph_reg = np.tril(M, -1).sum(); pa_reg = np.triu(M, 1).sum()
    # empty net: a one-goal lead late often becomes two; move part of the 1-goal margin mass to 2
    E = M.copy()
    for a in range(max_goals):
        for b in range(max_goals):
            if a - b == 1 and a + 1 <= max_goals:
                q = P["en_q"] * E[a, b]; M[a, b] -= q; M[a + 1, b] += q
            if b - a == 1 and b + 1 <= max_goals:
                q = P["en_q"] * E[a, b]; M[a, b] -= q; M[a, b + 1] += q
    ot_h = P["ot_home"] + 0.5 * (lh - la) / max(lh + la, 0.1) * 0.5
    p_home = ph_reg + p_tie * ot_h
    tot = {}
    tdist = np.zeros(2 * max_goals + 2)
    for a in range(max_goals + 1):
        for b in range(max_goals + 1):
            tdist[a + b + (1 if a == b else 0)] += M[a, b]
    exp_total = float((np.arange(len(tdist)) * tdist).sum())
    for L in [2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5]:
        over = float(tdist[np.arange(len(tdist)) > L].sum()); under = float(tdist[np.arange(len(tdist)) < L].sum())
        tot[f"{L:.1f}"] = {"over": round(over, 4), "under": round(under, 4)}
    # puck line from the margin distribution (OT winners win by 1)
    diff = {}
    for a in range(max_goals + 1):
        for b in range(max_goals + 1):
            k = a - b
            if k == 0:
                diff[1] = diff.get(1, 0) + M[a, b] * ot_h; diff[-1] = diff.get(-1, 0) + M[a, b] * (1 - ot_h)
            else:
                diff[k] = diff.get(k, 0) + M[a, b]
    pl = {"home_-1.5": sum(v for k, v in diff.items() if k >= 2), "away_-1.5": sum(v for k, v in diff.items() if k <= -2)}
    pl["home_+1.5"] = 1 - pl["away_-1.5"]; pl["away_+1.5"] = 1 - pl["home_-1.5"]
    return {"p_home": float(p_home), "p_away": float(1 - p_home), "p_tie": float(p_tie), "exp_total": round(exp_total, 2),
            "totals": tot, "puck_line": {k: round(float(v), 4) for k, v in pl.items()}, "lh": lh, "la": la}
