-- I9: what the Screens pages need beyond the I5 features. Re-running is safe.
-- Deep-work blocks for the Focus calendar: [[start minute of the day, minutes], ...], work blocks of 25+ min.
ALTER TABLE analytics.screen_daily ADD COLUMN IF NOT EXISTS work_blocks JSONB;
-- First hour after waking: phone minutes in it (the sleep boundary view).
ALTER TABLE analytics.screen_daily ADD COLUMN IF NOT EXISTS first_hour_phone_min NUMERIC(4,1);
