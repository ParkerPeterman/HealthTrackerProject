-- I5: screen-time features. Active use only: desktop/laptop window time intersected with
-- not-idle spans (input, media in the focused app, gamepad in a game); phone screen-on time with
-- stretches of no app change or touch longer than idle_minutes trimmed from their last event,
-- unless the foreground app was playing media. Idle-but-on time is kept as "unattended".
-- A device that was off or sent nothing is missing (NULL), never zero use. The nightly job
-- recomputes the last 3 days, so late uploads land. device_id 0 is all devices together.
-- Night features (pre-sleep, after bedtime, night pickups, first pickup) belong to the night
-- that ended on `date`, so they line up with that date's sleep. Re-running is safe.

CREATE TABLE IF NOT EXISTS analytics.screen_daily (
    date                    DATE NOT NULL,
    device_id               INT NOT NULL,          -- 0 = all devices
    covered_min             INT NOT NULL,          -- minutes with data (not off, not after the last upload)
    complete                BOOLEAN NOT NULL,      -- enough coverage to count the day
    active_min              NUMERIC(7,1),
    unattended_min          NUMERIC(7,1),          -- screen on, nobody using it
    by_category             JSONB,                 -- category -> active minutes
    by_app                  JSONB,                 -- app -> active minutes (messaging apps only as their category)
    active_reason_min       JSONB,                 -- input / media / gamepad -> minutes (desktop, laptop)
    pickups                 INT,                   -- screen turned on (phone)
    unlocks                 INT,
    notifications           INT,
    notification_taps       INT,
    notification_tap_rate   NUMERIC(4,3),
    notification_wakes      INT,                   -- notifications that turned the screen on
    app_switches_per_hour   NUMERIC(6,1),
    phone_while_desktop_min NUMERIC(7,1),
    longest_work_block_min  NUMERIC(6,1),
    gaming_after_22_min     NUMERIC(6,1),
    sitting_blocks          INT,                   -- hours of computer use with no steps
    pre_sleep_60_min        NUMERIC(5,1),          -- phone use in the hour before sleep onset
    after_bedtime_min       NUMERIC(6,1),          -- phone use after the intended bedtime
    night_pickups           INT,
    first_pickup_after_wake_min NUMERIC(6,1),
    charger_night_share     NUMERIC(4,3),          -- share of the night's heartbeats on the charger
    computed_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (date, device_id)
);

CREATE TABLE IF NOT EXISTS analytics.screen_15min (
    start_utc       TIMESTAMPTZ NOT NULL,
    device_id       INT NOT NULL,                  -- 0 = all devices
    active_min      NUMERIC(4,1) NOT NULL,
    unattended_min  NUMERIC(4,1) NOT NULL,
    top_category    TEXT,
    by_category     JSONB,
    notifications   INT NOT NULL DEFAULT 0,
    pickups         INT NOT NULL DEFAULT 0,
    phone_while_desktop_min NUMERIC(4,1),
    PRIMARY KEY (start_utc, device_id)
);

COMMENT ON TABLE analytics.screen_daily IS 'screen';
COMMENT ON TABLE analytics.screen_15min IS 'screen';

INSERT INTO analytics.rule_parameter (rule_id, name, value, default_value, min_allowed, max_allowed) VALUES
  ('ANALYSIS_SCREENTIME', 'intended_bedtime_h', 23.0, 23.0, 20, 27),   -- local hour; 24.5 = 00:30
  ('ANALYSIS_SCREENTIME', 'min_coverage',       0.5,  0.5,  0.1, 1),   -- share of the day a device needs
  ('ANALYSIS_SCREENTIME', 'wake_seconds',       10,   10,   2, 60)     -- a screen-on this soon after a post is a wake
ON CONFLICT (rule_id, name) DO NOTHING;
