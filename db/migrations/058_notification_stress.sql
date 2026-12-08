-- I7: the notification event study (stats/notification_stress.py), weekly, shadow until
-- COMP_SCREEN_EFFECTS is live. One row per app and channel (messaging only as its category),
-- kind 'notification' or 'open' (opens are association only). Re-running is safe.

CREATE TABLE IF NOT EXISTS analytics.notification_stress_effect (
    computed_on  DATE NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('notification', 'open')),
    package      TEXT NOT NULL,          -- 'messaging_people' for the whole category
    channel_id   TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL,
    n_events     INT NOT NULL,
    raw_mean     NUMERIC(6,2),           -- unpooled mean change, minus the shuffled baseline
    estimate     NUMERIC(6,2),           -- pooled (channel -> app -> category), minus the shuffled baseline
    sd           NUMERIC(6,3),
    lo80         NUMERIC(6,2),
    hi80         NUMERIC(6,2),
    p_direction  NUMERIC(5,3),
    p_perm       NUMERIC(5,3),           -- share of within-day shuffles as far from zero
    pre_trend    NUMERIC(6,2),           -- stress change in the 15 minutes before, vs the 15 before that
    status       TEXT NOT NULL CHECK (status IN ('too_early', 'pre_trend', 'no_effect', 'effect')),
    confidence   TEXT,
    text         TEXT NOT NULL,
    PRIMARY KEY (computed_on, kind, package, channel_id)
);
COMMENT ON TABLE analytics.notification_stress_effect IS 'screen';

INSERT INTO analytics.rule (rule_id, domain, description, rationale, evidence_level, source_ref, min_history_days, status) VALUES
  ('COMP_SCREEN_EFFECTS', 'analysis', 'Notification and app-open stress effects shown (I7)', NULL, 'heuristic',
   'Event study on Garmin stress, controls, pooling, pre-trend and permutation checks', 42, 'shadow')
ON CONFLICT (rule_id) DO NOTHING;

INSERT INTO analytics.rule_parameter (rule_id, name, value, default_value, min_allowed, max_allowed) VALUES
  ('ANALYSIS_SCREENTIME', 'min_notification_events', 30, 30, 10, 500),  -- per app or channel before any finding
  ('ANALYSIS_SCREENTIME', 'permutations',            200, 200, 50, 2000)
ON CONFLICT (rule_id, name) DO NOTHING;
