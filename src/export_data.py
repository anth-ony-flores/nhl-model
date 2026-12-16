"""Data export for the site's download buttons. Usage: python export_data.py
Writes to site/data/:
  nhl_model_picks.csv   every graded pick (opening-line and closing-line records)
  nhl_model_games.csv   one row per graded game (scores, model, DraftKings open/close prices)
  nhl_model_today.csv   the current board (projections and locked numbers)
  nhl_model_props.csv   today's player props (lines, projections, model and fair odds)
  nhl_model.xlsx        the same three tables plus a Summary sheet whose record is computed by formulas
Formatting: Calibri, navy headers with white text, titles centered across selection (no merged cells),
black formulas, green cross-sheet references."""
import csv, json
from datetime import datetime
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
NAVY = PatternFill("solid", fgColor="1F3864")
HEAD = Font(name="Calibri", bold=True, color="FFFFFF")
BASE = Font(name="Calibri")
GREEN = Font(name="Calibri", color="008000")
TITLE = Font(name="Calibri", bold=True, size=14)
NOTE = Font(name="Calibri", italic=True, color="595959")
MKT = {"su": "Straight up", "ml": "Moneyline", "pl": "Puck line", "tot": "Total"}
BASIS = {"open": "Opening line (primary)", "close": "Closing line"}


def num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def odds(v):
    """American odds as a whole number (CSV shows 140, not 140.0)."""
    x = num(v)
    return int(round(x)) if x is not None else None


def fair(p):
    """Fair (no-vig) American odds for probability p."""
    if p is None or not 0 < p < 1:
        return None
    return round(-100 * p / (1 - p)) if p >= 0.5 else round(100 * (1 - p) / p)


def fair_f(col):
    """Excel formula for fair American odds from the probability in column `col` of the same row ({r})."""
    c = f"{col}{{r}}"
    return f'=IF({c}="","",IF({c}>=0.5,ROUND(-100*{c}/(1-{c}),0),ROUND(100*(1-{c})/{c},0)))'


def picks_rows(rec):
    rows = []
    for p in rec.get("picks", []):
        mp = num(p.get("model_p"))
        rows.append([p["date"], p["game"], p.get("final"), BASIS.get(p.get("basis", "close"), p.get("basis")),
                     MKT.get(p["market"], p["market"]), p["pick"], odds(p.get("odds")), mp, (fair(mp), fair_f("H")),
                     round(100 * p["edge"], 2) if p.get("edge") is not None else None,
                     "Yes" if p.get("strong") else "No", p.get("result"), num(p.get("units")),
                     round(100 * p["clv"], 2) if p.get("clv") is not None else None, p.get("locked")])
    return ["Date", "Game", "Final", "Basis", "Market", "Pick", "Odds", "Model P", "Fair odds", "Edge (pts)", "Strong", "Result",
            "Units", "Line move (pts)", "Locked"], rows


GAME_COLS = [("date", "Date"), ("game", "Game"), ("away", "Away"), ("home", "Home"), ("away_score", "Away score"),
             ("home_score", "Home score"), ("final_type", "Final type"), ("away_goalie", "Away goalie"),
             ("home_goalie", "Home goalie"), ("lock_time", "Locked"), ("lock_p_home", "Locked P(home)"),
             ("lock_total", "Locked exp. total"), ("_fair_home", "Fair ML home (locked)"), ("_fair_away", "Fair ML away (locked)"), ("model_p_home", "Final P(home)"), ("model_total", "Final exp. total"),
             ("dk_open_ml_away", "DK open ML away"), ("dk_open_ml_home", "DK open ML home"),
             ("dk_ml_away", "DK close ML away"), ("dk_ml_home", "DK close ML home"),
             ("dk_open_pl_home_line", "DK open PL home line"), ("dk_open_pl_home_odds", "DK open PL home odds"),
             ("dk_open_pl_away_odds", "DK open PL away odds"), ("dk_pl_home_line", "DK close PL home line"),
             ("dk_pl_home_odds", "DK close PL home odds"), ("dk_pl_away_odds", "DK close PL away odds"),
             ("dk_open_total", "DK open total"), ("dk_open_over", "DK open over"), ("dk_open_under", "DK open under"),
             ("dk_total", "DK close total"), ("dk_over", "DK close over"), ("dk_under", "DK close under")]


def games_rows():
    p = ROOT / "tracking" / "log.csv"
    if not p.exists():
        return [h for _, h in GAME_COLS], []
    out = []
    for r in csv.DictReader(open(p)):
        row = []
        lp = num(r.get("lock_p_home"))
        for k, _ in GAME_COLS:
            if k == "_fair_home":
                row.append((fair(lp), fair_f("K"))); continue
            if k == "_fair_away":
                row.append((fair(1 - lp) if lp is not None else None, '=IF(K{r}="","",IF(1-K{r}>=0.5,ROUND(-100*(1-K{r})/K{r},0),ROUND(100*K{r}/(1-K{r}),0)))')); continue
            v = r.get(k, "")
            row.append(num(v) if k not in ("date", "game", "away", "home", "final_type", "away_goalie", "home_goalie", "lock_time") and num(v) is not None else (v or None))
        out.append(row)
    out.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [h for _, h in GAME_COLS], out


def today_rows(board):
    """Board with model probabilities and their fair (no-vig) odds. In Excel the fair odds are formulas of the
    probability columns; the fair total is the half-goal line where the model's over/under is closest to 50/50."""
    hdr = ["Date", "Puck drop (MST)", "Away", "Home", "Away goalie", "Away goalie basis", "Home goalie", "Home goalie basis",
           "P(away)", "P(home)", "Fair ML away", "Fair ML home", "OT chance", "Proj away", "Proj home", "Exp. total",
           "P(over 5.5)", "Fair over 5.5", "Fair under 5.5", "P(over 6.5)", "Fair over 6.5", "Fair under 6.5",
           "Fair total line", "P(over fair line)", "Fair over (fair line)", "Fair under (fair line)",
           "P(home -1.5)", "Fair home -1.5", "Fair away +1.5", "P(away -1.5)", "Fair away -1.5", "Fair home +1.5",
           "Locked", "Locked P(home)", "Locked fair ML home", "Locked exp. total"]
    U = lambda col: f'=IF({col}{{r}}="","",IF(1-{col}{{r}}>=0.5,ROUND(-100*(1-{col}{{r}})/{col}{{r}},0),ROUND(100*{col}{{r}}/(1-{col}{{r}}),0)))'
    out = []
    for g in board.get("games", []):
        t = datetime.strptime(g["start_utc"], "%Y-%m-%dT%H:%M:%SZ")
        mst = (t.hour - 7) % 24
        lk = g.get("lock") or {}
        T = g["totals"]
        halves = sorted((k for k in T if k.endswith(".5")), key=lambda k: abs(T[k]["over"] - 0.5))
        fl = halves[0] if halves else None
        o55, o65, ofl = T.get("5.5", {}).get("over"), T.get("6.5", {}).get("over"), T[fl]["over"] if fl else None
        ph15, pa15 = g["puck_line"].get("home_-1.5"), g["puck_line"].get("away_-1.5")
        lp = lk.get("p_home")
        out.append([board["date"], f"{mst % 12 or 12}:{t.minute:02d} {'AM' if mst < 12 else 'PM'}", g["away"], g["home"],
                    g["away_goalie"]["name"], g["away_goalie"].get("basis"), g["home_goalie"]["name"], g["home_goalie"].get("basis"),
                    g["p_away"], g["p_home"], (fair(g["p_away"]), fair_f("I")), (fair(g["p_home"]), fair_f("J")),
                    g["p_ot"], g["proj_away"], g["proj_home"], g["exp_total"],
                    o55, (fair(o55), fair_f("Q")), (fair(1 - o55) if o55 is not None else None, U("Q")),
                    o65, (fair(o65), fair_f("T")), (fair(1 - o65) if o65 is not None else None, U("T")),
                    float(fl) if fl else None, ofl, (fair(ofl), fair_f("X")), (fair(1 - ofl) if ofl is not None else None, U("X")),
                    ph15, (fair(ph15), fair_f("AA")), (fair(1 - ph15) if ph15 is not None else None, U("AA")),
                    pa15, (fair(pa15), fair_f("AD")), (fair(1 - pa15) if pa15 is not None else None, U("AD")),
                    lk.get("locked"), lp, (fair(lp), fair_f("AH")), lk.get("exp_total")])
    return hdr, out


PROP_MKT = {"sog": "Shots on goal", "pts": "Points", "goal": "Anytime goal", "saves": "Goalie saves"}


def props_rows(pj):
    """Today's player props with DraftKings lines: model projection, probabilities, fair odds (formulas of the
    model probability) and the market's vig-free probability. Anytime goal has a single price, so its market
    probability keeps the vig."""
    hdr = ["Date", "Game", "Market", "Player", "Team", "Opp", "Line", "Over odds", "Under odds", "Open line",
           "Over open", "Under open", "Proj", "Model P(over)", "Model P(under)", "Fair over", "Fair under",
           "Market P(over)", "Edge (pts)", "Lean", "Strong", "Odds updated"]
    out = []
    for g in pj.get("games", []):
        game = f"{g['away']} at {g['home']}"
        for mk, rows in (g.get("markets") or {}).items():
            for r in rows:
                po = num(r.get("p_over"))
                out.append([pj.get("date"), game, PROP_MKT.get(mk, mk), r.get("player"), r.get("team"), r.get("opp"),
                            num(r.get("line")), odds(r.get("over")), odds(r.get("under")), num(r.get("open_line")),
                            odds(r.get("over_open")), odds(r.get("under_open")), num(r.get("mean")), po,
                            (round(1 - po, 4) if po is not None else None, "=IF(N{r}=\"\",\"\",1-N{r})"),
                            (fair(po), fair_f("N")), (fair(1 - po) if po is not None else None, fair_f("O")),
                            num(r.get("mkt_over")), round(100 * r["edge"], 2) if r.get("edge") is not None else None,
                            r.get("lean"), "Yes" if r.get("strong") else "No", r.get("updated")])
    return hdr, out


def write_csv(path, hdr, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f); w.writerow(hdr)
        w.writerows([[v[0] if isinstance(v, tuple) else v for v in r] for r in rows])


def sheet(ws, title, note, hdr, rows, fmts):
    ws["A1"] = title; ws["A1"].font = TITLE
    for c in range(1, len(hdr) + 1):   # center the title across the table width (no merged cells)
        ws.cell(1, c).alignment = Alignment(horizontal="centerContinuous")
    ws["A2"] = note; ws["A2"].font = NOTE
    for c, h in enumerate(hdr, 1):
        x = ws.cell(4, c, h); x.fill = NAVY; x.font = HEAD; x.alignment = Alignment(horizontal="center", wrap_text=True)
    for i, r in enumerate(rows, 5):
        for c, v in enumerate(r, 1):
            x = ws.cell(i, c, v[1].replace("{r}", str(i)) if isinstance(v, tuple) else v); x.font = BASE
            if hdr[c - 1] in fmts:
                x.number_format = fmts[hdr[c - 1]]
    ws.freeze_panes = "A5"
    for c, h in enumerate(hdr, 1):
        w = max([len(str(h))] + [len(str(r[c - 1][0] if isinstance(r[c - 1], tuple) else r[c - 1])) for r in rows[:300] if r[c - 1] is not None])
        ws.column_dimensions[get_column_letter(c)].width = min(max(9, w + 2), 34)
    if rows:
        ws.auto_filter.ref = f"A4:{get_column_letter(len(hdr))}{4 + len(rows)}"


def summary(ws, n):
    """Record by basis and market, computed with formulas from the Picks sheet."""
    last = 4 + max(n, 1)
    col = lambda L: f"Picks!${L}$5:${L}${last}"
    B, M, E, R, U, V = col("D"), col("E"), col("J"), col("L"), col("M"), col("N")
    hdr = ["Basis", "Market", "Picks", "W", "L", "P", "Win %", "Units", "ROI", "Strong W", "Strong L", "Strong units",
           "Avg line move (pts)", "Moved toward pick %"]
    ws["A1"] = "NHL model record"; ws["A1"].font = TITLE
    for c in range(1, len(hdr) + 1):
        ws.cell(1, c).alignment = Alignment(horizontal="centerContinuous")
    ws["A2"] = ("Computed from the Picks sheet (green references). Opening line: picks from the locked morning projection "
                "vs DraftKings' opening prices, graded at those prices, 1 unit each. Strong = edge of 3.0 pts or more. "
                "Line move = market move toward (+) or against (-) the pick from open to close.")
    ws["A2"].font = NOTE
    for c, h in enumerate(hdr, 1):
        x = ws.cell(4, c, h); x.fill = NAVY; x.font = HEAD; x.alignment = Alignment(horizontal="center", wrap_text=True)
    i = 5
    for b in ("open", "close"):
        for m in ("su", "ml", "pl", "tot"):
            bs, ms = BASIS[b], MKT[m]
            ws.cell(i, 1, bs); ws.cell(i, 2, ms)
            k = f'{B},$A{i},{M},$B{i}'
            f = {3: f'=COUNTIFS({k},{R},"<>")', 4: f'=COUNTIFS({k},{R},"W")', 5: f'=COUNTIFS({k},{R},"L")',
                 6: f'=COUNTIFS({k},{R},"P")', 7: f'=IFERROR(D{i}/(D{i}+E{i}),0)'}
            if m != "su":
                f.update({8: f'=SUMIFS({U},{k})', 9: f'=IFERROR(H{i}/C{i},0)',
                          10: f'=COUNTIFS({k},{R},"W",{E},">=3")', 11: f'=COUNTIFS({k},{R},"L",{E},">=3")',
                          12: f'=SUMIFS({U},{k},{E},">=3")',
                          13: f'=IFERROR(AVERAGEIFS({V},{k},{V},"<>"),0)',
                          14: f'=IFERROR(COUNTIFS({k},{V},">0")/COUNTIFS({k},{V},"<>"),0)'})
            for c in range(1, 15):
                x = ws.cell(i, c)
                if c in f:
                    x.value = f[c]
                x.font = GREEN if c in f and "Picks!" in str(f[c]) else BASE
            for c, fm in {7: "0.0%", 8: "+0.00;-0.00;-", 9: "+0.0%;-0.0%;-", 12: "+0.00;-0.00;-", 13: "+0.00;-0.00;-", 14: "0.0%"}.items():
                ws.cell(i, c).number_format = fm
            i += 1
    for c, w in enumerate([24, 13, 8, 7, 7, 6, 9, 9, 9, 10, 10, 12, 14, 14], 1):
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = "A5"


def main():
    rec = json.load(open(DATA / "record.json")) if (DATA / "record.json").exists() else {"picks": []}
    board = json.load(open(DATA / "board.json")) if (DATA / "board.json").exists() else {"games": []}
    ph, pr = picks_rows(rec); gh, gr = games_rows(); th, tr = today_rows(board)
    write_csv(DATA / "nhl_model_picks.csv", ph, pr)
    write_csv(DATA / "nhl_model_games.csv", gh, gr)
    write_csv(DATA / "nhl_model_today.csv", th, tr)
    pj = json.load(open(DATA / "props.json")) if (DATA / "props.json").exists() else {"games": []}
    prh, prr = props_rows(pj)
    write_csv(DATA / "nhl_model_props.csv", prh, prr)
    wb = Workbook()
    summary(wb.active, len(pr)); wb.active.title = "Summary"
    sheet(wb.create_sheet("Picks"), "Every graded pick",
          "Newest first. Basis: opening line (primary record) or closing line (latest projection, for comparison).",
          ph, pr, {"Odds": "+0;-0", "Model P": "0.0%", "Fair odds": "+0;-0", "Edge (pts)": "+0.0;-0.0", "Units": "+0.00;-0.00;0.00", "Line move (pts)": "+0.00;-0.00;0.00"})
    pct = {h: "0.0%" for h in ("Locked P(home)", "Final P(home)")}
    pct.update({"Fair ML home (locked)": "+0;-0", "Fair ML away (locked)": "+0;-0"})
    sheet(wb.create_sheet("Games"), "Graded games", "DraftKings prices from ESPN's public feed (American odds).", gh, gr, pct)
    tp = {h: "0.0%" for h in th if h.startswith("P(") or h in ("OT chance", "Locked P(home)")}
    tp.update({h: "+0;-0" for h in th if "Fair" in h and "line" not in h.split("(")[0]})
    tp["Fair total line"] = "0.0"
    sheet(wb.create_sheet("Today"), f"Board for {board.get('date', '')}",
          f"Generated {board.get('generated', '')}. Fair odds = the model's probability as no-vig American odds (formulas of the P columns). "
          "Data: MoneyPuck.com; injuries: ESPN.", th, tr, tp)
    pf = {"Model P(over)": "0.0%", "Model P(under)": "0.0%", "Market P(over)": "0.0%", "Fair over": "+0;-0", "Fair under": "+0;-0",
          "Over odds": "+0;-0", "Under odds": "+0;-0", "Over open": "+0;-0", "Under open": "+0;-0", "Edge (pts)": "+0.0;-0.0", "Proj": "0.00"}
    sheet(wb.create_sheet("Props"), f"Player props for {pj.get('date', '')}",
          "Players with a DraftKings line (via ESPN). Projections, not picks: prop picks stay off until validated. "
          "Fair odds = the model's probability as no-vig American odds (formulas of the P columns). Anytime goal: market P keeps the vig.",
          prh, prr, pf)
    for ws in wb.worksheets:
        ws.sheet_view.showGridLines = False
    wb.save(DATA / "nhl_model.xlsx")
    print(f"export: {len(pr)} picks, {len(gr)} games, {len(tr)} board rows, {len(prr)} props")


if __name__ == "__main__":
    main()
