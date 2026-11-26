-- Turns EmailMessage records on Opportunities (copied by 02_salesforce_ingest into sf_email) into
-- transcript rows, so extraction treats each email like a call. Replace <your-domain> before running.
USE workspace.meddpicc;
DELETE FROM transcripts WHERE recording_id LIKE 'email-%';
INSERT INTO transcripts
SELECT concat('email-', Id),
       RelatedToId,
       ActivityId,
       concat('https://<your-domain>.lightning.force.com/lightning/r/EmailMessage/', Id, '/view'),
       to_timestamp(MessageDate, "yyyy-MM-dd'T'HH:mm:ss.SSSZ"),
       concat('[', date_format(to_timestamp(MessageDate, "yyyy-MM-dd'T'HH:mm:ss.SSSZ"), 'yyyy-MM-dd HH:mm'), '] ',
              'From: ', FromName, ' <', FromAddress, '>\n',
              'To: ', ToAddress, '\n',
              'Subject: ', Subject, '\n\n', TextBody)
FROM sf_email
WHERE RelatedToId LIKE '006%';
