# MEDDPICC POC: Salesforce metadata

Deploys the data model and permission sets for the MEDDPICC POC.

## What's included (manifest/package.xml)

- MEDDPICC_Element__c: master-detail to Opportunity, 21 fields, history on Status, Confirmed Value and Suggestion State
- MEDDPICC_Evidence__c: master-detail to Element, 13 fields
- Opportunity: Score, Top Gaps, Score Updated, Risk, and two roll-ups (Elements Confirmed, Pending Suggestions)
- Task: Fathom_Recording_Id__c (Activity field, External ID)
- List views: Elements "All" and "Pending Review", Evidence "All"
- Permission sets: MEDDPICC AI Writer (Databricks user), MEDDPICC Fathom Sync (Fathom user) and MEDDPICC Rep

## Opportunity configuration (manifest/opportunity.xml, also in package.xml)

- Stages: Discovery 10%, Qualification 20%, Solution Validation 40%, Business Case 60%, Negotiation 80%, Closed Won, Closed Lost. Each stage's description holds its MEDDPICC exit criteria.
- Sales process: MEDDPICC_Sales_Process. The default stage for new opportunities comes from the stage list (Discovery), not the process; Salesforce doesn't allow a default on Opportunity sales processes.
- Record types: New Business, Expansion (both use the MEDDPICC process). The Rep permission set makes both visible.

Deploy it first on its own so any stage conflicts show up separately:

```bash
sf project deploy start --manifest manifest/opportunity.xml --dry-run
sf project deploy start --manifest manifest/opportunity.xml
```

Dev orgs come with sample opportunities on the old stages. If the deploy complains that a stage is in use, delete the samples and redeploy:

```bash
echo "delete [SELECT Id FROM Opportunity];" > /tmp/del.apex && sf apex run --file /tmp/del.apex
```

## Deploy

```bash
cd salesforce
sf org login web --alias meddpicc-dev --set-default

# Validate first (nothing is saved)
sf project deploy start --manifest manifest/package.xml --target-org meddpicc-dev --dry-run

# Deploy for real
sf project deploy start --manifest manifest/package.xml --target-org meddpicc-dev

# Assign permission sets
sf org assign permset --name MEDDPICC_Rep --target-org meddpicc-dev
sf org assign permset --name MEDDPICC_AI_Writer --on-behalf-of <databricks.user@username> --target-org meddpicc-dev
sf org assign permset --name MEDDPICC_Fathom_Sync --on-behalf-of <fathom.user@username> --target-org meddpicc-dev

# Check
sf data query --query "SELECT COUNT() FROM MEDDPICC_Element__c" --target-org meddpicc-dev
```

## Manual steps after deploy (not in the package on purpose)

1. **Opportunity Contact Role picklist.** Add "Champion" and "Economic Buyer" in Object Manager > Opportunity Contact Role > Role. Deploying the standard value set would replace your existing role values.
2. **Task field access.** Give the integration user read and edit on Task > Fathom Recording Id (Field-Level Security), and reps read.
3. **Opportunity page.** Add the MEDDPICC Elements related list and the six summary fields to the Opportunity layout or Lightning page. Deploying a layout would overwrite yours.
4. **Flows.** The three flows are in `force-app/main/default/flows/` and deploy separately with `manifest/flows.xml` (see "Flows" in the main README). Before deploying:
   - `MEDDPICC_Management` uses the **Flow Button Bar** component from the UnofficialSF Flow Screen Components base pack (`c:fsc_flowButtonBar`). Install that package first.
   - `MEDDPICC_Suggestion_Alert` has three `REPLACE_` placeholders for the Slack app ID, workspace ID and channel ID. Connect a Salesforce Slack app in Setup > Slack first, then either replace the placeholders or deploy the flow as a draft and pick the values in Flow Builder. Keep **Execute Action As = Slack App**, because the writeback runs as an integration user with no Slack account.
   - `Review_MEDDPICC_Element` has no dependencies.

   ```bash
   sf project deploy start --manifest manifest/flows.xml --target-org meddpicc-dev
   ```

   The flow files were exported from the dev org through the Tooling API, so element order differs from a `sf project retrieve`; the content is the same.
5. **Opportunity page.** Add Review MEDDPICC (`MEDDPICC_Management`) to the Opportunity Lightning page as a flow component, with `recordId` passed in.
6. **Slackbot (optional).** Setup > MCP Servers > create a custom server, add `Review_MEDDPICC_Element` as a Flow tool and Query Records (SOQL) from `sobject-reads`, activate it, then add it in Slack under Salesforce MCP Servers. Each Slack user must map to exactly one Salesforce user: give integration users their own email addresses, or Slack reports "Multiple Potential Mappings".

## Design notes

- Picklists Databricks writes to (Element, AI Suggested Status, Suggestion State, Signal, Source Type) are unrestricted, so a casing mismatch like "partial" vs "Partial" won't fail the bulk upsert. Rep-facing picklists (Status, Rejection Reason) are restricted, since only the review flow writes them.
- Master-detail and roll-up fields aren't in the permission sets because Salesforce doesn't allow field-level security on them.
- API version 62.0. Raise sourceApiVersion and the package.xml version if you want, but it isn't needed.

## If the deploy fails

| Error mentions | Fix |
|---|---|
| Activity.Fathom_Recording_Id__c and externalId | Remove the `<externalId>` line from force-app/main/default/objects/Activity/fields/Fathom_Recording_Id__c.field-meta.xml and redeploy. |
| A permission set and an Opportunity field | Deploy once without the PermissionSet block in package.xml, then deploy again with it. |
| Roll-up summary | Make sure MEDDPICC_Element__c and its Status__c field deployed in the same run (they're both in the manifest). |
