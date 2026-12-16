"""PWHL data from the league's HockeyTech feed (the one thepwhl.com uses). Usage: python data.py [--refresh]
Writes pwhl/data/: games.parquet (one row per game), shots.parquet (shots on goal, blocked shots and goals with
x/y, shooter, goalie, strength), lineups.parquet (dressed players per game), goalies.parquet (goalie appearances).
Raw responses are cached in pwhl/data/cache/ (finished games never change); --refresh re-pulls the schedule."""
import json, sys, time, urllib.request
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache"
KEY = "key=694cfeed58c932ee&client_code=pwhl&fmt=json"   # public key embedded in thepwhl.com
BASE = "https://lscluster.hockeytech.com/feed/index.php"
# regular seasons and playoffs; preseason excluded
SEASONS = {1: ("2024", 0), 3: ("2024", 1), 5: ("2025", 0), 6: ("2025", 1), 8: ("2026", 0), 9: ("2026", 1), 11: ("2027", 0)}


def get(params, cache=None):
    if cache and cache.exists():
        return json.load(open(cache))
    for i in range(4):
        try:
            req = urllib.request.Request(f"{BASE}?{params}&{KEY}", headers={"User-Agent": "Mozilla/5.0"})
            js = json.load(urllib.request.urlopen(req, timeout=30))
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True); json.dump(js, open(cache, "w"))
            return js
        except Exception:
            time.sleep(2 * (i + 1))
    raise RuntimeError(params)


def seasons_live():
    """Add any season the feed lists that we do not know yet (new seasons appear here)."""
    s = get("feed=modulekit&view=seasons")["SiteKit"]["Seasons"]
    for x in s:
        sid = int(x["season_id"])
        if sid not in SEASONS and "Pre" not in x["season_name"]:
            yr = x["season_name"][:7].split("-")
            SEASONS[sid] = (str(int(yr[0]) + 1) if len(yr) > 1 else yr[0], int(x.get("playoff", 0)))


def strength_at(pens, team, sec):
    """Skaters on ice for team (5 normally) from minor/major penalties in force at elapsed second sec."""
    n = 5
    for p in pens:
        if p["start"] <= sec < p["end"]:
            n += -1 if p["team"] == team else 0
    return max(3, n)


def main(refresh=False):
    seasons_live()
    games, shots, lineups, goalies = [], [], [], []
    for sid, (season, playoff) in sorted(SEASONS.items()):
        sch = get(f"feed=modulekit&view=schedule&season_id={sid}", None if refresh or sid == max(SEASONS) else CACHE / f"schedule_{sid}.json")
        if sid == max(SEASONS) or refresh:
            CACHE.mkdir(parents=True, exist_ok=True); json.dump(sch, open(CACHE / f"schedule_{sid}.json", "w"))
        for g in sch["SiteKit"]["Schedule"]:
            gid = int(g["game_id"]); final = g.get("final") == "1" or str(g.get("status")) == "4"
            row = {"game_id": gid, "season": season, "season_id": sid, "playoff": playoff, "date": g["date_played"],
                   "start_utc": pd.Timestamp(g["GameDateISO8601"]).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "home_id": int(g["home_team"]), "away_id": int(g["visiting_team"]),
                   "home": g.get("home_team_code"), "away": g.get("visiting_team_code"),
                   "home_name": g.get("home_team_city") or g.get("home_team_name"), "away_name": g.get("visiting_team_city") or g.get("visiting_team_name"),
                   "venue": g.get("venue_name"), "final": final, "home_goals": None, "away_goals": None, "ot": 0, "so": 0}
            if not final:
                games.append(row); continue
            c = CACHE / f"g{gid}"
            pxp = get(f"feed=gc&tab=pxpverbose&game_id={gid}", c / "pxp.json")["GC"]["Pxpverbose"]
            gs = get(f"feed=gc&tab=gamesummary&game_id={gid}", c / "summary.json")["GC"]["Gamesummary"]
            row["home_goals"], row["away_goals"] = int(gs["totalGoals"]["home"]), int(gs["totalGoals"]["visitor"])
            periods = [str(p.get("id") or p.get("period_id")) for p in (gs.get("periods") if isinstance(gs.get("periods"), list) else (gs.get("periods") or {}).values())]
            row["so"] = int(str(gs.get("shootout")) in ("1", "True", "true"))
            row["ot"] = int(any(p not in ("1", "2", "3") for p in periods) or row["so"])
            # regulation score from goals in periods 1-3
            reg = {"home": 0, "away": 0}
            pens = []
            for e in pxp:
                per = int(e.get("period_id") or 0)
                t = e.get("time_formatted") or e.get("time") or "0:00"
                mm, ss = (t.split(":")[-2:] if t.count(":") else ("0", "0"))
                sec = (per - 1) * 1200 + int(mm) * 60 + int(ss)
                home = str(e.get("home")) == "1"
                if e["event"] == "penalty" and e.get("penalty_class") in ("Minor", "Major", "Double Minor", "Bench Minor"):
                    dur = {"Minor": 120, "Bench Minor": 120, "Double Minor": 240, "Major": 300}[e["penalty_class"]]
                    pens.append({"team": int(e["team_id"]), "start": sec, "end": sec + dur})
                if e["event"] == "goal" and per <= 3:
                    reg["home" if home else "away"] += 1
                if e["event"] in ("shot", "blocked_shot", "goal"):
                    team = int(e.get("team_id") or e.get("player_team_id") or 0)
                    is_goal = e["event"] == "goal" or str(e.get("quality")) in ("5", "6")
                    if e["event"] == "goal":
                        # a goal is logged twice: as a shot (with shot type and location) and as a goal (with
                        # strength and empty-net flags). Keep the shot row and copy the flags onto it; keep the
                        # goal row only if no matching shot exists.
                        mt = [x for x in shots if x["game_id"] == gid and x["team_id"] == team and x["goal"] == 1
                              and abs(x["sec"] - sec) <= 2 and not x.get("_matched")]
                        if mt:
                            mt[0].update({"_matched": True, "pp": int(str(e.get("power_play")) == "1"),
                                          "sh": int(str(e.get("short_handed")) == "1"), "en": int(str(e.get("empty_net")) == "1")})
                            continue
                    shooter = e.get("goal_player_id") if e["event"] == "goal" else e.get("player_id")
                    shots.append({"game_id": gid, "season": season, "playoff": playoff, "period": per, "sec": sec,
                                  "team_id": team, "home": home, "event": e["event"], "goal": int(is_goal),
                                  "shooter": int(shooter) if shooter else None, "goalie": int(e["goalie_id"]) if e.get("goalie_id") else None,
                                  "x": e.get("x_location"), "y": e.get("y_location"), "shot_type": e.get("shot_type_description"),
                                  "quality": e.get("shot_quality_description"),
                                  "pp": int(str(e.get("power_play")) == "1"), "sh": int(str(e.get("short_handed")) == "1"),
                                  "en": int(str(e.get("empty_net")) == "1")})
            row["reg_home"], row["reg_away"] = reg["home"], reg["away"]
            # strength for every shot from the penalty timeline (goals carry their own flags)
            for s in shots:
                if s["game_id"] == gid:
                    own = strength_at(pens, s["team_id"], s["sec"]); opp_id = row["away_id"] if s["team_id"] == row["home_id"] else row["home_id"]
                    s["skaters_for"], s["skaters_against"] = own, strength_at(pens, opp_id, s["sec"])
            for side, key in (("home", "home_team_lineup"), ("away", "visitor_team_lineup")):
                lu = gs.get(key) or {}
                tid = row[f"{side}_id"]
                for p in lu.get("players", []):
                    lineups.append({"game_id": gid, "season": season, "playoff": playoff, "date": row["date"], "team_id": tid,
                                    "player_id": int(p["player_id"]), "name": f"{p['first_name']} {p['last_name']}",
                                    "pos": p.get("position_str"), "start": int(p.get("start") or 0),
                                    "goals": int(p.get("goals") or 0), "assists": int(p.get("assists") or 0),
                                    "shots": int(p.get("shots") or 0), "shots_on": int(p.get("shots_on") or 0)})
                for p in lu.get("goalies", []):
                    goalies.append({"game_id": gid, "season": season, "playoff": playoff, "date": row["date"], "team_id": tid,
                                    "goalie_id": int(p["player_id"]), "name": f"{p['first_name']} {p['last_name']}",
                                    "start": int(p.get("start") or 0), "seconds": int(p.get("seconds") or 0),
                                    "shots_against": int(p.get("shots_against") or 0), "goals_against": int(p.get("goals_against") or 0)})
            games.append(row)
        print(f"season {sid} ({season}{' playoffs' if playoff else ''}): {sum(1 for r in games if r['season_id'] == sid)} games", flush=True)
    D = ROOT / "data"
    pd.DataFrame(games).to_parquet(D / "games.parquet")
    sh = pd.DataFrame(shots).drop(columns=["_matched"], errors="ignore")
    sh.to_parquet(D / "shots.parquet")
    pd.DataFrame(lineups).to_parquet(D / "lineups.parquet"); pd.DataFrame(goalies).to_parquet(D / "goalies.parquet")
    print("games", len(games), "shots", len(shots), "lineup rows", len(lineups), "goalie rows", len(goalies))


if __name__ == "__main__":
    main("--refresh" in sys.argv)
