-- I8: ranked suggestions for notifications and late phone use (screen/advice.py), weekly, shadow
-- until COMP_SCREEN_ADVICE is live. Each is started as a B7 block experiment. Re-running is safe.

CREATE TABLE IF NOT EXISTS analytics.screen_advice (
    computed_on DATE NOT NULL,
    id          TEXT NOT NULL,              -- '<step>:<package>|<channel>'
    rank        INT NOT NULL,               -- smallest change first
    kind        TEXT NOT NULL CHECK (kind IN ('stress', 'sleep', 'noisy')),
    package     TEXT NOT NULL,
    channel_id  TEXT NOT NULL DEFAULT '',
    step        TEXT NOT NULL CHECK (step IN ('mute', 'batch', 'dnd', 'uninstall')),
    label       TEXT NOT NULL,
    text        TEXT NOT NULL,              -- a fixed template, filled by code
    evidence    TEXT NOT NULL,
    effect      NUMERIC(6,2),
    PRIMARY KEY (computed_on, id)
);
COMMENT ON TABLE analytics.screen_advice IS 'screen';

INSERT INTO analytics.rule (rule_id, domain, description, rationale, evidence_level, source_ref, min_history_days, status) VALUES
  ('COMP_SCREEN_ADVICE', 'analysis', 'Notification and late-phone suggestions, each a block experiment (I8)', NULL,
   'heuristic', 'Smallest change first; only after I7 or I6 evidence, or a noisy channel', 42, 'shadow')
ON CONFLICT (rule_id) DO NOTHING;
