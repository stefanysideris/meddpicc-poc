# MEDDPICC evidence POC

Turns sales calls and emails into cited MEDDPICC evidence, scores every deal against an explicit, versioned rubric, and writes the result back to Salesforce as **suggestions a rep confirms**, never as overwrites.

> The AI extracts; the rubric scores; the rep decides.

**Production design:** this repo covers the proof of concept only. The full production architecture, rollout plan and governance model are in the [presentation deck](https://docs.google.com/presentation/d/1fzYWiW7eat33P1wKvbW3fFMRxv0ZQDl-Yvzd_H6Xkv4).

## The problem

MEDDPICC breaks down because of *when* and *where* data is captured, not because the framework is wrong. Reps fill fields from memory before a forecast call, the evidence lives in calls and email, and every manager inspects deals differently. This POC fixes capture and keeps judgment with people:

1. Evidence for each element is pulled from calls and emails automatically, with a quote and timestamp behind every finding.
2. The rubric is explicit and versioned, so every score can be explained and compared.
3. AI only suggests. Reps accept, edit or reject, and Salesforce stays the system of record.

## Architecture

![Architecture](docs/architecture.png)

| System | Role |
|---|---|
| **Fathom** | Records calls and transcripts. Its native sync logs a Task in Salesforce; its API feeds Databricks. |
| **Salesforce** | System of record: Opportunity, contacts, emails, and two custom objects for elements and evidence. |
| **Databricks** | Lands raw data, extracts evidence with `ai_query`, scores with plain SQL rules, runs the eval. |
| **Slack** | Notifies the rep when a suggestion needs review (record-triggered Flow). |
| **Superhuman Docs** | Manager's deal review page. |

## Data model

![Data model](docs/data-model-erd.png)

Each Opportunity has **one `MEDDPICC_Element__c` per element** (8 per deal), and each element has **append-only `MEDDPICC_Evidence__c`** quotes beneath it. An element holds three layers, each with one writer:

| Layer | Fields | Written by | Rule |
|---|---|---|---|
| Evidence | `MEDDPICC_Evidence__c` | Databricks | Append-only; never edited |
| AI suggestion | `AI_*` fields, `Suggestion_State__c` | Databricks | Rebuilt each run; only raised for review when it materially changes |
| Confirmed value | `Status__c`, `Confirmed_Value__c` | The rep | AI never writes these; enforced by field-level security |

## Scoring rules (rubric v1)

Each element scores 0 (unknown), 1 (partial) or 2 (confirmed); the deal score is the total out of 16.

- **Buyer words only.** A seller's claim is not evidence.
- **Confirmed needs confidence** of 70 or more, and a **named person** for Economic Buyer and Champion.
- **Evidence accumulates** across every call and email on the deal; silence later doesn't lower a score.
- **Bad news caps the score.** A negative signal newer than the best positive one caps the element at 1 and raises a risk flag.
- **Missing means zero**, so gaps are always visible.

The rubric lives in a table (`databricks/meddpicc_scoring_poc.sql`, cell 2) and is injected into the prompt, so changing a criterion is a data change with a new version number, not a code change.

## Repository layout

```
salesforce/            SFDX project: objects, fields, permission sets, Opportunity stages and record types
databricks/
  01_fathom_ingest.py        Fathom API → fathom_raw (bronze) → transcripts
  02_salesforce_ingest.py    Salesforce → sf_* snapshot tables (OAuth client credentials)
  meddpicc_scoring_poc.sql   rubric → ai_query extraction → evidence → element/opportunity scores → eval
  03_salesforce_writeback.py elements, evidence and deal scores back to Salesforce as the integration user
  test_data/                 loaders for the scripted calls and emails, and the hand labels
test-data/             scripted Cooper Incorporated calls and emails used for the eval
docs/                  architecture and data model diagrams
```

## Running it

1. **Salesforce:** deploy `salesforce/` (see its README), assign the permission sets, and create an External Client App with the client credentials flow and a run-as integration user that has *MEDDPICC AI Writer*.
2. **Databricks:** create schema `workspace.meddpicc` and volume `landing`, and import the four notebooks (or clone this repo as a Git folder).
3. **Load data:** run `01_fathom_ingest` for real calls, or upload `test-data/transcripts/` to `/Volumes/workspace/meddpicc/landing/fathom/` and run `test_data/load_scripted_calls.sql`. Insert `test-data/emails/cooper_emails.csv` as EmailMessage records on the test Opportunity (`sf data import bulk`), run `02_salesforce_ingest`, then `test_data/load_emails.sql`.
4. **Score:** run `meddpicc_scoring_poc` top to bottom, after `test_data/labels.sql`. Note the agreement rate.
5. **Write back:** run `03_salesforce_writeback`. Run it a second time to confirm nothing new is created or re-asked.

Secrets are entered in notebook widgets at run time and are never stored in the repo.

## Evaluation

The test deal is scripted, so the right score for every element is known in advance (`test_data/labels.sql`). The eval reports the share of elements where the pipeline agrees with the labels and lists every mismatch with the finding behind it. `eval_history` keeps one row per run so rubric versions can be compared.

## Deliberately out of scope

What the POC simplifies, and what the production design (see the deck) does instead:

| POC | Production |
|---|---|
| Fathom is the only call source | Gong for scheduled calls; Fathom for last-minute calls, recordings started mid-call and in-person conversations |
| Full refresh of Fathom and Salesforce each run | Fathom webhook into an append-only bronze table via Auto Loader; `SystemModstamp` watermark, CDC or Lakeflow Connect for Salesforce |
| Every transcript re-extracted each run | Extract only transcripts without evidence; reprocess deliberately on a rubric version change |
| Secrets in notebook widgets | Databricks secret scopes |
| sObject Collections API for writeback | Bulk API 2.0 for volume |
| Link-out from Slack to confirm | Slack app with interactive Confirm / Edit / Reject buttons |
| One Salesforce org, one workspace, one repo | Separate deployment pipelines per owning team |

This POC does **not** prove better forecast accuracy; that takes quarters of real deals.
