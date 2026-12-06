package org.healthtracker.app.collector

import android.app.Notification
import android.content.ComponentName
import android.content.Context
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.PowerManager
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * I4: notification timing, and media playback spans. Reads only the package, the channel id, the
 * category, and post/remove times with the removal reason. Never `extras` (title, text, people),
 * never the content intent. Ongoing and foreground-service notifications (music controls, a
 * running upload) and group summaries are not interruptions and are skipped.
 *
 * The same listener permission lets it see which media sessions are playing, so a playing app
 * keeps its screen-on time active (I5) instead of counting as idle.
 */
class NotifListener : NotificationListenerService() {
    private val io = Executors.newSingleThreadExecutor()
    private val open by lazy { getSharedPreferences("ht_notif_open", Context.MODE_PRIVATE) }
    private val media by lazy { getSharedPreferences("ht_media", Context.MODE_PRIVATE) }
    private val callbacks = HashMap<MediaController, MediaController.Callback>()

    private fun skip(sbn: StatusBarNotification): Boolean {
        val f = sbn.notification.flags
        return sbn.packageName == packageName || f and Notification.FLAG_ONGOING_EVENT != 0 ||
            f and Notification.FLAG_FOREGROUND_SERVICE != 0 || f and Notification.FLAG_GROUP_SUMMARY != 0
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (skip(sbn)) return
        val screenOn = (getSystemService(Context.POWER_SERVICE) as PowerManager).isInteractive
        val id = Events.uuid("n", sbn.key, sbn.postTime)
        val body = JSONObject().put("package", sbn.packageName).put("posted_at", Events.iso(sbn.postTime))
            .put("screen_on_at_post", screenOn).put("tz_offset_min", Events.tz(sbn.postTime))
        sbn.notification.channelId?.let { body.put("channel_id", it) }
        sbn.notification.category?.let { body.put("category", it) }
        io.execute {
            open.edit().putString(sbn.key, JSONObject().put("uuid", id).put("body", body).toString()).apply()
            Events.put(this, id, "notification", JSONObject(body.toString()))
            prune()
        }
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification, rankingMap: RankingMap, reason: Int) {
        if (skip(sbn)) return
        val now = System.currentTimeMillis()
        io.execute {
            val saved = open.getString(sbn.key, null) ?: return@execute
            val o = JSONObject(saved)
            val body = o.getJSONObject("body").put("removed_at", Events.iso(now)).put("removal_reason", reasonName(reason))
            Events.put(this, o.getString("uuid"), "notification", body)
            open.edit().remove(sbn.key).apply()
        }
    }

    private fun prune() {  // removals we never saw (a reboot): forget them after 3 days
        val cutoff = System.currentTimeMillis() - 3L * 24 * 3600 * 1000
        val ed = open.edit()
        for ((k, v) in open.all) {
            val posted = runCatching { java.time.Instant.parse(JSONObject(v as String).getJSONObject("body").getString("posted_at")).toEpochMilli() }
                .getOrDefault(0L)
            if (posted < cutoff) ed.remove(k)
        }
        ed.apply()
    }

    // ---------------------------------------------------------------- media sessions
    override fun onListenerConnected() {
        val msm = getSystemService(Context.MEDIA_SESSION_SERVICE) as MediaSessionManager
        val me = ComponentName(this, NotifListener::class.java)
        runCatching {
            msm.addOnActiveSessionsChangedListener({ track(it ?: emptyList()) }, me)
            track(msm.getActiveSessions(me))
        }
    }

    private fun track(controllers: List<MediaController>) {
        callbacks.keys.filter { it !in controllers }.forEach { c -> callbacks.remove(c)?.let { c.unregisterCallback(it) } }
        for (c in controllers) {
            if (c in callbacks) continue
            val cb = object : MediaController.Callback() {
                override fun onPlaybackStateChanged(state: PlaybackState?) = playing(c.packageName, state?.state == PlaybackState.STATE_PLAYING)
            }
            c.registerCallback(cb)
            callbacks[c] = cb
            playing(c.packageName, c.playbackState?.state == PlaybackState.STATE_PLAYING)
        }
    }

    private fun playing(pkg: String, isPlaying: Boolean) {
        val now = System.currentTimeMillis()
        io.execute {
            val start = media.getLong(pkg, 0L)
            if (isPlaying && start == 0L) media.edit().putLong(pkg, now).apply()
            if (!isPlaying && start > 0L) {
                Events.presence(this, "media:$pkg", start, now, "media", pkg)
                media.edit().remove(pkg).apply()
            }
        }
    }

    companion object {
        /** Playing right now: sent as they stand by each upload, then extended. */
        fun openMedia(ctx: Context, now: Long) {
            val m = ctx.getSharedPreferences("ht_media", Context.MODE_PRIVATE)
            for ((pkg, start) in m.all) Events.presence(ctx, "media:$pkg", start as Long, now, "media", pkg)
        }

        fun hasAccess(ctx: Context): Boolean =
            NotificationListenerService::class.java.let {
                val flat = android.provider.Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: ""
                flat.contains(ComponentName(ctx, NotifListener::class.java).flattenToString())
            }

        fun reasonName(r: Int): String = when (r) {
            REASON_CLICK -> "click"; REASON_CANCEL -> "cancel"; REASON_CANCEL_ALL -> "cancel_all"
            REASON_APP_CANCEL -> "app_cancel"; REASON_APP_CANCEL_ALL -> "app_cancel_all"; REASON_TIMEOUT -> "timeout"
            REASON_GROUP_SUMMARY_CANCELED -> "group_summary"; REASON_GROUP_OPTIMIZATION -> "group_optimization"
            REASON_PACKAGE_SUSPENDED -> "package_suspended"; REASON_PROFILE_TURNED_OFF -> "profile_turned_off"
            REASON_LISTENER_CANCEL, REASON_LISTENER_CANCEL_ALL -> "listener_cancel"; REASON_SNOOZED -> "snoozed"
            REASON_CHANNEL_BANNED -> "channel_banned"; REASON_USER_STOPPED -> "user_stopped"; REASON_ERROR -> "error"
            else -> "other"
        }
    }
}
