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
| **Slack** | Alerts the rep when a suggestion needs review (record-triggered flow). Slackbot can accept, reject or save an answer through a Salesforce hosted MCP server that exposes one governed review action. |
| **Superhuman Docs** | Manager's deal review page, built from Salesforce data. |

## Data model

### Salesforce

```mermaid
erDiagram
    Account ||--o{ Contact : "works at"
    Account ||--o{ Opportunity : "deal for"
    Opportunity ||--o{ OpportunityContactRole : "role on"
    Contact ||--o{ OpportunityContactRole : "played by"
    Opportunity |o--o{ Task : "call logged on"
    Opportunity |o--o{ EmailMessage : "email on"
    Task ||--o| EmailMessage : "logged as"
    Opportunity ||--|{ MEDDPICC_Element__c : "8 per deal (master-detail)"
    MEDDPICC_Element__c ||--o{ MEDDPICC_Evidence__c : "append-only (master-detail)"
    Task |o--o{ MEDDPICC_Evidence__c : "same call (Fathom_Recording_Id__c)"
    EmailMessage |o--o{ MEDDPICC_Evidence__c : "same email (Source_Task_Id__c)"

    Opportunity {
        Id Id PK
        Lookup AccountId FK
        Number MEDDPICC_Score__c "AI"
        Text MEDDPICC_Top_Gaps__c "AI"
        Checkbox MEDDPICC_Risk__c "AI"
        DateTime MEDDPICC_Score_Updated__c "AI"
        RollUp Elements_Confirmed__c
        RollUp Pending_Suggestions__c
    }
    MEDDPICC_Element__c {
        Id Id PK
        MasterDetail Opportunity__c FK
        Text External_Key__c "unique ext ID: opp:element"
        Picklist Element__c
        Picklist Status__c "Rep via flow"
        Text Confirmed_Value__c "Rep via flow"
        LongText Confirmed_Notes__c "Rep via flow"
        Picklist AI_Suggested_Status__c "AI"
        LongText AI_Suggested_Value__c "AI"
        Number AI_Element_Score__c "AI"
        Checkbox AI_Risk_Flag__c "AI"
        Text AI_Rubric_Version__c "AI"
        LongText AI_Evidence_Ids_Considered__c "AI"
        Picklist Suggestion_State__c "AI and review flow"
        LongText Last_Rejected_Evidence_Ids__c "Review flow"
        Picklist Rejection_Reason__c "Rep via flow"
    }
    MEDDPICC_Evidence__c {
        Id Id PK
        MasterDetail Element__c FK
        Text External_Key__c "unique ext ID: recording:element:timestamp"
        Picklist Signal__c "Partial, Confirmed, Negative"
        Text Finding__c
        LongText Quote__c
        Text Person__c
        Text Speaker__c "who said it, from the transcript"
        Number Confidence__c
        Picklist Source_Type__c "Call, Email, Manual"
        Text Fathom_Recording_Id__c
        Text Source_Task_Id__c
        URL Source_Link__c
        DateTime Occurred_At__c
    }
    Task {
        Id Id PK
        Lookup WhatId FK
        Lookup WhoId FK
        Text Fathom_Recording_Id__c "ext ID"
    }
    EmailMessage {
        Id Id PK
        Lookup RelatedToId FK
        Lookup ActivityId FK
        LongText TextBody
        DateTime MessageDate
    }
    OpportunityContactRole {
        Lookup OpportunityId FK
        Lookup ContactId FK
        Picklist Role
    }
    Contact {
        Id Id PK
        Lookup AccountId FK
        Text Name
    }
    Account {
        Id Id PK
        Text Name
    }
```

Each Opportunity has **one `MEDDPICC_Element__c` per element** (8 per deal), and each element has **append-only `MEDDPICC_Evidence__c`** quotes beneath it. An element holds three layers, each with one writer:

| Layer | Fields | Written by | Rule |
|---|---|---|---|
| Evidence | `MEDDPICC_Evidence__c` | Databricks | Append-only; never edited |
| AI suggestion | `AI_*` fields, `Suggestion_State__c` | Databricks | Rebuilt each run; only raised for review when it materially changes |
| Confirmed value | `Status__c`, `Confirmed_Value__c`, `Confirmed_Notes__c` | The rep, through the Review MEDDPICC flow | Reps have no direct edit access and the AI has none at all; the flow is the only writer |

### How reps review

One screen flow, **Review MEDDPICC** (API name `MEDDPICC_Management`), sits on the Opportunity page. It's where a rep reviews suggestions and changes an answer.

1. **Home screen, two tables.** *Pending review* lists elements where `Suggestion_State__c = Pending Review`, so the rep sees what's waiting. *All other elements* lists the rest. Both are selectable, so a rep can also update an answer after the fact.
2. **One screen per selected element.** It shows the rep's status next to the AI's suggestion, the risk flag and the element's evidence (quote, signal, person, source link), with four buttons:

| Button | Status and confirmed value | Suggestion state | Also sets |
|---|---|---|---|
| Accept | Copied from the AI (`LEFT(..., 255)` for the value) | Accepted | Confirmed On, Reviewed By and On |
| Save my answer | The rep's own values; a note is required if no evidence supports them | Edited | Confirmed On, Reviewed By and On |
| Reject | Unchanged | Rejected | Rejection reason (required); `Last_Rejected_Evidence_Ids__c` = `AI_Evidence_Ids_Considered__c`; Reviewed By and On |
| Skip | Unchanged | Unchanged | Nothing |

Accept and Reject appear only for elements with a pending suggestion. Updates are collected in the loop and saved once at the end.

### Flows

All three are in `salesforce/force-app/main/default/flows/`.

| Flow | Type | What it does |
|---|---|---|
| `MEDDPICC_Management` (Review MEDDPICC) | Screen flow on the Opportunity page | The two tables and the per-element review screen described above. |
| `Review_MEDDPICC_Element` | Autolaunched, system context without sharing | The same review rules as one callable action: inputs `elementId`, `action` (Accept, Reject, Save my answer), `status`, `confirmedValue`, `notes`, `rejectionReason`; outputs `resultMessage` and `success`. Checks the running user owns the deal, since system context bypasses the read-only permission set. |
| `MEDDPICC_Suggestion_Alert` | Record-triggered on `MEDDPICC_Element__c`, asynchronous path | Posts to a Slack channel when `Suggestion_State__c` changes to Pending Review: deal, element, AI suggestion vs. the rep's status, the latest quote, and a link to the deal. |

`Review_MEDDPICC_Element` is the governed version of the review logic. The table above describes its behaviour exactly: `LEFT(..., 255)` on Accept, rejected evidence keys and a required reason on Reject, required notes when the rep's status is higher than the AI's, and Confirmed On only when the status or value changes.

**Known POC shortcuts in the screen flow.** `MEDDPICC_Management` predates the autolaunched flow and has its own assignments. It runs in user context (so it works for an admin, not for a rep with the read-only permission set), Reject doesn't store the rejected evidence keys or a reason, and Accept copies the AI value without truncating it. The fix is to have each button call `Review_MEDDPICC_Element` as a subflow, so the page and Slack share one set of logic.

### Reviewing from Slack

1. The writeback sets an element to Pending Review; `MEDDPICC_Suggestion_Alert` posts it to the alerts channel.
2. The rep asks Slackbot, for example "accept the Economic Buyer suggestion on Cooper Incorporated".
3. Slackbot calls `Review_MEDDPICC_Element` through a custom Salesforce hosted MCP server (`MEDDPICC Review`) that exposes that flow plus read-only SOQL. Slackbot runs as the rep's mapped Salesforce user, so the flow's owner check holds.

The generic record-CRUD MCP server is deliberately not exposed: it would write as the rep, be blocked by the read-only permission set, and skip the review rules if it weren't.

### Databricks tables

The lakehouse tables aren't related by enforced keys; each one is derived from the one before it. So they're documented as lineage (what builds what) and grain (what one row means).

```mermaid
flowchart LR
    subgraph Sources
        FA[Fathom API]
        TXT[Scripted transcripts<br/>volume landing/fathom]
        SFIN[(Salesforce)]
    end
    subgraph Bronze
        FR[fathom_raw]
        SFT[sf_* snapshots]
    end
    subgraph Silver
        TR[transcripts]
        EV[evidence]
    end
    subgraph Gold
        ES[element_scores]
        OS[opportunity_scores]
    end
    RB[rubric] --> EV
    RB --> ES
    FA -->|01_fathom_ingest| FR
    FR -->|01_fathom_ingest| TR
    TXT -->|load_scripted_calls| TR
    SFIN -->|02_salesforce_ingest| SFT
    SFT -->|load_emails| TR
    TR -->|ai_query extraction, new transcripts only| EV
    EV --- XL[extraction_log]
    EV -->|SQL scoring rules| ES
    ES --> OS
    LB[labels] --> EH[eval_history]
    ES --> EH
    ES -->|03_salesforce_writeback| SFOUT[(Salesforce<br/>elements, evidence, scores)]
    EV --> SFOUT
    OS --> SFOUT
    SFOUT -->|04_docs_push| DOCS[(Superhuman Docs<br/>Deal Reviews)]
```

| Table | Layer | One row per | Key | Built by |
|---|---|---|---|---|
| `fathom_raw` | Bronze | Fathom meeting, as raw JSON | none | `01_fathom_ingest` |
| `sf_opportunity`, `sf_account`, `sf_contact`, `sf_contact_role`, `sf_task`, `sf_email`, `sf_element` | Bronze | Salesforce record, every field as text | `Id` | `02_salesforce_ingest` |
| `rubric` | Reference | Element per rubric version | `rubric_version`, `element` | scoring notebook, cell 2 |
| `transcripts` | Silver | Call or email | `recording_id` | `01_fathom_ingest`, `load_scripted_calls`, `load_emails` |
| `evidence` | Silver | Finding (one quote for one element). Append-only: only transcripts not yet in `extraction_log` are extracted | `evidence_key` | scoring notebook, extraction |
| `extraction_log` | Silver | Transcript per rubric version that has been through the model, including ones with no findings | `recording_id`, `rubric_version` | scoring notebook, extraction |
| `element_scores` | Gold | Deal × element (8 per deal) | `opportunity_id`, `element` | scoring notebook, scoring |
| `opportunity_scores` | Gold | Deal | `opportunity_id` | scoring notebook, scoring |
| `labels` | Eval | Deal × element, expected score | `opportunity_id`, `element` | `test_data/labels.sql` |
| `eval_history` | Eval | Scoring run | `run_at` | scoring notebook, section 6 |

## Scoring rules (rubric v1)

Each element scores 0 (unknown), 1 (partial) or 2 (confirmed); the deal score is the total out of 16.

- **Buyer words only.** A seller's claim is not evidence.
- **Confirmed needs confidence** of 70 or more, and a **named person** for Economic Buyer and Champion.
- **Evidence accumulates** across every call and email on the deal; silence later doesn't lower a score.
- **Bad news caps the score.** A negative signal as recent as or newer than the latest positive one caps the element at 1 and raises a risk flag, so bad news wins within the same call.
- **Missing means zero**, so gaps are always visible.

The rubric lives in a table (`databricks/meddpicc_scoring_poc.sql`, cell 2) and is injected into the prompt, so changing a criterion is a data change with a new version number, not a code change.

## Repository layout

```
salesforce/            SFDX project: objects, fields, permission sets, flows, Opportunity stages and record types
databricks/
  01_fathom_ingest.py        Fathom API → fathom_raw (bronze) → transcripts
  02_salesforce_ingest.py    Salesforce → sf_* snapshot tables (OAuth client credentials)
  meddpicc_scoring_poc.sql   rubric → ai_query extraction → evidence → element/opportunity scores → eval
  03_salesforce_writeback.py elements, evidence and deal scores back to Salesforce as the integration user
  04_docs_push.py            Salesforce → the Deal Reviews doc in Superhuman Docs (upsert by key; shows the quote that best explains each element)
  test_data/                 loaders for the scripted calls and emails, and the hand labels
test-data/             scripted Cooper Incorporated calls and emails used for the eval
docs/                  architecture diagram (data model and lineage diagrams are in this README)
```

## Running it

1. **Salesforce:** deploy `salesforce/` (see its README), assign the permission sets, and create an External Client App with the client credentials flow and a run-as integration user that has *MEDDPICC AI Writer*.
2. **Databricks:** create schema `workspace.meddpicc` and volume `landing`, and import the notebooks (or clone this repo as a Git folder).
3. **Load data:** run `01_fathom_ingest` for real calls, or upload `test-data/transcripts/` to `/Volumes/workspace/meddpicc/landing/fathom/` and run `test_data/load_scripted_calls.sql`. Insert `test-data/emails/cooper_emails.csv` as EmailMessage records on the test Opportunity (`sf data import bulk`), run `02_salesforce_ingest`, then `test_data/load_emails.sql`.
4. **Score:** run `meddpicc_scoring_poc` top to bottom, after `test_data/labels.sql`. Note the agreement rate.
5. **Write back:** run `03_salesforce_writeback`. Run it a second time to confirm nothing new is created or re-asked.
6. **Deal review page:** create a Superhuman Docs API token, then run `04_docs_push` with the Deal Reviews doc ID. Rerun it after a rep reviews suggestions so the page shows their decisions.

   **POC shortcut vs. production:** `04_docs_push` already reads from Salesforce, but it only runs as the last task of the Databricks job, so the page goes stale when Salesforce changes between runs (a rep review, a manual fix). In production, Docs reads from Salesforce directly (a sync on a schedule or on record change) and Databricks writes only to Salesforce, so every surface shows the same record.
7. **Flows and Slack (optional):** deploy the flows (see `salesforce/README.md`), connect a Salesforce Slack app in Setup, and set the app, workspace and channel IDs in `MEDDPICC_Suggestion_Alert`. For Slackbot, create a custom hosted MCP server with `Review_MEDDPICC_Element` and SOQL read as its tools, and add it in Slack's Salesforce MCP Servers settings.

Secrets are entered in notebook widgets at run time and are never stored in the repo.

### One-click runs (Lakeflow Job)

Extraction is incremental: `ai_query` only runs on transcripts not yet in `extraction_log` for the current rubric version, so a rerun never changes evidence that already exists. That makes it safe to chain everything into one job:

1. **Jobs & Pipelines → Create job**, named `MEDDPICC sync`, on serverless.
2. Add four notebook tasks, each depending on the one before: `01_fathom_ingest` → `meddpicc_scoring_poc` → `03_salesforce_writeback` → `04_docs_push`. (`02_salesforce_ingest` and the email loader only matter when new emails are added.)
3. Under **Job parameters**, add `fathom_key`, `sf_domain`, `sf_client_id`, `sf_client_secret`, `docs_token` and `docs_doc_id`. Job parameters fill the notebook widgets with the same names.
4. Leave the trigger empty and start it with **Run now** after a call. On Free Edition, avoid a frequent schedule: it spends the daily serverless quota, and once that is used up compute stops for the rest of the day.

Job parameters are visible to anyone who can view the job; in production they would come from a secret scope.

## Evaluation

The test deal is scripted, so the right score for every element is known in advance (`test_data/labels.sql`). The eval reports the share of elements where the pipeline agrees with the labels and lists every mismatch with the finding behind it. `eval_history` keeps one row per run so rubric versions can be compared.

## Deliberately out of scope

What the POC simplifies, and what the production design (see the deck) does instead:

| POC | Production |
|---|---|
| Fathom is the only call source | Gong for scheduled calls; Fathom for last-minute calls, recordings started mid-call and in-person conversations |
| Full refresh of Fathom and Salesforce each run | Fathom webhook into an append-only bronze table via Auto Loader; `SystemModstamp` watermark, CDC or Lakeflow Connect for Salesforce |
| Secrets in notebook widgets | Databricks secret scopes |
| sObject Collections API for writeback | Bulk API 2.0 for volume |
| Slack alert in a channel; the rep acts in Slackbot (hosted MCP) or on the deal page | The alert carries a Review button that opens the review screen flow inside Slack; Slackbot stays for conversational questions. Both call `Review_MEDDPICC_Element` |
| Screen flow has its own copy of the review logic | Every surface calls `Review_MEDDPICC_Element` |
| Extraction trusts the prompt to keep seller lines out | Drop any finding whose speaker is on the selling side; the speaker is already read from the transcript, not from the model |
| One Salesforce org, one workspace, one repo | Separate deployment pipelines per owning team |

This POC does **not** prove better forecast accuracy; that takes quarters of real deals.
