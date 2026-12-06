-- I6: screen use as an exposure, and as an outcome. Dose hypotheses (B1 only), read from the
-- all-devices screen features joined into the daily frame as scr_* columns (days in a device's
-- first 14 days are left out: burn-in, people behave differently when they know they're watched).
-- Night features belong to the night that ended on the date, so they pair with that date's sleep
-- at lag 0; daytime use pairs with that night's sleep at lag 1.
-- Priors: only the two verified sources below, and only where their measures fit; everything
-- else is Normal(0, 0.5 SD). Re-running is safe.

INSERT INTO analytics.hypothesis (exposure, outcome, lag_days, rationale, status, kind) VALUES
  ('scr_after_bedtime_min',   'sleep_score',      0, 'Phone use after the intended bedtime and that night''s sleep', 'queued', 'dose'),
  ('scr_after_bedtime_min',   'sleep_total_min',  0, 'Phone use after bedtime and sleep duration', 'queued', 'dose'),
  ('scr_after_bedtime_min',   'hrv',              0, 'Phone use after bedtime and overnight HRV', 'queued', 'dose'),
  ('scr_after_bedtime_min',   'resting_hr',       0, 'Phone use after bedtime and overnight resting HR', 'queued', 'dose'),
  ('scr_after_bedtime_min',   'sri_7d',           0, 'Phone use after bedtime and sleep regularity', 'queued', 'dose'),
  ('scr_pre_sleep_60_min',    'sleep_score',      0, 'Phone use in the hour before sleep', 'queued', 'dose'),
  ('scr_pre_sleep_60_min',    'sleep_midpoint_min', 0, 'Phone use before sleep and the sleep midpoint', 'queued', 'dose'),
  ('scr_night_pickups',       'sleep_score',      0, 'Pickups during the night', 'queued', 'dose'),
  ('scr_night_pickups',       'hrv',              0, 'Pickups during the night and overnight HRV', 'queued', 'dose'),
  ('scr_gaming_after_22_min', 'sleep_score',      1, 'Late gaming and that night''s sleep', 'queued', 'dose'),
  ('scr_gaming_after_22_min', 'sleep_midpoint_min', 1, 'Late gaming and the sleep midpoint', 'queued', 'dose'),
  ('scr_notifications',       'avg_stress',       0, 'Notification volume and the day''s Garmin stress', 'queued', 'dose'),
  ('scr_notification_wakes',  'avg_stress',       0, 'Notifications that woke the screen and the day''s stress', 'queued', 'dose'),
  ('scr_notifications',       'mood',             0, 'Notification volume and mood', 'queued', 'dose'),
  ('scr_pickups',             'avg_stress',       0, 'Pickups and the day''s stress', 'queued', 'dose'),
  ('scr_pickups',             'energy',           1, 'Pickups and next-day energy', 'queued', 'dose'),
  ('scr_app_switches_per_hour', 'energy',         1, 'Fragmented attention and next-day energy', 'queued', 'dose'),
  ('scr_social_min',          'mood',             1, 'Social media minutes and next-day mood', 'queued', 'dose'),
  ('scr_video_min',           'sleep_score',      1, 'Video minutes and that night''s sleep', 'queued', 'dose'),
  -- screen use as the outcome: a short night, a low HRV morning, or a hard day, then how the day's attention went
  ('sleep_total_min',         'scr_app_switches_per_hour', 0, 'After a short night: more app switching', 'queued', 'dose'),
  ('sleep_total_min',         'scr_social_min',   0, 'After a short night: more social media', 'queued', 'dose'),
  ('hrv_z_30d',               'scr_video_min',    0, 'Low HRV mornings and video minutes', 'queued', 'dose'),
  ('hrv_z_30d',               'scr_app_switches_per_hour', 0, 'Low HRV mornings and app switching', 'queued', 'dose'),
  ('session_load',            'scr_video_min',    0, 'Hard training days and evening video', 'queued', 'dose'),
  ('session_load',            'scr_social_min',   0, 'Hard training days and social media', 'queued', 'dose')
ON CONFLICT DO NOTHING;

INSERT INTO knowledge.effect_priors (exposure, outcome, lag_days, mean_sd, sd_sd, source, notes) VALUES
  ('scr_notifications', 'mood', 0, -0.2, 0.5,
   'Kushlev, Proulx & Dunn 2016, CHI ''16 ("Silence your phones"); Fitz et al. 2019, Computers in Human Behavior 101:84-94',
   'Both randomized notification exposure within people: alerts on (or unbatched) worsened self-reported attention and well-being. Direction only; magnitude the conventional small effect with a wide SD. Not used for Garmin stress, which neither measured.')
ON CONFLICT (exposure, outcome, lag_days) DO NOTHING;
