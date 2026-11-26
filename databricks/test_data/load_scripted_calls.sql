-- Loads the scripted transcripts in test-data/transcripts/ into `transcripts`.
-- Upload the .txt files to /Volumes/workspace/meddpicc/landing/fathom/ first, and run 02_salesforce_ingest
-- so sf_account and sf_opportunity are current. Each call is matched to its deal by Account name.
USE workspace.meddpicc;

CREATE OR REPLACE TABLE scripted_calls AS SELECT * FROM VALUES
  ('cooper-1', 'Cooper Incorporated', TIMESTAMP '2026-10-27 10:00:00'),
  ('cooper-2', 'Cooper Incorporated', TIMESTAMP '2026-11-06 10:00:00'),
  ('cooper-3', 'Cooper Incorporated', TIMESTAMP '2026-11-17 10:00:00')
AS t(recording_id, account_name, meeting_date);

CREATE OR REPLACE TABLE scripted_text AS
SELECT regexp_extract(_metadata.file_name, '^(.*)[.]txt$', 1) AS recording_id,
       value AS transcript_text
FROM read_files('/Volumes/workspace/meddpicc/landing/fathom/', format => 'text', wholeText => true);

DELETE FROM transcripts WHERE recording_id IN (SELECT recording_id FROM scripted_calls);

INSERT INTO transcripts
SELECT c.recording_id, o.Id, NULL, concat('https://example.com/calls/', c.recording_id),
       c.meeting_date, s.transcript_text
FROM scripted_calls c
JOIN scripted_text s USING (recording_id)
JOIN sf_account a ON a.Name = c.account_name
JOIN sf_opportunity o ON o.AccountId = a.Id;
