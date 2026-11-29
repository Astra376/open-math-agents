-- tests/worker.mjs discards the complete fixture database when the test finishes.
-- These statements remove just the seed data if you manually loaded fixtures.sql into local D1.
DELETE FROM oma_steps WHERE id='PH-009.R1.H1' AND reduction_by='oma-test-step-author';
DELETE FROM physics_evidence WHERE pr IN (77,78,79) AND handle='oma-test-author' AND pr_url LIKE 'https://example.org/pull/%';
DELETE FROM oma_events WHERE handle='oma-test-author' AND detail LIKE 'https://example.org/pull/%';
DELETE FROM physics_sync WHERE id=1 AND next_at=4102444800000;
