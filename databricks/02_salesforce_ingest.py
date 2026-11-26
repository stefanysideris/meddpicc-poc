# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · Salesforce ingest
# MAGIC Logs in with the OAuth 2.0 client credentials flow (External Client App, run-as integration user)
# MAGIC and snapshots seven objects into `sf_*` tables. Every column is loaded as text; later SQL casts as needed.
# MAGIC
# MAGIC **POC simplification:** full snapshot each run. Production would use a `SystemModstamp` watermark,
# MAGIC Change Data Capture, or Lakeflow Connect.

# COMMAND ----------

dbutils.widgets.text("sf_domain", "", "Salesforce My Domain (e.g. yourorg.my.salesforce.com)")
dbutils.widgets.text("sf_client_id", "", "Consumer key")
dbutils.widgets.text("sf_client_secret", "", "Consumer secret")

# COMMAND ----------

import requests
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
print("Logged in to", INSTANCE)

# COMMAND ----------

API = f"{INSTANCE}/services/data/v62.0"

def soql(q):
    """Run a SOQL query and follow nextRecordsUrl until every page is read."""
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

queries = {
  "sf_opportunity":  "SELECT Id, Name, AccountId, StageName, Amount, CloseDate, OwnerId FROM Opportunity WHERE IsClosed = false",
  "sf_account":      "SELECT Id, Name FROM Account",
  "sf_contact":      "SELECT Id, AccountId, Name, Title, Email FROM Contact",
  "sf_contact_role": "SELECT OpportunityId, ContactId, Role, IsPrimary FROM OpportunityContactRole",
  "sf_task":         "SELECT Id, WhatId, WhoId, Subject, ActivityDate, Fathom_Recording_Id__c FROM Task WHERE Fathom_Recording_Id__c != null",
  "sf_email":        "SELECT Id, ActivityId, RelatedToId, Subject, TextBody, FromName, FromAddress, ToAddress, Incoming, MessageDate FROM EmailMessage WHERE RelatedToId != null",
  "sf_element":      "SELECT Id, Opportunity__c, Element__c, External_Key__c, Status__c, Confirmed_Value__c, Suggestion_State__c, AI_Suggested_Status__c, AI_Suggested_Value__c, Last_Rejected_Evidence_Ids__c FROM MEDDPICC_Element__c",
}

for table, q in queries.items():
    fields = [f.strip() for f in q.split("SELECT", 1)[1].split("FROM", 1)[0].split(",")]
    rows = [tuple(None if r.get(f) is None else str(r.get(f)) for f in fields) for r in soql(q)]
    schema = ", ".join(f"`{f}` STRING" for f in fields)
    (spark.createDataFrame(rows, schema).write.mode("overwrite")
          .option("overwriteSchema", "true").saveAsTable(f"workspace.meddpicc.{table}"))
    print(f"{table}: {len(rows)} rows")
