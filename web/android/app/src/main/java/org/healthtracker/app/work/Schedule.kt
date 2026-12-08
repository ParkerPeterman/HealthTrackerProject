package org.healthtracker.app.work

import android.content.Context
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import java.time.Duration
import java.time.LocalDateTime
import java.time.LocalTime
import java.util.concurrent.TimeUnit

object Schedule {
    /** Shortly after the server's 07:30 and 10:30 runs. */
    private val SLOTS = listOf(LocalTime.of(7, 40), LocalTime.of(10, 40))

    fun all(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        val unmetered = Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build()
        val any = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        wm.enqueueUniquePeriodicWork("upload-wifi", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<UploadWorker>(15, TimeUnit.MINUTES).setConstraints(unmetered).build())
        wm.enqueueUniquePeriodicWork("upload-cell", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<UploadWorker>(60, TimeUnit.MINUTES).setConstraints(any).build())
        wm.enqueueUniquePeriodicWork("check", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<CheckWorker>(30, TimeUnit.MINUTES).setConstraints(any).build())
        timedChecks(ctx, ExistingWorkPolicy.KEEP)
    }

    fun timedChecks(ctx: Context, policy: ExistingWorkPolicy = ExistingWorkPolicy.KEEP) {
        for (slot in SLOTS) timedCheck(ctx, slot, policy)
    }

    /** One slot, next occurrence. A finished slot re-arms itself with APPEND_OR_REPLACE. */
    fun timedCheck(ctx: Context, slot: LocalTime, policy: ExistingWorkPolicy) {
        val now = LocalDateTime.now()
        var at = now.toLocalDate().atTime(slot)
        if (!at.isAfter(now.plusMinutes(1))) at = at.plusDays(1)
        val req = OneTimeWorkRequestBuilder<CheckWorker>()
            .setInitialDelay(Duration.between(now, at).toMillis(), TimeUnit.MILLISECONDS)
            .setInputData(workDataOf("slot" to slot.toString()))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("check-$slot", policy, req)
    }

    fun syncNow(ctx: Context) {
        WorkManager.getInstance(ctx).enqueueUniqueWork("upload-now", ExistingWorkPolicy.REPLACE,
            OneTimeWorkRequestBuilder<UploadWorker>().build())
        WorkManager.getInstance(ctx).enqueueUniqueWork("check-now", ExistingWorkPolicy.REPLACE,
            OneTimeWorkRequestBuilder<CheckWorker>().build())
    }
}
