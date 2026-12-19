-- Optional presentation extension. The core evidence schema stays at 16.
CREATE TABLE research_staging.portal_presentations (
    scope_id uuid NOT NULL,
    research_id uuid NOT NULL,
    version smallint NOT NULL CHECK (version = 1),
    profile text NOT NULL CHECK (profile IN ('ask', 'deep')),
    admitted_at timestamptz NOT NULL,
    body bytea NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 1048576),
    digest text NOT NULL CHECK (length(digest) = 64),
    PRIMARY KEY (scope_id, research_id),
    FOREIGN KEY (scope_id, research_id)
        REFERENCES research_staging.research_artifact_sets ON DELETE CASCADE
);

-- Legacy schema-16 agents can still delete roots after an image rollback.
CREATE FUNCTION research_staging.delete_portal_presentation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $cleanup$
BEGIN
    DELETE FROM research_staging.portal_presentations
      WHERE scope_id = OLD.scope_id AND research_id = OLD.research_id;
    RETURN NULL;
END;
$cleanup$;

CREATE TRIGGER delete_portal_presentation
AFTER UPDATE OF deleted ON research_staging.research_artifact_sets
FOR EACH ROW WHEN (NEW.deleted AND NOT OLD.deleted)
EXECUTE FUNCTION research_staging.delete_portal_presentation();
