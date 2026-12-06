package org.healthtracker.app

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import com.getcapacitor.JSObject
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.CapacitorPlugin
import com.getcapacitor.annotation.Permission
import com.getcapacitor.annotation.PermissionCallback
import org.healthtracker.app.collector.NotifListener
import org.healthtracker.app.collector.UsageCollector
import org.healthtracker.app.queue.QueueDb
import org.healthtracker.app.work.Schedule
import java.util.concurrent.Executors

/** The bridge between the web UI and the native parts: settings, collector status, permissions,
 *  sync, and the optional biometric lock on the medication page (J5). */
@CapacitorPlugin(
    name = "Tracker",
    permissions = [Permission(alias = "notifications", strings = [Manifest.permission.POST_NOTIFICATIONS])],
)
class TrackerPlugin : Plugin() {
    private val io = Executors.newSingleThreadExecutor()

    @PluginMethod
    fun getConfig(call: PluginCall) {
        call.resolve(JSObject().put("apiUrl", Secure.apiUrl(context)).put("token", Secure.token(context))
            .put("versionCode", BuildConfig.VERSION_CODE).put("versionName", BuildConfig.VERSION_NAME))
    }

    @PluginMethod
    fun setConfig(call: PluginCall) {
        val url = call.getString("apiUrl")?.trim()
        val token = call.getString("token")?.trim()
        if (url.isNullOrEmpty() || !url.startsWith("https://") || token.isNullOrEmpty()) {
            call.reject("Enter the https:// address from Tailscale and the device token")
            return
        }
        Secure.save(context, url, token)
        Schedule.syncNow(context)
        call.resolve()
    }

    @PluginMethod
    fun status(call: PluginCall) {
        val pm = context.getSystemService(PowerManager::class.java)
        val up = context.getSharedPreferences("ht_upload", android.content.Context.MODE_PRIVATE)
        io.execute {
            val dao = QueueDb.get(context).events()
            val oldest = dao.oldestCreated()
            call.resolve(JSObject()
                .put("usageAccess", UsageCollector.hasAccess(context))
                .put("notificationAccess", NotifListener.hasAccess(context))
                .put("batteryUnrestricted", pm.isIgnoringBatteryOptimizations(context.packageName))
                .put("postNotifications", Notify.allowed(context))
                .put("queued", dao.count())
                .put("oldestUnsentHours", if (oldest != null) (System.currentTimeMillis() - oldest) / 3_600_000.0 else 0.0)
                .put("lastUpload", up.getLong("last_ok", 0L))
                .put("lastError", up.getString("last_error", null)))
        }
    }

    @PluginMethod
    fun openUsageAccess(call: PluginCall) = open(call, Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))

    @PluginMethod
    fun openNotificationAccess(call: PluginCall) = open(call, Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))

    @PluginMethod
    fun requestBatteryExemption(call: PluginCall) =
        open(call, Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${context.packageName}")))

    private fun open(call: PluginCall, intent: Intent) {
        try {
            activity.startActivity(intent)
            call.resolve()
        } catch (e: Exception) {
            call.reject("This phone doesn't offer that settings screen")
        }
    }

    @PluginMethod
    fun requestNotifications(call: PluginCall) {
        if (Notify.allowed(context)) call.resolve(JSObject().put("granted", true))
        else requestPermissionForAlias("notifications", call, "notificationsDone")
    }

    @PermissionCallback
    private fun notificationsDone(call: PluginCall) = call.resolve(JSObject().put("granted", Notify.allowed(context)))

    @PluginMethod
    fun syncNow(call: PluginCall) {
        Schedule.syncNow(context)
        call.resolve()
    }

    @PluginMethod
    fun unlock(call: PluginCall) {
        val ok = BiometricManager.from(context).canAuthenticate(
            BiometricManager.Authenticators.BIOMETRIC_WEAK or BiometricManager.Authenticators.DEVICE_CREDENTIAL)
        if (ok != BiometricManager.BIOMETRIC_SUCCESS) {
            call.resolve(JSObject().put("unlocked", true).put("available", false))  // nothing set up: don't lock the owner out
            return
        }
        activity.runOnUiThread {
            val prompt = BiometricPrompt(activity, ContextCompat.getMainExecutor(context), object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) =
                    call.resolve(JSObject().put("unlocked", true).put("available", true))
                override fun onAuthenticationError(code: Int, msg: CharSequence) =
                    call.resolve(JSObject().put("unlocked", false).put("available", true))
            })
            prompt.authenticate(BiometricPrompt.PromptInfo.Builder()
                .setTitle(call.getString("title") ?: "Unlock")
                .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_WEAK or BiometricManager.Authenticators.DEVICE_CREDENTIAL)
                .build())
        }
    }
}
