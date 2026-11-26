# Databricks notebook source
# MAGIC %md
# MAGIC # 01 · Fathom ingest
# MAGIC Pulls meetings and transcripts from the Fathom API into a raw (bronze) table, then reshapes them into
# MAGIC `transcripts`, the one table extraction reads. Enter your Fathom API key in the box at the top.
# MAGIC
# MAGIC **POC simplification:** this pulls every meeting on each run and overwrites the raw table.
# MAGIC Production would receive Fathom's `new-meeting-content-ready` webhook (or poll with `created_after`)
# MAGIC and append only new meetings.

# COMMAND ----------

dbutils.widgets.text("fathom_key", "", "Fathom API key")

# COMMAND ----------

import requests, json, time
KEY = dbutils.widgets.get("fathom_key")
BASE = "https://api.fathom.ai/external/v1"

meetings, cursor = [], None
while True:
    params = {"include_transcript": "true", "include_crm_matches": "true"}
    if cursor:
        params["cursor"] = cursor
    r = requests.get(f"{BASE}/meetings", headers={"X-Api-Key": KEY}, params=params, timeout=60)
    if r.status_code == 429:  # rate limited: wait, then try again
        time.sleep(int(r.headers.get("Retry-After", "30")))
        continue
    r.raise_for_status()
    page = r.json()
    meetings += page.get("items", [])
    cursor = page.get("next_cursor")
    if not cursor:
        break

print(f"Pulled {len(meetings)} meetings")

# COMMAND ----------

# Bronze: keep Fathom's answer untouched so parsing can be rerun without calling the API again
spark.createDataFrame([(json.dumps(m),) for m in meetings], "raw STRING") \
     .write.mode("overwrite").saveAsTable("workspace.meddpicc.fathom_raw")

# COMMAND ----------

import re
spark.sql("""CREATE TABLE IF NOT EXISTS workspace.meddpicc.transcripts (
  recording_id STRING, opportunity_id STRING, task_id STRING,
  recording_url STRING, meeting_date TIMESTAMP, transcript_text STRING)""")

meetings = [json.loads(r.raw) for r in spark.table("workspace.meddpicc.fathom_raw").collect()]

rows = []
for m in meetings:
    lines = [f"[{t['timestamp']}] {t['speaker']['display_name']}: {t['text']}"
             for t in (m.get("transcript") or [])]
    opp = None  # Opportunity Id from Fathom's Salesforce match, if it found one
    for d in ((m.get("crm_matches") or {}).get("deals") or []):
        hit = re.search(r"/(006[A-Za-z0-9]{12,15})", d.get("record_url") or "")
        if hit:
            opp = hit.group(1)
            break
    rows.append((str(m["recording_id"]), opp, None, m.get("share_url") or m.get("url"),
                 m.get("recording_start_time") or m.get("created_at"), "\n".join(lines)))

schema = ("recording_id STRING, opportunity_id STRING, task_id STRING, "
          "recording_url STRING, meeting_date STRING, transcript_text STRING")
(spark.createDataFrame(rows, schema)
      .selectExpr("recording_id", "opportunity_id", "task_id", "recording_url",
                  "to_timestamp(meeting_date) AS meeting_date", "transcript_text")
      .createOrReplaceTempView("new_fathom"))

# Upsert by recording_id: replace these recordings, leave every other row alone
spark.sql("DELETE FROM workspace.meddpicc.transcripts WHERE recording_id IN (SELECT recording_id FROM new_fathom)")
spark.sql("INSERT INTO workspace.meddpicc.transcripts SELECT * FROM new_fathom")
display(spark.table("workspace.meddpicc.transcripts"))
