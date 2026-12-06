"""Section I: screen and device usage.

Privacy rules (non-negotiable): never notification text or titles, window titles, full URLs, or
message content. Only device, app package or window class, notification channel id and category,
browser domain, timestamps, durations, removal reason, and screen and unlock state. Messaging apps
are a category (`messaging_people`) and are never analysed below it for who or what.

Every table that holds screen data is commented 'screen' and listed here (a test keeps the two in
step). Screen data reaches the LLM only as the briefing's aggregated observations (K1).
"""

SCREEN_TABLES = ("core.device", "core.screen_session", "core.presence_span", "core.notification_event",
                 "core.unlock_event", "core.device_heartbeat", "core.device_gap", "knowledge.app_category",
                 "analytics.screen_daily", "analytics.screen_15min", "analytics.notification_stress_effect",
                 "analytics.screen_advice")

CATEGORIES = ("messaging_people", "social", "video", "games", "browser", "work", "email", "music", "news",
              "shopping", "health", "navigation", "reading", "system", "other")
