package org.healthtracker.app.work

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.healthtracker.app.Api
import org.healthtracker.app.BuildConfig
import org.healthtracker.app.Notify
import org.healthtracker.app.Secure
import org.healthtracker.app.collector.NotifListener
import org.healthtracker.app.collector.UsageCollector
import org.healthtracker.app.queue.QueueDb
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/**
 * I4: read new usage events, then send the queue in order, deleting only what the server
 * acknowledges. Every 15 min on unmetered networks, hourly on cellular (Schedule). If unsent data
 * gets near Android's 7-day limit for usage events, a local notification says so.
 */
class UploadWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    companion object {
        const val BATCH = 500
        const val WARN_HOURS = 5 * 24
    }

    override fun doWork(): Result {
        val ctx = applicationContext
        val now = System.currentTimeMillis()
        runCatching { UsageCollector(ctx).collect(now) }
        runCatching { NotifListener.openMedia(ctx, now) }
        if (!Secure.configured(ctx)) return Result.success()
        val dao = QueueDb.get(ctx).events()
        val prefs = ctx.getSharedPreferences("ht_upload", Context.MODE_PRIVATE)
        try {
            while (true) {
                val batch = dao.oldest(BATCH)
                if (batch.isEmpty()) break
                val events = JSONArray()
                for (e in batch) events.put(JSONObject(e.json).put("seq", e.seq))
                val reply = Api.postGzip(ctx, "/api/ingest/screen",
                                         JSONObject().put("app_version", BuildConfig.VERSION_NAME).put("events", events).toString())
                val acked = reply.optLong("acked_seq", 0)
                dao.ackUpTo(acked)
                if (acked < batch.last().seq) break  // the server is behind this device's numbering; try later
            }
            Api.postGzip(ctx, "/api/ingest/screen", JSONObject().put("app_version", BuildConfig.VERSION_NAME)
                .put("events", JSONArray().put(heartbeat(ctx, dao.count(), dao.oldestCreated(), now))).toString())
            prefs.edit().putLong("last_ok", now).apply()
        } catch (e: Exception) {
            prefs.edit().putString("last_error", e.message?.take(200)).apply()
        }
        warnIfStale(ctx, prefs.getLong("last_ok", 0L), dao.oldestCreated(), now)
        return Result.success()  // periodic: the next run retries; the queue keeps everything
    }

    private fun heartbeat(ctx: Context, queued: Int, oldest: Long?, now: Long): JSONObject {
        val bat = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = bat?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = bat?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val plugged = (bat?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        return JSONObject().put("type", "heartbeat").put("seq", 0).put("uuid", UUID.randomUUID().toString())
            .put("at_utc", java.time.Instant.ofEpochMilli(now).toString()).put("app_version", BuildConfig.VERSION_NAME)
            .put("queue_events", queued)
            .put("oldest_unsent_h", if (oldest != null) (now - oldest) / 3_600_000.0 else 0.0)
            .apply { if (level >= 0) put("battery_pct", level * 100 / scale) }
            .put("charging", plugged)
    }

    private fun warnIfStale(ctx: Context, lastOk: Long, oldest: Long?, now: Long) {
        val hours = if (oldest != null) (now - oldest) / 3_600_000 else 0
        if (hours >= WARN_HOURS) {
            Notify.show(ctx, "sync-stale", "sync", "Screen data hasn't synced",
                        "Unsent data is ${hours / 24} days old and Android keeps usage events about 7 days. " +
                            "Check Tailscale, then open the app.")
        }
    }
}
