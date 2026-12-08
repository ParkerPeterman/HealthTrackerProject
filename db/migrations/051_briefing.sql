-- K1-K3: the detailed daily briefing. Code builds descriptive observations every day (recovery,
-- near misses, training, nutrition, outlook, learning); the LLM phrases one section per call, and
-- every sentence must cite the observations or actions it rests on. A section that fails the
-- guard after one retry falls back to its own deterministic template, alone. COMP_BRIEFING starts
-- live: it only describes and adds no new advice (a judgment call, recorded in the progress notes).
-- Re-running is safe.

CREATE TABLE IF NOT EXISTS analytics.briefing_section (
    recommendation_id BIGINT NOT NULL REFERENCES analytics.recommendation(id) ON DELETE CASCADE,
    section       TEXT NOT NULL CHECK (section IN ('recovery', 'training', 'nutrition', 'outlook')),
    position      SMALLINT NOT NULL,
    sentences     JSONB NOT NULL,   -- [{text, refs: [observation id | "act_<action id>"]}]
    observations  JSONB NOT NULL,   -- [{id, group, text, values}] exactly what the call saw
    actions       JSONB NOT NULL,   -- [{id, ref, text}] the visible actions in this section
    source        TEXT NOT NULL CHECK (source IN ('llm', 'template', 'template_fallback')),
    guard         JSONB NOT NULL,   -- {passed, attempts, problems}
    shown         BOOLEAN NOT NULL, -- COMP_BRIEFING live and ANALYSIS_BRIEFING.detailed = 1
    computed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (recommendation_id, section)
);

INSERT INTO analytics.rule (rule_id, domain, description, rationale, evidence_level, source_ref, min_history_days, status) VALUES
  ('COMP_BRIEFING', 'analysis', 'Detailed daily briefing: observations by section, each sentence citing its numbers (K1-K3)',
   'Describes only; adds no advice', 'heuristic', NULL, 0, 'active'),
  ('ANALYSIS_BRIEFING', 'analysis', 'Daily briefing settings (K1-K3)', NULL, 'heuristic', NULL, 0, 'active')
ON CONFLICT (rule_id) DO NOTHING;

INSERT INTO analytics.rule_parameter (rule_id, name, value, default_value, min_allowed, max_allowed) VALUES
  ('ANALYSIS_BRIEFING', 'detailed',   1,   1,    0,   1),   -- 1 detailed (sections), 0 brief (summary + actions)
  ('ANALYSIS_BRIEFING', 'near_frac',  0.2, 0.2,  0.05, 0.5), -- a near miss: every unmet condition within this x its scale
  ('ANALYSIS_BRIEFING', 'usual_days', 14,  14,   7,   60)   -- "usual" bedtime and sleep: the mean or median of this many nights
ON CONFLICT (rule_id, name) DO NOTHING;
