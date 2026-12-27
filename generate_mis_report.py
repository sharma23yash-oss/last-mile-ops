#!/usr/bin/env python3
"""
generate_mis_report.py - Daily MIS Executive Summary (Markdown + HTML).

Loads ./data/*.csv into an in-memory DuckDB, runs the three files in ./sql/
and writes the report to ./reports/. No database server needed.

Run:     python generate_mis_report.py                    # latest date in data
         python generate_mis_report.py --date 2026-12-20  # any earlier date
Needs:   pip install duckdb
"""

import argparse
import datetime as dt
import html
import sys
from pathlib import Path

try:
    import duckdb
except ImportError:
    sys.exit("DuckDB is not installed. Run: pip install duckdb")

ROOT = Path(__file__).resolve().parent
SQL_DIR = ROOT / "sql"
TABLES = ["dark_stores", "riders", "weather_logs", "orders", "rider_shifts"]  # load order

ACTIONS = {
    "Last-mile transit": "Show a longer promise time and tighten the delivery radius",
    "Dark-store packing": "Add a picker at peak; pre-stage fast movers and large baskets",
    "Rider wait": "Book more riders into peak slots; add a bad-weather incentive",
}


def build_db(data_dir, as_of):
    con = duckdb.connect()
    run = lambda name: con.execute((SQL_DIR / name).read_text(encoding="utf-8"))
    run("01_schema_and_indexes.sql")
    for table in TABLES:
        path = data_dir / f"{table}.csv"
        if not path.exists():
            sys.exit(f"Missing {path}. Run: python generate_data.py")
        safe = str(path).replace("'", "''")
        con.execute(f"COPY lm_raw.{table} FROM '{safe}' (HEADER, DELIMITER ',')")
    if as_of:
        con.execute("INSERT INTO lm_raw.report_params VALUES (?)", [as_of])
    run("02_data_cleaning.sql")
    run("03_sla_and_bottleneck_kpis.sql")
    return con


def query(con, sql, params=None):
    cur = con.execute(sql, params or [])
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def num(value, places=1, suffix=""):
    return "-" if value is None else f"{float(value):,.{places}f}{suffix}"


def delta(now, before, places=1, suffix=""):
    if now is None or before is None:
        return "-"
    return f"{float(now) - float(before):+,.{places}f}{suffix}"


def build_report(con):
    """Return (title, summary bullets, sections). Both renderers use this."""
    as_of = query(con, "SELECT as_of_date FROM lm_clean.as_of")[0]["as_of_date"]
    today = query(con, "SELECT * FROM lm_mis.network_daily WHERE order_date = ?", [as_of])
    if not today:
        sys.exit(f"No orders on {as_of}. Pick a date inside the data window.")
    t = today[0]
    top = query(con, "SELECT * FROM lm_mis.top_breaching_stores ORDER BY breach_rank")
    pct = query(con, "SELECT * FROM lm_mis.delivery_percentiles ORDER BY p90_rank")
    cause = query(con, """SELECT * FROM lm_mis.root_cause_split
                          ORDER BY terrain_type, state, cause_rank""")
    weather = query(con, """SELECT * FROM lm_mis.weather_impact
                            ORDER BY terrain_type, breach_pct""")
    stores = query(con, "SELECT * FROM lm_mis.store_productivity ORDER BY oprh_rank, store_id")
    chronic = query(con, """SELECT * FROM lm_mis.breach_persistence
                            ORDER BY chronic_rank, store_id LIMIT 3""")
    dq = query(con, "SELECT * FROM lm_clean.dq_summary")

    changes = [
        f"{delta(t['breach_pct'], t[key], suffix=' pts')} {label}"
        for key, label in (("prev_day_breach_pct", "on the previous day"),
                           ("week_ago_breach_pct", "on the same day last week"))
        if t[key] is not None
    ]
    summary = [
        f"Network SLA breach was {num(t['breach_pct'], suffix='%')} on {t['total_orders']:,} "
        f"orders" + (f" ({', '.join(changes)})." if changes else "."),
    ]
    if top:
        summary.append("Stores to act on today: " + ", ".join(
            f"{s['store_name']} ({num(s['breach_pct'], 0, '%')})" for s in top) + ".")
    hill = [w for w in weather if w["terrain_type"] == "Hilly" and w["weather"] != "Clear"
            and (w["uplift_vs_clear_pts"] or 0) > 0]
    if hill:
        worst = max(hill, key=lambda w: w["breach_pct"])
        summary.append(
            f"Period to date, the worst hill-store condition is "
            f"{worst['weather'].replace('_', ' ')}: {num(worst['breach_pct'], suffix='%')} "
            f"breach, {num(worst['uplift_vs_clear_pts'], suffix=' pts')} above Clear.")

    sections = []

    def add(title, note, headers, rows):
        sections.append({"title": title, "note": note, "headers": headers, "rows": rows})

    add("Headline", f"Report date {as_of}.",
        ["KPI", "Today", "Previous day", "vs previous day", "vs same day last week"],
        [["Orders", num(t["total_orders"], 0), num(t["prev_day_orders"], 0),
          delta(t["total_orders"], t["prev_day_orders"], 0),
          delta(t["total_orders"], t["week_ago_orders"], 0)],
         ["SLA breach %", num(t["breach_pct"]), num(t["prev_day_breach_pct"]),
          delta(t["breach_pct"], t["prev_day_breach_pct"], suffix=" pts"),
          delta(t["breach_pct"], t["week_ago_breach_pct"], suffix=" pts")],
         ["P90 delivery (min)", num(t["p90_mins"]), num(t["prev_day_p90_mins"]),
          delta(t["p90_mins"], t["prev_day_p90_mins"]),
          delta(t["p90_mins"], t["week_ago_p90_mins"])],
         ["Cancellation %", num(t["cancel_pct"]), num(t["prev_day_cancel_pct"]),
          delta(t["cancel_pct"], t["prev_day_cancel_pct"], suffix=" pts"),
          delta(t["cancel_pct"], t["week_ago_cancel_pct"], suffix=" pts")]])

    add("\U0001F6A9 Top 3 breaching dark stores",
        "Ranked on the report date. One day is a small sample: check the 7-day average "
        "before treating a store as a repeat problem.",
        ["#", "Store", "Weather", "Orders", "Breach %", "7-day avg %", "P90 min",
         "No-rider cancels", "Main cause", "Suggested action"],
        [[str(s["breach_rank"]), s["store_name"], str(s["weather"]).replace("_", " "),
          num(s["total_orders"], 0), num(s["breach_pct"]), num(s["breach_pct_7d_avg"]),
          num(s["p90_mins"]), num(s["norider_cancels"], 0), s["primary_cause"] or "-",
          ACTIONS.get(s["primary_cause"], "-")] for s in top])

    add("Delivery time by state and terrain", "Period to date, order placed to delivered.",
        ["State", "Terrain", "Orders", "P50 min", "P90 min", "P95 min", "Breach %"],
        [[r["state"], r["terrain_type"], num(r["delivered_orders"], 0), num(r["p50_mins"]),
          num(r["p90_mins"]), num(r["p95_mins"]), num(r["breach_pct"])] for r in pct])

    causes = ["Dark-store packing", "Rider wait", "Last-mile transit"]
    share = {}
    for r in cause:
        share.setdefault((r["state"], r["terrain_type"]), {})[r["primary_cause"]] = r["share_pct"]
    add("Root cause of SLA breaches",
        "Share of breached orders by the stage furthest over its time budget, period to date.",
        ["State", "Terrain"] + [f"{c} %" for c in causes],
        [[s, tr] + [num(v.get(c, 0)) for c in causes] for (s, tr), v in share.items()])

    queue = query(con, """SELECT * FROM lm_mis.rider_queue
                          ORDER BY terrain_type, hour_band, weather_band""")
    add("Rider queue and shortage",
        "Period to date. Wait runs from packed to dispatched on delivered orders; orders "
        "left unassigned show up as No-rider cancellations.",
        ["Terrain", "Hours", "Weather", "Orders", "Avg wait min", "P90 wait min",
         "No-rider cancel %"],
        [[q["terrain_type"], q["hour_band"], q["weather_band"], num(q["total_orders"], 0),
          num(q["avg_wait_mins"]), num(q["p90_wait_mins"]), num(q["norider_cancel_pct"])]
         for q in queue])

    add("Weather impact", "Period to date.",
        ["Terrain", "Weather", "Orders", "Breach %", "vs Clear (pts)", "Avg transit min",
         "No-rider cancel %"],
        [[w["terrain_type"], w["weather"].replace("_", " "), num(w["total_orders"], 0),
          num(w["breach_pct"]), num(w["uplift_vs_clear_pts"]), num(w["avg_transit_mins"]),
          num(w["norider_cancel_pct"])] for w in weather])

    add("Chronic breachers",
        "Days the store ran 10+ points worse than the network, and how often the next day "
        "was also bad.",
        ["Store", "Bad days", "Repeated next day %"],
        [[c["store_name"], num(c["bad_days"], 0), num(c["repeat_next_day_pct"])]
         for c in chronic])

    add("Rider productivity by dark store",
        "Period to date. OPRH = delivered orders per rider login hour. The synthetic order "
        "volume is low for a dark store, so compare stores with each other, not with "
        "real-world benchmarks.",
        ["Store", "Terrain", "Delivered", "Rider hours", "OPRH", "Idle %"],
        [[s["store_name"], s["terrain_type"], num(s["delivered_orders"], 0),
          num(s["rider_hours"], 0), num(s["oprh"], 2), num(s["idle_pct"])] for s in stores])

    add("Data quality", "Issues caught by the cleaning layer, up to the report date.",
        ["Check", "Rows"], [[d["check_name"], num(d["row_count"], 0)] for d in dq])

    return f"Last-Mile Daily MIS: Punjab, HP, J&K ({as_of})", summary, sections, as_of


DISCLAIMER = "Synthetic portfolio data. Not real Blinkit data."


def to_markdown(title, summary, sections):
    cell = lambda v: str(v).replace("|", "\\|")
    out = [f"# {title}", "", f"_{DISCLAIMER}_", "", "## Executive summary", ""]
    out += [f"- {line}" for line in summary]
    for s in sections:
        out += ["", f"## {s['title']}", "", s["note"], ""]
        out.append("| " + " | ".join(s["headers"]) + " |")
        out.append("|" + "---|" * len(s["headers"]))
        out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in s["rows"]]
    return "\n".join(out) + "\n"


def to_html(title, summary, sections):
    esc = lambda v: html.escape(str(v))
    css = """
    body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:1000px;margin:24px auto;
         padding:0 16px;color:#1c1c1c;line-height:1.45}
    h1{font-size:22px;border-bottom:4px solid #f8cb46;padding-bottom:8px}
    h2{font-size:16px;margin:28px 0 4px}
    .note{color:#666;font-size:13px;margin:0 0 8px}
    .scroll{overflow-x:auto}
    table{border-collapse:collapse;width:100%;font-size:13px}
    th,td{border:1px solid #ddd;padding:6px 8px;text-align:left}
    th{background:#f6f6f6}
    .flag td{background:#fdecea}
    """
    out = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           f"<title>{esc(title)}</title><style>{css}</style></head><body>",
           f"<h1>{esc(title)}</h1><p class='note'>{esc(DISCLAIMER)}</p>",
           "<h2>Executive summary</h2><ul>"]
    out += [f"<li>{esc(line)}</li>" for line in summary]
    out.append("</ul>")
    for s in sections:
        flagged = " class='flag'" if "Top 3" in s["title"] else ""
        out.append(f"<h2>{esc(s['title'])}</h2><p class='note'>{esc(s['note'])}</p>")
        out.append("<div class='scroll'><table><tr>"
                   + "".join(f"<th>{esc(h)}</th>" for h in s["headers"]) + "</tr>")
        out += [f"<tr{flagged}>" + "".join(f"<td>{esc(v)}</td>" for v in row) + "</tr>"
                for row in s["rows"]]
        out.append("</table></div>")
    out.append("</body></html>")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Build the Daily MIS Executive Summary.")
    ap.add_argument("--date", type=dt.date.fromisoformat, help="report date, YYYY-MM-DD")
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "reports")
    args = ap.parse_args()

    con = build_db(args.data_dir, args.date)
    title, summary, sections, as_of = build_report(con)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for ext, render in (("md", to_markdown), ("html", to_html)):
        path = args.out_dir / f"daily_mis_{as_of}.{ext}"
        path.write_text(render(title, summary, sections), encoding="utf-8")
        print(f"Wrote {path}")
    print("\n" + "\n".join(f"- {line}" for line in summary))


if __name__ == "__main__":
    main()
