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
import urllib.error
import urllib.request
from pathlib import Path

PROJECT, DATASET = "deepdyve-491623", "searchconsole"
API = "https://api.dataforseo.com/v3/dataforseo_labs/google/{}/live"
CRED = Path.home() / ".config" / "deepdyve" / "dataforseo"
DOMAINS = ["deepdyve.com", "researchgate.net", "academia.edu"]
LIMIT = 1000


def call(endpoint: str, body: dict) -> dict:
    auth = base64.b64encode(CRED.read_text().strip().encode()).decode()
    req = urllib.request.Request(
        API.format(endpoint), data=json.dumps([body]).encode(),
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            task = json.load(resp)["tasks"][0]
    except urllib.error.HTTPError as e:  # DataForSEO explains itself in the body
        try:
            msg = json.load(e).get("status_message")
        except ValueError:
            msg = None
        raise SystemExit(f"{endpoint} {body['target']}: HTTP {e.code}: {msg or e.reason}")
    if task["status_code"] != 20000:
        raise SystemExit(f"{endpoint}: {task['status_code']} {task['status_message']}")
    print(f"  {endpoint} {body['target']}: ${task['cost']}")
    return (task.get("result") or [{}])[0] or {}


def organic(item: dict) -> dict:
    m = (item.get("metrics") or {}).get("organic") or {}
    top10 = sum(m.get(k) or 0 for k in ("pos_1", "pos_2_3", "pos_4_10"))
    return {"ranked_keywords": m.get("count") or 0, "top10_keywords": top10, "est_traffic": m.get("etv") or 0}


def pull(snapshot: str, since: str, domains: list, history_only: bool = False) -> dict:
    history, pages, keywords = [], [], []
    for d in domains:
        base = {"target": d, "location_code": 2840, "language_code": "en"}
        for it in call("historical_rank_overview", {**base, "date_from": since}).get("items") or []:
            history.append({"snapshot_date": snapshot, "domain": d,
                            "month": f"{it['year']}-{it['month']:02d}-01", **organic(it)})
        if history_only:
            continue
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


# Explicit types: autodetect guesses INTEGER when every value is a whole number (e.g. all zeros).
SCHEMAS = {
    "competitor_history": "snapshot_date:DATE,domain:STRING,month:DATE,ranked_keywords:INTEGER,top10_keywords:INTEGER,est_traffic:FLOAT",
    "competitor_pages": "snapshot_date:DATE,domain:STRING,total_pages:INTEGER,url:STRING,ranked_keywords:INTEGER,top10_keywords:INTEGER,est_traffic:FLOAT",
    "competitor_keywords": "snapshot_date:DATE,domain:STRING,keyword:STRING,search_volume:INTEGER,position:INTEGER,url:STRING",
}


def load(tables: dict, snapshot: str, domains: list) -> None:
    from google.cloud import bigquery

    client = bigquery.Client(project=PROJECT)
    for name, rows in tables.items():
        if not rows:
            print(f"{name}: no rows, skipped")
            continue
        table_id = f"{PROJECT}.{DATASET}.{name}"
        try:  # a same-day re-run replaces that snapshot
            client.query(f"DELETE FROM `{table_id}` WHERE snapshot_date = '{snapshot}' AND domain IN UNNEST(@d)",
                         job_config=bigquery.QueryJobConfig(query_parameters=[
                             bigquery.ArrayQueryParameter("d", "STRING", domains)])).result()
        except Exception:  # noqa: BLE001 - first run, table does not exist
            pass
        client.load_table_from_json(rows, table_id, job_config=bigquery.LoadJobConfig(
            schema=[bigquery.SchemaField(*f.split(":")) for f in SCHEMAS[name].split(",")],
            write_disposition="WRITE_APPEND")).result()
        print(f"{name}: loaded {len(rows):,} rows")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="spend money: call the API and load BigQuery")
    ap.add_argument("--only", nargs="+", help="pull just these domains (replaces only their rows for today)")
    ap.add_argument("--history-only", action="store_true", help="only the monthly history (cheap); skip pages and keywords")
    ap.add_argument("--since", help="first month of history, YYYY-MM-DD (default: 1 year ago)")
    args = ap.parse_args()
    domains = args.only or DOMAINS
    today = dt.date.today()
    since = args.since or today.replace(year=today.year - 1, day=1).isoformat()
    months = (today.year - int(since[:4])) * 12 + today.month - int(since[5:7]) + 1
    # Published Labs rates: history $0.12 + $0.0012/month; other calls $0.012 + $0.00012/row.
    est = len(domains) * (0.12 + months * 0.0012 + (0 if args.history_only else 2 * (0.012 + LIMIT * 0.00012)))
    print(f"{len(domains)} domains, estimated cost about ${est:.2f}")
    if not args.live:
        return
    tables = pull(today.isoformat(), since, domains, args.history_only)
    # Keep a local copy first, so a BigQuery failure does not mean paying twice.
    Path(f"competitors_{today}.json").write_text(json.dumps(tables))
    load(tables, today.isoformat(), domains)


if __name__ == "__main__":
    main()
