# Databricks notebook source
# MAGIC %md
# MAGIC # 04 · Superhuman Docs push
# MAGIC Copies each open deal's MEDDPICC state from Salesforce into the **Deal Reviews** doc, so managers
# MAGIC review deals without opening Salesforce. It reads Salesforce (not Databricks) so the page shows
# MAGIC what the rep accepted, edited or rejected, not only what the AI suggested.
# MAGIC
# MAGIC Run it after `03_salesforce_writeback`, and again after a rep reviews suggestions.
# MAGIC Rows upsert by `Key`, so rerunning never creates duplicates. The doc never writes back.

# COMMAND ----------

dbutils.widgets.text("sf_domain", "", "Salesforce My Domain")
dbutils.widgets.text("sf_client_id", "", "Consumer key")
dbutils.widgets.text("sf_client_secret", "", "Consumer secret")
dbutils.widgets.text("docs_token", "", "Superhuman Docs API token")
dbutils.widgets.text("docs_doc_id", "", "Deal Reviews doc ID (after _d in its URL)")

# COMMAND ----------

import requests, time

missing = [w for w in ("sf_domain", "sf_client_id", "sf_client_secret", "docs_token", "docs_doc_id")
           if not dbutils.widgets.get(w).strip()]
if missing:
    raise ValueError(f"Fill in these widgets at the top of the notebook, then Run all again: {', '.join(missing)}")

DOMAIN = dbutils.widgets.get("sf_domain").strip().replace("https://", "").rstrip("/")
resp = requests.post(f"https://{DOMAIN}/services/oauth2/token", timeout=30, data={
    "grant_type": "client_credentials",
    "client_id": dbutils.widgets.get("sf_client_id").strip(),
    "client_secret": dbutils.widgets.get("sf_client_secret").strip(),
})
if resp.status_code != 200:
    print(resp.status_code, resp.text)
resp.raise_for_status()
INSTANCE = resp.json()["instance_url"]
SF = {"Authorization": f"Bearer {resp.json()['access_token']}"}
API = f"{INSTANCE}/services/data/v62.0"

def soql(q):
    out, url, params = [], f"{API}/query", {"q": q}
    while url:
        r = requests.get(url, headers=SF, params=params, timeout=60)
        if r.status_code != 200:
            raise Exception(f"{r.status_code}: {r.text}")
        page = r.json()
        out += page["records"]
        nxt = page.get("nextRecordsUrl")
        url, params = (f"{INSTANCE}{nxt}" if nxt else None), None
    return out

# COMMAND ----------

# MAGIC %md
# MAGIC ## Read the deals and elements from Salesforce
# MAGIC The evidence subquery takes the newest, most confident record as the element's best quote.

# COMMAND ----------

ORDER = {"Metrics": 1, "Economic Buyer": 2, "Decision Criteria": 3, "Decision Process": 4,
         "Paper Process": 5, "Identify Pain": 6, "Champion": 7, "Competition": 8}

deals = soql("""
  SELECT Id, Name, Account.Name, Owner.Name, StageName, MEDDPICC_Score__c, MEDDPICC_Top_Gaps__c,
         MEDDPICC_Risk__c, MEDDPICC_Score_Updated__c
  FROM Opportunity WHERE IsClosed = false AND MEDDPICC_Score_Updated__c != null""")

elements = soql("""
  SELECT Element__c, External_Key__c, Status__c, Confirmed_Value__c, AI_Suggested_Status__c,
         AI_Suggested_Value__c, AI_Element_Score__c, AI_Risk_Flag__c, Suggestion_State__c,
         AI_Last_Run__c, Opportunity__r.Name,
         (SELECT Quote__c, Source_Link__c, Signal__c, Confidence__c FROM Evidence__r
          ORDER BY Occurred_At__c DESC LIMIT 50)
  FROM MEDDPICC_Element__c WHERE Opportunity__r.IsClosed = false""")

print(f"{len(deals)} deals, {len(elements)} elements")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Upsert into the doc
# MAGIC Column IDs come from the Deal Reviews doc. IDs don't change when a column is renamed;
# MAGIC if you rebuild the doc, copy the new IDs from the table's column settings.

# COMMAND ----------

DOC = dbutils.widgets.get("docs_doc_id").strip()
DOCS = {"Authorization": f"Bearer {dbutils.widgets.get('docs_token').strip()}"}
BASE = f"https://coda.io/apis/v1/docs/{DOC}/tables"

DEALS_TABLE = "grid-UhmUgfye9v"
DEAL_COLS = {"Deal": "c-teuDSLKBhi", "Account": "c-LHJNI8Rbqz", "Owner": "c-dsXV2yZbvf",
             "Stage": "c-mG5gzFM3Md", "Score": "c-8vTRm1qMSa", "Top gaps": "c-utZzshx9mR",
             "Risk": "c--klrLN_v-A", "Updated": "c-qrfY6YQFf3", "Salesforce": "c-jOSseuMJA7",
             "Key": "c-3enwkyfeui"}

ELEMENTS_TABLE = "grid-j7BMwAQ01O"
EL_COLS = {"Element": "c-vdIWhlehF6", "Deal": "c-M1HnZsizgt", "Order": "c-1UQTZi2gB_",
           "Score": "c-gfOOTlnfnk", "AI suggestion": "c-5dDwEUzgpM", "Rep status": "c-hnN1ssmxcP",
           "Review state": "c-ylpC9cetnL", "Confirmed value": "c-qHvACzvdqD", "AI value": "c-KYinCGoCKp",
           "Best quote": "c-yqWSHmFV_s", "Source link": "c-Zem0VLlq_w", "Risk": "c-liowq4T0lM",
           "Updated": "c-5WHWAXhXPn", "Key": "c-VnINcPqe_5"}

def upsert(table, cols, records):
    """POST rows in batches of 100, matching on Key. The API queues writes and answers 202."""
    for i in range(0, len(records), 100):
        body = {"keyColumns": [cols["Key"]], "rows": [
            {"cells": [{"column": cols[name], "value": value} for name, value in rec.items()]}
            for rec in records[i:i + 100]]}
        r = requests.post(f"{BASE}/{table}/rows", headers=DOCS, json=body, timeout=60)
        if r.status_code == 429:                      # rate limited: wait and retry once
            time.sleep(10)
            r = requests.post(f"{BASE}/{table}/rows", headers=DOCS, json=body, timeout=60)
        if r.status_code not in (200, 202):
            raise Exception(f"{table}: {r.status_code} {r.text}")
    print(f"{table}: {len(records)} rows queued")

deal_rows = [{
    "Deal": d["Name"],
    "Account": (d.get("Account") or {}).get("Name"),
    "Owner": (d.get("Owner") or {}).get("Name"),
    "Stage": d["StageName"],
    "Score": (d["MEDDPICC_Score__c"] or 0) / 100,     # the column is a percent
    "Top gaps": d["MEDDPICC_Top_Gaps__c"] or "",
    "Risk": bool(d["MEDDPICC_Risk__c"]),
    "Updated": d["MEDDPICC_Score_Updated__c"],
    "Salesforce": f"{INSTANCE}/lightning/r/Opportunity/{d['Id']}/view",
    "Key": d["Id"][:18],
} for d in deals]

def best_quote(e):
    """The quote that best explains the AI's view: the newest negative one when the element is at risk,
    otherwise the most confident quote whose signal matches the AI suggestion (newest wins a tie)."""
    recs = (e.get("Evidence__r") or {}).get("records") or []  # newest first
    if not recs:
        return {}
    if e["AI_Risk_Flag__c"]:
        neg = [r for r in recs if r.get("Signal__c") == "Negative"]
        if neg:
            return neg[0]
    match = [r for r in recs if r.get("Signal__c") == e["AI_Suggested_Status__c"]] or recs
    return max(match, key=lambda r: r.get("Confidence__c") or 0)  # max keeps the first (newest) on a tie

element_rows = []
for e in elements:
    ev = best_quote(e)
    element_rows.append({
        "Element": e["Element__c"],
        "Deal": e["Opportunity__r"]["Name"],
        "Order": ORDER.get(e["Element__c"], 99),
        "Score": int(e["AI_Element_Score__c"] or 0),
        "AI suggestion": e["AI_Suggested_Status__c"] or "Unknown",
        "Rep status": e["Status__c"] or "Unknown",
        "Review state": e["Suggestion_State__c"] or "",
        "Confirmed value": e["Confirmed_Value__c"] or "",
        "AI value": e["AI_Suggested_Value__c"] or "",
        "Best quote": ev.get("Quote__c") or "",
        "Source link": ev.get("Source_Link__c") or "",
        "Risk": bool(e["AI_Risk_Flag__c"]),
        "Updated": e["AI_Last_Run__c"],
        "Key": e["External_Key__c"],
    })

upsert(DEALS_TABLE, DEAL_COLS, deal_rows)
upsert(ELEMENTS_TABLE, EL_COLS, element_rows)
print("Done. Writes usually show in the doc within a few seconds.")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Adding a deal page
# MAGIC Each deal gets a page under **Pipeline**. Duplicate the Cooper Incorporated page and change
# MAGIC the Opportunity Id in each view's filter. The Pipeline table lists every deal automatically.
