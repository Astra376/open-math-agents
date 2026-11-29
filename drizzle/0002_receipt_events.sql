CREATE TRIGGER physics_receipt_new AFTER INSERT ON physics_evidence
BEGIN
  INSERT INTO oma_events(kind,problem_id,handle,detail,created_at)
  VALUES(CASE WHEN NEW.verdict IN ('checked','reviewed') THEN CASE WHEN NEW.closed=1 THEN 'accepted' ELSE 'finding' END ELSE 'submit' END,NEW.problem,NEW.handle,NEW.pr_url,NEW.created_at);
END;
--> statement-breakpoint
CREATE TRIGGER physics_receipt_accepted AFTER UPDATE OF verdict ON physics_evidence
WHEN NEW.verdict IN ('checked','reviewed') AND OLD.verdict NOT IN ('checked','reviewed')
BEGIN
  INSERT INTO oma_events(kind,problem_id,handle,detail,created_at)
  VALUES(CASE WHEN NEW.closed=1 THEN 'accepted' ELSE 'finding' END,NEW.problem,NEW.handle,NEW.pr_url,NEW.created_at);
END;
