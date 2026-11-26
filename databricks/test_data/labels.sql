-- Hand labels for the Cooper test deal: the score each element should get from the calls and emails.
-- The eval cells in meddpicc_scoring_poc compare these with element_scores.
USE workspace.meddpicc;
CREATE TABLE IF NOT EXISTS labels (opportunity_id STRING, element STRING, expected_score INT);
DELETE FROM labels;
INSERT INTO labels
SELECT o.Id, e.element, e.expected_score
FROM VALUES
  ('Cooper Incorporated', 'Metrics', 2),
  ('Cooper Incorporated', 'Economic Buyer', 2),
  ('Cooper Incorporated', 'Decision Criteria', 2),
  ('Cooper Incorporated', 'Decision Process', 2),
  ('Cooper Incorporated', 'Paper Process', 2),      -- 1 without the test emails
  ('Cooper Incorporated', 'Identify Pain', 2),
  ('Cooper Incorporated', 'Champion', 2),
  ('Cooper Incorporated', 'Competition', 2)
AS e(account_name, element, expected_score)
JOIN sf_account a ON a.Name = e.account_name
JOIN sf_opportunity o ON o.AccountId = a.Id;
