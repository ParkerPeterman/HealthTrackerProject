package org.healthtracker.app.collector

import android.content.Context
import org.healthtracker.app.queue.QueueDb
import org.healthtracker.app.queue.QueuedEvent
import org.json.JSONObject
import java.time.Instant
import java.util.TimeZone
import java.util.UUID

/**
 * Builds ingest events. Privacy (Section I): only package names, notification channel id and
 * category, timestamps, removal reasons, and screen/unlock state ever go into an event. Never
 * notification extras, titles, or text.
 */
object Events {
    fun uuid(vararg parts: Any): String = UUID.nameUUIDFromBytes(parts.joinToString(":").toByteArray()).toString()
    fun iso(ms: Long): String = Instant.ofEpochMilli(ms).toString()
    fun tz(ms: Long): Int = TimeZone.getDefault().getOffset(ms) / 60_000

    fun put(ctx: Context, uuid: String, type: String, body: JSONObject) {
        body.put("uuid", uuid).put("type", type)
        QueueDb.get(ctx).events().put(QueuedEvent(uuid = uuid, type = type, json = body.toString(),
                                                  createdAt = System.currentTimeMillis()))
    }

    fun session(ctx: Context, pkg: String, start: Long, end: Long, hint: String?) {
        if (end <= start) return
        put(ctx, uuid("fg", pkg, start), "screen_session", JSONObject()
            .put("app", pkg).put("start_utc", iso(start)).put("end_utc", iso(end)).put("tz_offset_min", tz(start))
            .apply { if (hint != null) put("hint", hint) })
    }

    fun presence(ctx: Context, key: String, start: Long, end: Long, reason: String?, app: String? = null) {
        if (end <= start) return
        put(ctx, uuid("presence", key, start), "presence", JSONObject()
            .put("state", "active").put("start_utc", iso(start)).put("end_utc", iso(end)).put("tz_offset_min", tz(start))
            .apply { if (reason != null) put("active_reason", reason); if (app != null) put("app", app) })
    }

    fun mark(ctx: Context, kind: String, at: Long) {
        put(ctx, uuid("mark", kind, at), "unlock", JSONObject().put("kind", kind).put("at_utc", iso(at)).put("tz_offset_min", tz(at)))
    }

    fun gap(ctx: Context, start: Long, end: Long, reason: String) {
        if (end <= start) return
        put(ctx, uuid("gap", start), "gap", JSONObject().put("start_utc", iso(start)).put("end_utc", iso(end)).put("reason", reason))
    }
}
