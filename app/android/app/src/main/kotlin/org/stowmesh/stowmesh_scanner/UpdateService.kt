package org.stowmesh.stowmesh_scanner

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager

/**
 * Keeps the app alive while it downloads its own update (pilot 16.12.: the worker switched to another app while
 * waiting and Android cut the download). A foreground service stops Android from freezing the process and cutting
 * its network; the notification shows the progress and a tap brings the app back, where the install window opens.
 * Started by MainActivity only while the app is in front; progress goes straight to the notification.
 */
class UpdateService : Service() {
    private var wake: PowerManager.WakeLock? = null
    private var wifi: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val n = notification(this, intent?.getStringExtra(EXTRA_TEXT) ?: "", intent?.getIntExtra(EXTRA_PCT, -1) ?: -1)
        if (Build.VERSION.SDK_INT >= 29) startForeground(ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else startForeground(ID, n)
        if (wake == null) {
            // the screen may go dark while waiting: keep the CPU and Wi-Fi up, at most 15 minutes
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "stowmesh:update").apply { acquire(LIMIT_MS) }
            @Suppress("DEPRECATION")
            wifi = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
                .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "stowmesh:update")
                .apply { setReferenceCounted(false); acquire() }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        wake?.let { if (it.isHeld) it.release() }
        wifi?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    companion object {
        const val ID = 4711
        const val CHANNEL = "update"
        const val EXTRA_TEXT = "text"
        const val EXTRA_PCT = "pct"
        const val LIMIT_MS = 15 * 60 * 1000L

        /** [pct] 0..100 = progress bar, -1 = bar without a known size, other = no bar (download finished). */
        fun notification(context: Context, text: String, pct: Int): Notification {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val builder = if (Build.VERSION.SDK_INT >= 26) {
                nm.createNotificationChannel(
                    NotificationChannel(CHANNEL, "Stowmesh", NotificationManager.IMPORTANCE_LOW))
                Notification.Builder(context, CHANNEL)
            } else {
                @Suppress("DEPRECATION")
                Notification.Builder(context)
            }
            val open = context.packageManager.getLaunchIntentForPackage(context.packageName)
            val downloading = pct >= -1
            builder.setContentTitle("Stowmesh")
                .setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text))
                .setSmallIcon(if (downloading) android.R.drawable.stat_sys_download else android.R.drawable.stat_sys_download_done)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
            if (downloading) builder.setProgress(100, pct.coerceAtLeast(0), pct < 0)
            if (open != null) builder.setContentIntent(PendingIntent.getActivity(
                context, 0, open, PendingIntent.FLAG_UPDATE_CURRENT or
                    (if (Build.VERSION.SDK_INT >= 23) PendingIntent.FLAG_IMMUTABLE else 0)))
            return builder.build()
        }
    }
}
