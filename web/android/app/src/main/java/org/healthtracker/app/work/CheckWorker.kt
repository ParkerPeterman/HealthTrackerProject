package org.healthtracker.app.work

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.healthtracker.app.Api
import org.healthtracker.app.Notify
import org.healthtracker.app.Secure

/**
 * J4: asks the server what is worth a notification (briefing ready, check-in lines from the
 * approved templates, experiment days) and shows each once. Nothing is cached: medication lines
 * are fetched, shown, and dropped (only their ids are remembered).
 */
class CheckWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result {
        val ctx = applicationContext
        if (!Secure.configured(ctx)) return Result.success()
        val seen = ctx.getSharedPreferences("ht_seen_notifications", Context.MODE_PRIVATE)
        try {
            val reply = Api.get(ctx, "/api/notifications/pending")
            val list = reply.getJSONArray("notifications")
            val ed = seen.edit()
            for (i in 0 until list.length()) {
                val n = list.getJSONObject(i)
                val id = n.getString("id")
                if (seen.contains(id)) continue
                Notify.show(ctx, id, n.getString("channel"), n.getString("title"), n.getString("text"))
                ed.putLong(id, System.currentTimeMillis())
            }
            val cutoff = System.currentTimeMillis() - 14L * 24 * 3600 * 1000
            for ((k, v) in seen.all) if ((v as? Long ?: 0L) < cutoff) ed.remove(k)
            ed.apply()
        } catch (e: Exception) { /* offline: next time */ }
        inputData.getString("slot")?.let {  // tomorrow's run of this slot
            Schedule.timedCheck(ctx, java.time.LocalTime.parse(it), androidx.work.ExistingWorkPolicy.APPEND_OR_REPLACE)
        }
        return Result.success()
    }
}
