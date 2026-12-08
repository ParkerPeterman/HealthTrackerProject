-- I1: devices and screen usage. Collectors on the phone, desktop, and laptop send batches of
-- events to POST /api/ingest/screen with a per-device bearer token (only its SHA-256 is stored).
-- Every event carries a device-generated UUID, so a re-sent event updates in place.
--
-- Privacy: never notification text or titles, window titles, full URLs, or message content.
-- Only device, app package or window class, notification channel id and category, browser
-- domain, timestamps, durations, removal reason, and screen/unlock state. Every table here is
-- commented 'screen' (screen.SCREEN_TABLES lists them; a test keeps the two in step) and none
-- reaches the LLM except as the briefing's aggregated observations (K1).
-- Re-running is safe.

ALTER TABLE raw.ingest DROP CONSTRAINT IF EXISTS ingest_source_check;
ALTER TABLE raw.ingest ADD CONSTRAINT ingest_source_check
    CHECK (source IN ('garmin', 'garmin_fit', 'cronometer_import', 'app', 'open_meteo', 'device'));

CREATE TABLE IF NOT EXISTS core.device (
    id           SERIAL PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL CHECK (kind IN ('phone', 'desktop', 'laptop')),
    token_hash   TEXT NOT NULL UNIQUE,          -- sha256 of the bearer token; the token is shown once
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    joined_on    DATE NOT NULL DEFAULT current_date,  -- I6 burn-in counts from here
    last_seen    TIMESTAMPTZ,
    last_seq     BIGINT NOT NULL DEFAULT 0,     -- highest event sequence number acknowledged
    app_version  TEXT,
    active       BOOLEAN NOT NULL DEFAULT TRUE
);

-- Foreground app (phone) or focused window (desktop) spans. `category` is resolved from
-- knowledge.app_category at ingest and again whenever the owner edits a category.
CREATE TABLE IF NOT EXISTS core.screen_session (
    device_id     INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid          UUID NOT NULL,
    app           TEXT NOT NULL,               -- package or window class, lower case
    domain        TEXT,                        -- browser tabs: the registrable domain only
    category      TEXT NOT NULL DEFAULT 'other',
    hint          TEXT,                        -- the device's own category hint (Android app category)
    start_utc     TIMESTAMPTZ NOT NULL,
    end_utc       TIMESTAMPTZ NOT NULL,
    tz_offset_min SMALLINT NOT NULL DEFAULT 0,
    source_event  TEXT,                        -- the collector's own event id (AW event id, usage event key)
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid),
    CHECK (end_utc >= start_utc)
);
CREATE INDEX IF NOT EXISTS screen_session_time ON core.screen_session (start_utc);

-- Input presence: when the device was in use (active) or on but unattended (idle), and which
-- rule kept a span active (input, media playing, gamepad). Phone: interactive screen spans.
CREATE TABLE IF NOT EXISTS core.presence_span (
    device_id     INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid          UUID NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('active', 'idle')),
    active_reason TEXT CHECK (active_reason IN ('input', 'media', 'gamepad')),
    start_utc     TIMESTAMPTZ NOT NULL,
    end_utc       TIMESTAMPTZ NOT NULL,
    tz_offset_min SMALLINT NOT NULL DEFAULT 0,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid),
    CHECK (end_utc >= start_utc)
);
CREATE INDEX IF NOT EXISTS presence_span_time ON core.presence_span (start_utc);

CREATE TABLE IF NOT EXISTS core.notification_event (
    device_id         INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid              UUID NOT NULL,
    package           TEXT NOT NULL,
    channel_id        TEXT,
    category          TEXT,                    -- Android Notification.category (msg, email, ...)
    posted_at         TIMESTAMPTZ NOT NULL,
    removed_at        TIMESTAMPTZ,
    removal_reason    TEXT,                    -- click, cancel, app_cancel, timeout, group, ...
    screen_on_at_post BOOLEAN,
    woke_screen       BOOLEAN,
    seconds_to_pickup INT,
    tz_offset_min     SMALLINT NOT NULL DEFAULT 0,
    received_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid)
);
CREATE INDEX IF NOT EXISTS notification_event_time ON core.notification_event (posted_at);

CREATE TABLE IF NOT EXISTS core.unlock_event (
    device_id     INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid          UUID NOT NULL,
    at_utc        TIMESTAMPTZ NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'unlock' CHECK (kind IN ('unlock', 'screen_on')),
    tz_offset_min SMALLINT NOT NULL DEFAULT 0,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid)
);
CREATE INDEX IF NOT EXISTS unlock_event_time ON core.unlock_event (at_utc);

CREATE TABLE IF NOT EXISTS core.device_heartbeat (
    device_id        INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid             UUID NOT NULL,
    at_utc           TIMESTAMPTZ NOT NULL,
    app_version      TEXT,
    queue_events     INT,                      -- events waiting on the device
    oldest_unsent_h  NUMERIC(6,1),             -- age of the oldest unsent event, hours
    battery_pct      SMALLINT,
    charging         BOOLEAN,
    received_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid)
);
CREATE INDEX IF NOT EXISTS device_heartbeat_time ON core.device_heartbeat (device_id, at_utc);

-- Spans the device was off or sent no data: missing, never zero use.
CREATE TABLE IF NOT EXISTS core.device_gap (
    device_id     INT NOT NULL REFERENCES core.device(id) ON DELETE CASCADE,
    uuid          UUID NOT NULL,
    start_utc     TIMESTAMPTZ NOT NULL,
    end_utc       TIMESTAMPTZ NOT NULL,
    reason        TEXT NOT NULL CHECK (reason IN ('off', 'no_data', 'collector_stopped')),
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, uuid),
    CHECK (end_utc >= start_utc)
);

-- Package / window class / browser domain -> category. Editable in Settings (source 'owner').
CREATE TABLE IF NOT EXISTS knowledge.app_category (
    pattern   TEXT NOT NULL,
    kind      TEXT NOT NULL CHECK (kind IN ('package', 'window_class', 'domain')),
    category  TEXT NOT NULL CHECK (category IN ('messaging_people', 'social', 'video', 'games', 'browser', 'work',
                                                'email', 'music', 'news', 'shopping', 'health', 'navigation',
                                                'reading', 'system', 'other')),
    label     TEXT,
    source    TEXT NOT NULL DEFAULT 'seed' CHECK (source IN ('seed', 'owner')),
    PRIMARY KEY (kind, pattern)
);

INSERT INTO knowledge.app_category (kind, pattern, category, label) VALUES
  -- Android packages (common public apps; nothing here says which ones I use)
  ('package', 'com.whatsapp', 'messaging_people', 'WhatsApp'),
  ('package', 'org.telegram.messenger', 'messaging_people', 'Telegram'),
  ('package', 'org.thoughtcrime.securesms', 'messaging_people', 'Signal'),
  ('package', 'com.google.android.apps.messaging', 'messaging_people', 'Messages'),
  ('package', 'com.samsung.android.messaging', 'messaging_people', 'Samsung Messages'),
  ('package', 'com.discord', 'messaging_people', 'Discord'),
  ('package', 'com.facebook.orca', 'messaging_people', 'Messenger'),
  ('package', 'com.snapchat.android', 'messaging_people', 'Snapchat'),
  ('package', 'com.google.android.dialer', 'messaging_people', 'Phone'),
  ('package', 'com.samsung.android.dialer', 'messaging_people', 'Phone'),
  ('package', 'com.instagram.android', 'social', 'Instagram'),
  ('package', 'com.zhiliaoapp.musically', 'social', 'TikTok'),
  ('package', 'com.reddit.frontpage', 'social', 'Reddit'),
  ('package', 'com.twitter.android', 'social', 'X'),
  ('package', 'com.facebook.katana', 'social', 'Facebook'),
  ('package', 'com.linkedin.android', 'social', 'LinkedIn'),
  ('package', 'com.bsky.app', 'social', 'Bluesky'),
  ('package', 'com.google.android.youtube', 'video', 'YouTube'),
  ('package', 'com.netflix.mediaclient', 'video', 'Netflix'),
  ('package', 'tv.twitch.android.app', 'video', 'Twitch'),
  ('package', 'com.spotify.music', 'music', 'Spotify'),
  ('package', 'com.google.android.apps.youtube.music', 'music', 'YouTube Music'),
  ('package', 'com.android.chrome', 'browser', 'Chrome'),
  ('package', 'org.mozilla.firefox', 'browser', 'Firefox'),
  ('package', 'com.sec.android.app.sbrowser', 'browser', 'Samsung Internet'),
  ('package', 'com.google.android.gm', 'email', 'Gmail'),
  ('package', 'com.microsoft.office.outlook', 'email', 'Outlook'),
  ('package', 'com.google.android.apps.maps', 'navigation', 'Maps'),
  ('package', 'com.garmin.android.apps.connectmobile', 'health', 'Garmin Connect'),
  ('package', 'com.amazon.mShop.android.shopping', 'shopping', 'Amazon'),
  ('package', 'com.google.android.apps.nexuslauncher', 'system', 'Launcher'),
  ('package', 'com.sec.android.app.launcher', 'system', 'Launcher'),
  ('package', 'com.android.systemui', 'system', 'System UI'),
  ('package', 'com.android.settings', 'system', 'Settings'),
  -- Desktop window classes (KDE / GNOME on Wayland report the app id)
  ('window_class', 'firefox', 'browser', 'Firefox'),
  ('window_class', 'org.mozilla.firefox', 'browser', 'Firefox'),
  ('window_class', 'google-chrome', 'browser', 'Chrome'),
  ('window_class', 'chromium', 'browser', 'Chromium'),
  ('window_class', 'brave-browser', 'browser', 'Brave'),
  ('window_class', 'code', 'work', 'VS Code'),
  ('window_class', 'jetbrains-pycharm', 'work', 'PyCharm'),
  ('window_class', 'org.kde.konsole', 'work', 'Konsole'),
  ('window_class', 'org.gnome.terminal', 'work', 'Terminal'),
  ('window_class', 'org.gnome.ptyxis', 'work', 'Terminal'),
  ('window_class', 'kitty', 'work', 'kitty'),
  ('window_class', 'libreoffice', 'work', 'LibreOffice'),
  ('window_class', 'obsidian', 'reading', 'Obsidian'),
  ('window_class', 'thunderbird', 'email', 'Thunderbird'),
  ('window_class', 'discord', 'messaging_people', 'Discord'),
  ('window_class', 'signal', 'messaging_people', 'Signal'),
  ('window_class', 'steam', 'games', 'Steam'),
  ('window_class', 'steam_app', 'games', 'Steam game'),
  ('window_class', 'spotify', 'music', 'Spotify'),
  ('window_class', 'mpv', 'video', 'mpv'),
  ('window_class', 'vlc', 'video', 'VLC'),
  ('window_class', 'org.kde.dolphin', 'system', 'Dolphin'),
  ('window_class', 'org.gnome.nautilus', 'system', 'Files'),
  ('window_class', 'systemsettings', 'system', 'Settings'),
  -- Browser domains (when the focused app is a browser)
  ('domain', 'youtube.com', 'video', 'YouTube'),
  ('domain', 'netflix.com', 'video', 'Netflix'),
  ('domain', 'twitch.tv', 'video', 'Twitch'),
  ('domain', 'reddit.com', 'social', 'Reddit'),
  ('domain', 'x.com', 'social', 'X'),
  ('domain', 'instagram.com', 'social', 'Instagram'),
  ('domain', 'facebook.com', 'social', 'Facebook'),
  ('domain', 'bsky.app', 'social', 'Bluesky'),
  ('domain', 'github.com', 'work', 'GitHub'),
  ('domain', 'stackoverflow.com', 'work', 'Stack Overflow'),
  ('domain', 'docs.google.com', 'work', 'Google Docs'),
  ('domain', 'mail.google.com', 'email', 'Gmail'),
  ('domain', 'web.whatsapp.com', 'messaging_people', 'WhatsApp'),
  ('domain', 'discord.com', 'messaging_people', 'Discord'),
  ('domain', 'amazon.com', 'shopping', 'Amazon'),
  ('domain', 'news.ycombinator.com', 'news', 'Hacker News'),
  ('domain', 'wikipedia.org', 'reading', 'Wikipedia')
ON CONFLICT (kind, pattern) DO NOTHING;

COMMENT ON TABLE core.device IS 'screen';
COMMENT ON TABLE core.screen_session IS 'screen';
COMMENT ON TABLE core.presence_span IS 'screen';
COMMENT ON TABLE core.notification_event IS 'screen';
COMMENT ON TABLE core.unlock_event IS 'screen';
COMMENT ON TABLE core.device_heartbeat IS 'screen';
COMMENT ON TABLE core.device_gap IS 'screen';
COMMENT ON TABLE knowledge.app_category IS 'screen';

-- Screen-time settings. Not ANALYSIS_SCREEN: that name already holds the B6 exploratory screen.
INSERT INTO analytics.rule (rule_id, domain, description, rationale, evidence_level, source_ref, min_history_days, status) VALUES
  ('ANALYSIS_SCREENTIME', 'analysis', 'Screen and device usage settings (Section I)', NULL, 'heuristic', NULL, 0, 'active')
ON CONFLICT (rule_id) DO NOTHING;

INSERT INTO analytics.rule_parameter (rule_id, name, value, default_value, min_allowed, max_allowed) VALUES
  ('ANALYSIS_SCREENTIME', 'idle_minutes',      5,  5,  1, 30),  -- no input this long is idle, counted from the last input
  ('ANALYSIS_SCREENTIME', 'max_batch_events', 5000, 5000, 100, 50000)
ON CONFLICT (rule_id, name) DO NOTHING;
