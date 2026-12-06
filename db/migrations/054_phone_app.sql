-- I4 + J: the phone collector and the native app.
-- * unlock_event gains 'interaction' (Android USAGE_EVENT USER_INTERACTION): a touch-driven
--   event, used by I5 to trim screen-on spans nobody was using.
-- * notifications the app already showed, so a second phone or a reinstall doesn't repeat them.
-- Re-running is safe.

ALTER TABLE core.unlock_event DROP CONSTRAINT IF EXISTS unlock_event_kind_check;
ALTER TABLE core.unlock_event ADD CONSTRAINT unlock_event_kind_check
    CHECK (kind IN ('unlock', 'screen_on', 'interaction'));

INSERT INTO analytics.rule_parameter (rule_id, name, value, default_value, min_allowed, max_allowed) VALUES
  ('ANALYSIS_SCREENTIME', 'phone_silent_hours', 6, 6, 2, 48),   -- alert: the phone sent nothing this long while awake
  ('ANALYSIS_SCREENTIME', 'min_app_version',   1, 1, 1, 100000) -- J3: the API needs at least this app version code
ON CONFLICT (rule_id, name) DO NOTHING;

-- Media spans name the app that was playing: on the phone, playback only keeps a screen-on span
-- active while that app is in the foreground (I5).
ALTER TABLE core.presence_span ADD COLUMN IF NOT EXISTS app TEXT;

-- J2: entries made offline carry a client UUID; replaying the queue after a reconnect is an upsert.
ALTER TABLE core.food_entry  ADD COLUMN IF NOT EXISTS client_uuid UUID;
ALTER TABLE core.water_entry ADD COLUMN IF NOT EXISTS client_uuid UUID;
CREATE UNIQUE INDEX IF NOT EXISTS food_entry_client_uuid  ON core.food_entry (client_uuid)  WHERE client_uuid IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS water_entry_client_uuid ON core.water_entry (client_uuid) WHERE client_uuid IS NOT NULL;
