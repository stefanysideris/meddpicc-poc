-- Databricks notebook source
-- MAGIC %md
-- MAGIC # MEDDPICC scoring POC
-- MAGIC Step 1 extracts evidence from transcripts with `ai_query`, using a rubric kept in a table.
-- MAGIC Step 2 scores each element with plain SQL rules, so every score traces back to quotes.
-- MAGIC
-- MAGIC Before running: set `MODEL` below to a model listed on your workspace's **Serving** page (Free Edition allows open-weight models only).

-- COMMAND ----------

CREATE SCHEMA IF NOT EXISTS workspace.meddpicc;
USE workspace.meddpicc;

DECLARE OR REPLACE VARIABLE MODEL STRING DEFAULT 'databricks-gpt-oss-120b';  -- any open-weight model on your Serving page
DECLARE OR REPLACE VARIABLE RUBRIC_VERSION STRING DEFAULT 'v1';

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 1. Rubric (versioned)
-- MAGIC Edit criteria here, bump the version, re-run. Old scores keep the version that produced them.

-- COMMAND ----------

CREATE OR REPLACE TABLE rubric AS SELECT * FROM VALUES
  ('v1', 1, 'Metrics',           'Quantified business impact the buyer expects',
   'buyer describes impact in general terms or the seller proposes numbers',
   'buyer states or agrees to a specific number, target, or cost of inaction'),
  ('v1', 2, 'Economic Buyer',    'Person with final budget authority',
   'a budget owner is mentioned by title or name but has not engaged',
   'a named person with budget authority is identified and has engaged or committed to engage'),
  ('v1', 3, 'Decision Criteria', 'Formal and informal criteria used to choose a vendor',
   'some criteria are mentioned',
   'buyer lists the criteria they will use, ideally ranked or written down'),
  ('v1', 4, 'Decision Process',  'Steps, people and timeline from now to a decision',
   'some steps or a rough timeline are mentioned',
   'buyer describes the steps, who is involved, and target dates'),
  ('v1', 5, 'Paper Process',     'Legal, procurement, security review and signature steps',
   'contracting steps are mentioned without detail',
   'buyer names the contracting steps, owners, and expected duration'),
  ('v1', 6, 'Identify Pain',     'Specific problem driving the purchase',
   'a problem is mentioned without consequences',
   'buyer describes a specific problem and what happens if it is not solved'),
  ('v1', 7, 'Champion',          'Internal advocate with influence who sells for us',
   'a supportive contact exists but influence or commitment is unclear',
   'a named person with influence commits to an action that advances the deal'),
  ('v1', 8, 'Competition',       'Alternatives the buyer is considering, including doing nothing',
   'competition is hinted at',
   'buyer names the alternatives being evaluated')
AS rubric(rubric_version, sort_order, element, definition, partial_criteria, confirmed_criteria);

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 2. Input: transcripts
-- MAGIC Expected shape of the bronze table loaded from the Fathom webhook or API.
-- MAGIC `transcript_text` is one line per utterance: `[mm:ss] Speaker Name: text`.
-- MAGIC `opportunity_id` is resolved from the Salesforce Task or the account's open opportunity.

-- COMMAND ----------

CREATE TABLE IF NOT EXISTS transcripts (
  recording_id    STRING,
  opportunity_id  STRING,
  task_id         STRING,
  recording_url   STRING,
  meeting_date    TIMESTAMP,
  transcript_text STRING
);

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 3. Extraction with `ai_query`
-- MAGIC One call per transcript. The rubric is injected into the prompt; output is forced into a JSON schema.

-- COMMAND ----------

CREATE OR REPLACE TABLE evidence AS
WITH rubric_text AS (
  SELECT concat_ws('\n', collect_list(
           concat('- ', element, ': ', definition,
                  '. PARTIAL if ', partial_criteria,
                  '. CONFIRMED if ', confirmed_criteria, '.'))) AS txt
  FROM (SELECT * FROM rubric WHERE rubric_version = RUBRIC_VERSION ORDER BY sort_order)
),
raw AS (
  SELECT t.*,
    ai_query(
      MODEL,
      concat(
        'You extract MEDDPICC evidence from a B2B sales call transcript or a sales email.\n',
        'Rubric:\n', r.txt, '\n\n',
        'Rules:\n',
        '- Only report what the BUYER said or agreed to. Seller claims alone are not evidence.\n',
        '- Every finding needs a verbatim quote and its timestamp: the [mm:ss] or [HH:MM:SS] line marker in a call, or the [YYYY-MM-DD HH:MM] date at the top of an email.\n',
        '- signal is partial or confirmed per the rubric, or negative if the call or email shows the element got worse (for example the champion left, budget was cut).\n',
        '- person is the named individual for Economic Buyer or Champion, otherwise empty.\n',
        '- confidence is 0 to 100.\n',
        '- If an element is not discussed, do not report it.\n\n',
        'Call transcript or email:\n', t.transcript_text),
      responseFormat => '{"type":"json_schema","json_schema":{"name":"meddpicc_findings","strict":true,"schema":{"type":"object","properties":{"findings":{"type":"array","items":{"type":"object","properties":{"element":{"type":"string","enum":["Metrics","Economic Buyer","Decision Criteria","Decision Process","Paper Process","Identify Pain","Champion","Competition"]},"signal":{"type":"string","enum":["partial","confirmed","negative"]},"finding":{"type":"string"},"quote":{"type":"string"},"timestamp":{"type":"string"},"person":{"type":"string"},"confidence":{"type":"integer"}},"required":["element","signal","finding","quote","timestamp","person","confidence"],"additionalProperties":false}}},"required":["findings"],"additionalProperties":false}}}'
    ) AS response
  FROM transcripts t CROSS JOIN rubric_text r
),
parsed AS (
  SELECT *, from_json(response,
    'STRUCT<findings: ARRAY<STRUCT<element STRING, signal STRING, finding STRING, quote STRING, timestamp STRING, person STRING, confidence INT>>>') AS j
  FROM raw
),
found AS (
  -- The model's timestamp comes back in different shapes ("[02:07] Nala Housecat (Cooper):", "[00:26]", "01:45").
  -- Keep only the time (calls) or date and time (emails), so keys and links are the same on every run.
  SELECT p.recording_id, p.opportunity_id, p.task_id, p.meeting_date, p.recording_url, p.transcript_text, f.*,
    CASE WHEN p.recording_id LIKE 'email-%'
         THEN coalesce(nullif(regexp_extract(f.timestamp, '\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}', 0), ''), regexp_replace(f.timestamp, '[\\[\\]]', ''))
         ELSE coalesce(nullif(regexp_extract(f.timestamp, '\\d{1,2}:\\d{2}(:\\d{2})?', 0), ''), regexp_replace(f.timestamp, '[\\[\\]]', ''))
    END AS ts
  FROM parsed p LATERAL VIEW explode(p.j.findings) AS f
)
SELECT
  concat(recording_id, ':', element, ':', ts)          AS evidence_key,   -- upsert key
  recording_id, opportunity_id, task_id, meeting_date,
  concat(recording_url, '?timestamp=', ts)             AS source_link,
  element, signal, finding, quote, ts                   AS timestamp,
  CASE WHEN element IN ('Economic Buyer', 'Champion') THEN nullif(person, '') END AS person,  -- the rule, enforced here rather than trusted to the model
  -- Who said it, read from the transcript line at that timestamp (or the email's From line), not from the model
  nullif(trim(regexp_replace(
    CASE WHEN recording_id LIKE 'email-%' THEN regexp_extract(transcript_text, 'From: ([^<\\n]+)<', 1)
         WHEN ts RLIKE '^\\d{1,2}:\\d{2}(:\\d{2})?$' THEN regexp_extract(transcript_text, concat('\\[', ts, '\\] ([^:\\n]+):'), 1)
    END, '\\s*\\([^)]*\\)\\s*$', '')), '')     AS speaker,
  confidence,
  RUBRIC_VERSION                                        AS rubric_version,
  current_timestamp()                                   AS extracted_at
FROM found;

-- COMMAND ----------

-- Sanity check: transcripts that produced no evidence (nothing discussed, or output did not parse).
-- For any listed here, re-run the `raw` CTE above as a SELECT to inspect the model's response.
SELECT t.recording_id, t.opportunity_id
FROM transcripts t LEFT ANTI JOIN (SELECT DISTINCT recording_id FROM evidence) e USING (recording_id);

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 4. Scoring with plain SQL rules
-- MAGIC Per element: 2 = confirmed, 1 = partial, 0 = unknown.
-- MAGIC - Confirmed needs confidence >= 70, and a named person for Economic Buyer and Champion.
-- MAGIC - A negative signal more recent than the best positive one caps the element at 1 and flags risk.
-- MAGIC - Every opportunity gets all 8 elements, so missing ones score 0 and show up as gaps.

-- COMMAND ----------

CREATE OR REPLACE TABLE element_scores AS
WITH grid AS (
  SELECT o.opportunity_id, r.element, r.sort_order
  FROM (SELECT DISTINCT opportunity_id FROM transcripts) o
  CROSS JOIN (SELECT * FROM rubric WHERE rubric_version = RUBRIC_VERSION) r
),
agg AS (
  SELECT opportunity_id, element,
    max(CASE WHEN signal = 'confirmed' AND confidence >= 70
              AND (element NOT IN ('Economic Buyer','Champion') OR person IS NOT NULL)
             THEN meeting_date END)                                   AS last_confirmed_at,
    max(CASE WHEN signal IN ('partial','confirmed') THEN meeting_date END) AS last_positive_at,
    max(CASE WHEN signal = 'negative' THEN meeting_date END)          AS last_negative_at,
    max_by(person, meeting_date) FILTER (WHERE person IS NOT NULL
      AND element IN ('Economic Buyer', 'Champion'))                  AS latest_person,
    max_by(finding, confidence)                                       AS best_finding,
    collect_list(evidence_key)                                        AS evidence_keys,
    count(*)                                                          AS evidence_count
  FROM evidence
  GROUP BY opportunity_id, element
)
SELECT
  g.opportunity_id, g.element, g.sort_order,
  CASE
    WHEN a.last_negative_at > coalesce(a.last_positive_at, TIMESTAMP '1900-01-01') THEN least(1, CASE WHEN a.last_confirmed_at IS NOT NULL THEN 2 WHEN a.last_positive_at IS NOT NULL THEN 1 ELSE 0 END)
    WHEN a.last_confirmed_at IS NOT NULL THEN 2
    WHEN a.last_positive_at  IS NOT NULL THEN 1
    ELSE 0
  END                                                                  AS element_score,
  coalesce(a.last_negative_at > coalesce(a.last_positive_at, TIMESTAMP '1900-01-01'), false) AS risk_flag,  -- false, not null, when there's no negative
  a.latest_person, a.best_finding,
  coalesce(a.evidence_count, 0)                                        AS evidence_count,
  a.evidence_keys,
  RUBRIC_VERSION                                                       AS rubric_version,
  current_timestamp()                                                  AS scored_at
FROM grid g LEFT JOIN agg a USING (opportunity_id, element);

-- COMMAND ----------

CREATE OR REPLACE TABLE opportunity_scores AS
SELECT
  opportunity_id,
  round(sum(element_score) * 100.0 / (2 * count(*)), 0)             AS meddpicc_score,
  concat_ws(', ', array_sort(collect_list(
    CASE WHEN element_score < 2 THEN element END)))                AS gaps,
  max(risk_flag)                                                     AS any_risk,
  max(rubric_version)                                                AS rubric_version,
  current_timestamp()                                                AS scored_at
FROM element_scores
GROUP BY opportunity_id;

SELECT * FROM opportunity_scores ORDER BY meddpicc_score;

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 5. Eval against your hand labels
-- MAGIC Fill `labels` with what you, as the author of the fake calls, know each element should be.
-- MAGIC Agreement rate is the number to show in the interview.

-- COMMAND ----------

CREATE TABLE IF NOT EXISTS labels (opportunity_id STRING, element STRING, expected_score INT);

SELECT
  count(*)                                                        AS labeled_elements,
  round(avg(CASE WHEN s.element_score = l.expected_score THEN 1.0 ELSE 0 END) * 100, 0) AS agreement_pct
FROM labels l JOIN element_scores s USING (opportunity_id, element);

SELECT l.opportunity_id, l.element, l.expected_score, s.element_score, s.best_finding
FROM labels l JOIN element_scores s USING (opportunity_id, element)
WHERE s.element_score <> l.expected_score;

-- COMMAND ----------

-- MAGIC %md
-- MAGIC ## 6. Eval history
-- MAGIC The scoring tables are rebuilt on every run, so save each run's agreement to compare rubric versions.

-- COMMAND ----------

CREATE TABLE IF NOT EXISTS eval_history (
  rubric_version STRING, model STRING, labeled INT, agreement_pct DOUBLE, run_at TIMESTAMP);
INSERT INTO eval_history
SELECT RUBRIC_VERSION, MODEL, count(*),
       round(avg(CASE WHEN s.element_score = l.expected_score THEN 1.0 ELSE 0 END) * 100, 0),
       current_timestamp()
FROM labels l JOIN element_scores s USING (opportunity_id, element);
SELECT * FROM eval_history ORDER BY run_at;
