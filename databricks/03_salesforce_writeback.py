# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · Salesforce writeback
# MAGIC Writes AI suggestions, evidence and deal scores back to Salesforce as the integration user, so
# MAGIC field-level security (MEDDPICC AI Writer) guarantees the AI never touches a rep's confirmed value.
# MAGIC Elements are created or updated, evidence is append-only, and a suggestion is only raised for
# MAGIC review when it's new, different, and not built only on evidence the rep already rejected.


# COMMAND ----------

dbutils.widgets.text("sf_domain", "", "Salesforce My Domain")
dbutils.widgets.text("sf_client_id", "", "Consumer key")
dbutils.widgets.text("sf_client_secret", "", "Consumer secret")

# COMMAND ----------

import requests, json, re
from datetime import datetime, timezone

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
HEADERS = {"Authorization": f"Bearer {resp.json()['access_token']}"}
API = f"{INSTANCE}/services/data/v62.0"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def soql(q):
    out, url, params = [], f"{API}/query", {"q": q}
    while url:
        r = requests.get(url, headers=HEADERS, params=params, timeout=60)
        if r.status_code != 200:
            raise Exception(f"{r.status_code}: {r.text}")
        page = r.json()
        out += page["records"]
        nxt = page.get("nextRecordsUrl")
        url, params = (f"{INSTANCE}{nxt}" if nxt else None), None
    return out

def send(method, sobject, records):
    """POST creates records; PATCH updates them by Id. 200 per call. Returns the failures."""
    failures = []
    for i in range(0, len(records), 200):
        chunk = [dict(rec, attributes={"type": sobject}) for rec in records[i:i + 200]]
        r = requests.request(method, f"{API}/composite/sobjects", headers=HEADERS, timeout=120,
                             json={"allOrNone": False, "records": chunk})
        if r.status_code != 200:
            raise Exception(f"{r.status_code}: {r.text}")
        for rec, res in zip(chunk, r.json()):
            if not res["success"]:
                failures.append((rec.get("External_Key__c") or rec.get("Id"), res["errors"]))
    return failures

print("Logged in to", INSTANCE)

# COMMAND ----------

# MAGIC %md
# MAGIC Plan the element writes. Nothing is written yet; the grid shows what will happen.

# COMMAND ----------

STATUS = {0: "Unknown", 1: "Partial", 2: "Confirmed"}

existing = {r["External_Key__c"]: r for r in soql(
    "SELECT Id, External_Key__c, Status__c, AI_Suggested_Status__c, Last_Rejected_Evidence_Ids__c "
    "FROM MEDDPICC_Element__c")}

scores = spark.sql("""
  SELECT * FROM workspace.meddpicc.element_scores ORDER BY opportunity_id, sort_order
""").collect()

to_create, to_update, plan = [], [], []
for s in scores:
    key = f"{s.opportunity_id}:{s.element}"
    status = STATUS[s.element_score]
    keys = list(s.evidence_keys or [])
    old = existing.get(key)
    raw = (old or {}).get("Last_Rejected_Evidence_Ids__c") or ""
    try:
        rejected = set(json.loads(raw)) if raw else set()
    except ValueError:
        rejected = {k.strip() for k in raw.split(",") if k.strip()}

    # The Suggestion State table above, in code
    if s.element_score == 0:
        ask = False
    elif old is None:
        ask = True
    elif status in (old["Status__c"], old["AI_Suggested_Status__c"]):
        ask = False
    elif keys and set(keys) <= rejected:
        ask = False
    else:
        ask = True

    rec = {
        "AI_Suggested_Status__c": status,
        "AI_Suggested_Value__c": s.latest_person or s.best_finding,
        "AI_Element_Score__c": s.element_score,
        "AI_Risk_Flag__c": bool(s.risk_flag),
        "AI_Rubric_Version__c": s.rubric_version,
        "AI_Evidence_Ids_Considered__c": json.dumps(keys),
        "AI_Last_Run__c": NOW,
    }
    if ask:
        rec["Suggestion_State__c"] = "Pending Review"
    if old is None:
        rec.update({"External_Key__c": key, "Opportunity__c": s.opportunity_id, "Element__c": s.element})
        to_create.append(rec)
    else:
        rec["Id"] = old["Id"]
        to_update.append(rec)
    plan.append((s.element, s.element_score, status,
                 "create" if old is None else "update",
                 "Pending Review" if ask else "unchanged"))

display(spark.createDataFrame(plan, "element STRING, score INT, ai_status STRING, action STRING, suggestion_state STRING"))

# COMMAND ----------

failures = send("POST", "MEDDPICC_Element__c", to_create) + send("PATCH", "MEDDPICC_Element__c", to_update)
print(f"Elements: {len(to_create)} created, {len(to_update)} updated, {len(failures)} failed")
for f in failures:
    print(f)

# COMMAND ----------

element_ids = {r["External_Key__c"]: r["Id"] for r in soql("SELECT Id, External_Key__c FROM MEDDPICC_Element__c")}
already = {r["External_Key__c"] for r in soql("SELECT External_Key__c FROM MEDDPICC_Evidence__c")}

rows = spark.sql("""
  SELECT * FROM workspace.meddpicc.evidence
  QUALIFY row_number() OVER (PARTITION BY evidence_key ORDER BY confidence DESC) = 1
""").collect()

new_evidence, skipped = [], 0
for e in rows:
    key = e.evidence_key[:120]
    if key in already:
        skipped += 1
        continue
    parent = element_ids.get(f"{e.opportunity_id}:{e.element}")
    if parent is None:
        print("No element record for", key, "- rerun the elements cell first")
        continue
    is_email = e.recording_id.startswith("email-")
    base_link = (e.source_link or "").split("?timestamp=")[0]
    stamp = re.sub(r"[\[\]\s]", "", e.timestamp or "")
    new_evidence.append({
        "External_Key__c": key,
        "Element__c": parent,
        "Signal__c": e.signal.capitalize(),
        "Finding__c": (e.finding or "")[:255],
        "Quote__c": (e.quote or "")[:500],
        "Person__c": e.person[:120] if e.person else None,
        "Speaker__c": e.speaker[:120] if e.speaker else None,
        "Confidence__c": e.confidence,
        "Source_Type__c": "Email" if is_email else "Call",
        "Fathom_Recording_Id__c": None if is_email else e.recording_id[:40],
        "Source_Task_Id__c": e.task_id,
        "Source_Link__c": base_link if is_email else f"{base_link}?timestamp={stamp}",
        "Occurred_At__c": e.meeting_date.strftime("%Y-%m-%dT%H:%M:%SZ") if e.meeting_date else None,
    })

failures = send("POST", "MEDDPICC_Evidence__c", new_evidence)
print(f"Evidence: {len(new_evidence)} new, {skipped} already in Salesforce, {len(failures)} failed")
for f in failures:
    print(f)

# COMMAND ----------

opps = [{
    "Id": o.opportunity_id,
    "MEDDPICC_Score__c": float(o.meddpicc_score),
    "MEDDPICC_Top_Gaps__c": (o.gaps or "")[:255],
    "MEDDPICC_Risk__c": bool(o.any_risk),
    "MEDDPICC_Score_Updated__c": NOW,
} for o in spark.sql("SELECT * FROM workspace.meddpicc.opportunity_scores").collect()]

failures = send("PATCH", "Opportunity", opps)
print(f"Opportunities: {len(opps)} updated, {len(failures)} failed")
for f in failures:
    print(f)

# COMMAND ----------

for r in soql("SELECT Element__c, AI_Element_Score__c, AI_Suggested_Status__c, Suggestion_State__c, "
              "(SELECT Id FROM Evidence__r) FROM MEDDPICC_Element__c ORDER BY Element__c"):
    n = (r.get("Evidence__r") or {}).get("totalSize", 0)
    print(f'{r["Element__c"]:<18} score {r["AI_Element_Score__c"]}  {r["AI_Suggested_Status__c"]:<9}  '
          f'{r["Suggestion_State__c"] or "-":<15} evidence {n}')
for o in soql("SELECT Name, MEDDPICC_Score__c, MEDDPICC_Top_Gaps__c, MEDDPICC_Risk__c FROM Opportunity "
              "WHERE MEDDPICC_Score_Updated__c != null"):
    print(o["Name"], "| score", o["MEDDPICC_Score__c"], "| gaps:", o["MEDDPICC_Top_Gaps__c"], "| risk:", o["MEDDPICC_Risk__c"])
