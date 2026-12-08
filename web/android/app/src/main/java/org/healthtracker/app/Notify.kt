package org.healthtracker.app

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

/**
 * J4: local notifications only (no FCM or any outside push service). Anything health-related is
 * VISIBILITY_PRIVATE with a neutral public version, so the lock screen shows "Training Log" and
 * nothing more until the phone is unlocked.
 */
object Notify {
    val CHANNELS = mapOf(
        "briefing" to "Morning briefing",
        "medication" to "Check-ins",
        "experiments" to "Experiment reminders",
        "sync" to "Sync problems",
    )

    fun channels(ctx: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        for ((id, name) in CHANNELS) {
            val ch = NotificationChannel(id, name, if (id == "sync") NotificationManager.IMPORTANCE_LOW else NotificationManager.IMPORTANCE_DEFAULT)
            ch.lockscreenVisibility = NotificationCompat.VISIBILITY_PRIVATE
            nm.createNotificationChannel(ch)
        }
    }

    fun allowed(ctx: Context): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun show(ctx: Context, key: String, channel: String, title: String, text: String) {
        if (!allowed(ctx)) return
        val open = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                                             PendingIntent.FLAG_IMMUTABLE)
        val public = NotificationCompat.Builder(ctx, channel).setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle("Training Log").setContentText("New update").build()
        val n = NotificationCompat.Builder(ctx, channel)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(title).setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE).setPublicVersion(public)
            .setContentIntent(open).setAutoCancel(true)
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(key.hashCode(), n)
        } catch (e: SecurityException) { /* permission revoked meanwhile */ }
    }
}
