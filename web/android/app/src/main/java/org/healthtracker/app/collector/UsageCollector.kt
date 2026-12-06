package org.healthtracker.app.collector

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.pm.ApplicationInfo
import android.os.Build
import android.os.Process

/**
 * I4: foreground app sessions, screen-on spans, unlocks, touches, and shutdowns from
 * UsageStatsManager, since the last run. What was still open at the end of the last run (the
 * foreground app, a screen-on span) is carried in preferences, so a session that spans runs keeps
 * one id and simply grows. Android keeps usage events only about 7 days: a run that finds its
 * cursor older than that records the lost stretch as missing data.
 */
class UsageCollector(private val ctx: Context) {
    private val prefs = ctx.getSharedPreferences("ht_usage", Context.MODE_PRIVATE)
    private val hints = HashMap<String, String?>()

    companion object {
        const val KEEP_MS = 7L * 24 * 3600 * 1000
        const val BOOT_SLACK_MS = 2_000L
        fun hasAccess(ctx: Context): Boolean {
            val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
            val mode = ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName)
            return mode == AppOpsManager.MODE_ALLOWED
        }
    }

    fun cursor(): Long = prefs.getLong("cursor", 0L)

    private fun hint(pkg: String): String? = hints.getOrPut(pkg) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return@getOrPut null
        try {
            when (ctx.packageManager.getApplicationInfo(pkg, 0).category) {
                ApplicationInfo.CATEGORY_GAME -> "game"; ApplicationInfo.CATEGORY_AUDIO -> "audio"
                ApplicationInfo.CATEGORY_VIDEO -> "video"; ApplicationInfo.CATEGORY_SOCIAL -> "social"
                ApplicationInfo.CATEGORY_NEWS -> "news"; ApplicationInfo.CATEGORY_MAPS -> "maps"
                ApplicationInfo.CATEGORY_PRODUCTIVITY -> "productivity"; else -> null
            }
        } catch (e: Exception) { null }
    }

    /** Reads new usage events into the queue. Returns how many events were read. */
    fun collect(now: Long = System.currentTimeMillis()): Int {
        if (!hasAccess(ctx)) return 0
        val end = now - 2_000
        var begin = cursor().takeIf { it > 0 } ?: (now - 24L * 3600 * 1000)
        if (begin < now - KEEP_MS + 3600_000) {  // the phone has already thrown some away
            Events.gap(ctx, begin, now - KEEP_MS + 3600_000, "no_data")
            begin = now - KEEP_MS + 3600_000
        }
        var fgPkg = prefs.getString("fg_pkg", null)
        var fgStart = prefs.getLong("fg_start", 0L)
        var screenStart = prefs.getLong("screen_start", 0L)
        var last = prefs.getLong("last_event", begin)
        var shutdownAt = prefs.getLong("shutdown_at", 0L)
        val usm = ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val events = usm.queryEvents(begin, end)
        val e = UsageEvents.Event()
        var n = 0

        fun closeFg(at: Long) {
            val p = fgPkg
            if (p != null && fgStart > 0) Events.session(ctx, p, fgStart, at, hint(p))
            fgPkg = null; fgStart = 0L
        }
        fun closeScreen(at: Long) {
            if (screenStart > 0) Events.presence(ctx, "screen", screenStart, at, null)
            screenStart = 0L
        }

        while (events.hasNextEvent()) {
            events.getNextEvent(e)
            val t = e.timeStamp
            n++
            when (e.eventType) {
                UsageEvents.Event.ACTIVITY_RESUMED -> if (e.packageName != fgPkg) { closeFg(t); fgPkg = e.packageName; fgStart = t }
                UsageEvents.Event.SCREEN_INTERACTIVE -> { if (screenStart == 0L) screenStart = t; Events.mark(ctx, "screen_on", t) }
                UsageEvents.Event.SCREEN_NON_INTERACTIVE -> { closeFg(t); closeScreen(t) }
                UsageEvents.Event.KEYGUARD_HIDDEN -> Events.mark(ctx, "unlock", t)
                UsageEvents.Event.USER_INTERACTION -> Events.mark(ctx, "interaction", t)
                UsageEvents.Event.DEVICE_SHUTDOWN -> { closeFg(t); closeScreen(t); shutdownAt = t }
                UsageEvents.Event.DEVICE_STARTUP -> {
                    // No shutdown event (the battery died): cap what was open at the last event seen.
                    // Spans that began with this boot (logged in the same instant) stay open.
                    val off = if (shutdownAt > 0) shutdownAt else last
                    if (fgStart in 1 until t - BOOT_SLACK_MS) closeFg(off)
                    if (screenStart in 1 until t - BOOT_SLACK_MS) closeScreen(off)
                    if (t - off > BOOT_SLACK_MS) Events.gap(ctx, off, t, "off")
                    shutdownAt = 0L
                }
            }
            last = t
        }
        // Screen state unknown (first run, or its event fell before the cursor): ask the phone.
        val pm = ctx.getSystemService(Context.POWER_SERVICE) as android.os.PowerManager
        if (screenStart == 0L && pm.isInteractive) screenStart = maxOf(begin, if (fgStart > 0) fgStart else end)
        // Still open: send them as they stand; the next run extends the same ids.
        fgPkg?.let { if (screenStart > 0) Events.session(ctx, it, fgStart, end, hint(it)) }
        if (screenStart > 0) Events.presence(ctx, "screen", screenStart, end, null)
        prefs.edit().putLong("cursor", end).putString("fg_pkg", fgPkg).putLong("fg_start", fgStart)
            .putLong("screen_start", screenStart).putLong("last_event", last).putLong("shutdown_at", shutdownAt).apply()
        return n
    }
}
