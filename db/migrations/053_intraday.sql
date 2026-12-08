-- I2: Garmin intraday series. Stress (about every 3 min), Body Battery, and 15-minute steps, from
-- the stress and steps endpoints, plus the overnight arrays some sleep payloads already carry.
-- Missing samples stay missing (Garmin's -1 off-wrist and -2 too-much-motion are not stored as
-- values). Each stress sample is marked when it falls in a sleep window or an activity, so the
-- notification event study (I7) can leave those out. Re-running is safe.

CREATE TABLE IF NOT EXISTS core.intraday_stress (
    ts           TIMESTAMPTZ PRIMARY KEY,
    stress       SMALLINT NOT NULL CHECK (stress BETWEEN 0 AND 100),
    in_sleep     BOOLEAN NOT NULL DEFAULT FALSE,
    in_activity  BOOLEAN NOT NULL DEFAULT FALSE,
    source       TEXT NOT NULL DEFAULT 'stress' CHECK (source IN ('stress', 'sleep'))
);

CREATE TABLE IF NOT EXISTS core.intraday_body_battery (
    ts      TIMESTAMPTZ PRIMARY KEY,
    level   SMALLINT NOT NULL CHECK (level BETWEEN 0 AND 100)
);

CREATE TABLE IF NOT EXISTS core.intraday_steps (
    start_utc       TIMESTAMPTZ PRIMARY KEY,
    end_utc         TIMESTAMPTZ NOT NULL,
    steps           INT NOT NULL CHECK (steps >= 0),
    activity_level  TEXT          -- Garmin's primaryActivityLevel: sedentary, active, highlyActive, sleeping, none
);
