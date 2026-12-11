#!/usr/bin/env python3
"""Pull competitor ranking data from DataForSEO Labs (Google, US, English) into BigQuery.

COSTS REAL MONEY. Run without --live to see the estimate only.
Credentials: ~/.config/deepdyve/dataforseo, one line "login:api_password" (never printed).
Tables: competitor_history, competitor_pages, competitor_keywords (one snapshot_date per run).

  python3 scripts/load_competitors.py          # estimate, no calls
  python3 scripts/load_competitors.py --live   # call the API and load BigQuery
"""
import argparse
import base64
import datetime as dt
import json
import urllib.request
from pathlib import Path

PROJECT, DATASET = "deepdyve-491623", "searchconsole"
API = "https://api.dataforseo.com/v3/dataforseo_labs/google/{}/live"
CRED = Path.home() / ".config" / "deepdyve" / "dataforseo"
DOMAINS = ["deepdyve.com", "researchgate.net", "sci-hub.se", "academia.edu"]
LIMIT = 1000


def call(endpoint: str, body: dict) -> dict:
    auth = base64.b64encode(CRED.read_text().strip().encode()).decode()
    req = urllib.request.Request(
        API.format(endpoint), data=json.dumps([body]).encode(),
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        task = json.load(resp)["tasks"][0]
    if task["status_code"] != 20000:
        raise SystemExit(f"{endpoint}: {task['status_code']} {task['status_message']}")
    print(f"  {endpoint} {body['target']}: ${task['cost']}")
    return (task.get("result") or [{}])[0] or {}


def organic(item: dict) -> dict:
    m = (item.get("metrics") or {}).get("organic") or {}
    top10 = sum(m.get(k) or 0 for k in ("pos_1", "pos_2_3", "pos_4_10"))
    return {"ranked_keywords": m.get("count") or 0, "top10_keywords": top10, "est_traffic": m.get("etv") or 0}


def pull(snapshot: str, since: str) -> dict:
    history, pages, keywords = [], [], []
    for d in DOMAINS:
        base = {"target": d, "location_code": 2840, "language_code": "en"}
        for it in call("historical_rank_overview", {**base, "date_from": since}).get("items") or []:
            history.append({"snapshot_date": snapshot, "domain": d,
                            "month": f"{it['year']}-{it['month']:02d}-01", **organic(it)})
        res = call("relevant_pages", {**base, "limit": LIMIT, "item_types": ["organic"]})
        for it in res.get("items") or []:
            pages.append({"snapshot_date": snapshot, "domain": d, "total_pages": res.get("total_count"),
                          "url": it.get("page_address"), **organic(it)})
        res = call("ranked_keywords", {**base, "limit": LIMIT, "item_types": ["organic"],
                                       "order_by": ["ranked_serp_element.serp_item.etv,desc"]})
        for it in res.get("items") or []:
            serp = it["ranked_serp_element"]["serp_item"]
            kw = it["keyword_data"]
            keywords.append({"snapshot_date": snapshot, "domain": d, "keyword": kw["keyword"],
                             "search_volume": (kw.get("keyword_info") or {}).get("search_volume"),
                             "position": serp.get("rank_group"), "url": serp.get("url")})
    return {"competitor_history": history, "competitor_pages": pages, "competitor_keywords": keywords}


def load(tables: dict, snapshot: str) -> None:
    from google.cloud import bigquery

    client = bigquery.Client(project=PROJECT)
    for name, rows in tables.items():
        if not rows:
            print(f"{name}: no rows, skipped")
            continue
        table_id = f"{PROJECT}.{DATASET}.{name}"
        try:  # a same-day re-run replaces that snapshot
            client.query(f"DELETE FROM `{table_id}` WHERE snapshot_date = '{snapshot}'").result()
        except Exception:  # noqa: BLE001 - first run, table does not exist
            pass
        client.load_table_from_json(rows, table_id, job_config=bigquery.LoadJobConfig(
            autodetect=True, write_disposition="WRITE_APPEND")).result()
        print(f"{name}: loaded {len(rows):,} rows")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="spend money: call the API and load BigQuery")
    args = ap.parse_args()
    # Published Labs rates: history $0.12 + $0.0012/month; other calls $0.012 + $0.00012/row.
    est = len(DOMAINS) * (0.12 + 13 * 0.0012 + 2 * (0.012 + LIMIT * 0.00012))
    print(f"{len(DOMAINS)} domains, estimated cost about ${est:.2f}")
    if not args.live:
        return
    today = dt.date.today()
    tables = pull(today.isoformat(), today.replace(year=today.year - 1, day=1).isoformat())
    # Keep a local copy first, so a BigQuery failure does not mean paying twice.
    Path(f"competitors_{today}.json").write_text(json.dumps(tables))
    load(tables, today.isoformat())


if __name__ == "__main__":
    main()
