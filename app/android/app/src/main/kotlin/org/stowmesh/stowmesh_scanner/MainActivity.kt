package org.stowmesh.stowmesh_scanner

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.app.PendingIntent
import android.content.IntentFilter
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import java.io.File
import java.security.MessageDigest
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel

/**
 * Scans from a built-in scanner (Zebra DataWedge) arrive as a broadcast intent and go to Flutter over an
 * EventChannel. On start the app creates its own DataWedge profile: intent output on, keystroke output off,
 * so the scan does not depend on which field has focus. Devices without DataWedge ignore the intent.
 */
class MainActivity : FlutterActivity() {
    private var sink: EventChannel.EventSink? = null

    // What DataWedge answered: its version and the result of creating our profile. A managed device (MDM) may
    // refuse the profile; the scanner test screen shows this, so nobody has to guess why scans do not arrive.
    private var dwVersion: String? = null
    private var dwProfile: String? = null
    private var dwCodes: List<String> = emptyList()

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val data = intent.getStringExtra("com.symbol.datawedge.data_string") ?: return
            val type = intent.getStringExtra("com.symbol.datawedge.label_type")
            sink?.success(mapOf("data" to data, "type" to type))
        }
    }

    private val resultReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            intent.getBundleExtra("$DW.RESULT_GET_VERSION_INFO")?.let { dwVersion = it.getString("DATAWEDGE") }
            if (intent.getStringExtra("COMMAND_IDENTIFIER") == PROFILE_COMMAND) {
                dwProfile = intent.getStringExtra("RESULT")
                val info = intent.getBundleExtra("RESULT_INFO")
                dwCodes = info?.keySet()?.flatMap { key ->
                    @Suppress("DEPRECATION")
                    when (val v = info.get(key)) {
                        is String -> listOf(v)
                        is Array<*> -> v.map { "$it" }
                        else -> emptyList()
                    }
                } ?: emptyList()
            }
        }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        EventChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL).setStreamHandler(
            object : EventChannel.StreamHandler {
                override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
                    sink = events
                }

                override fun onCancel(arguments: Any?) {
                    sink = null
                }
            })
        // Built-in scanner = Zebra (DataWedge); other phones use the camera unless a keyboard scanner scans.
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, DEVICE_CHANNEL).setMethodCallHandler { call, result ->
            when (call.method) {
                "hasScanner" -> result.success(Build.MANUFACTURER.contains("zebra", ignoreCase = true))
                "dataWedge" -> result.success(
                    if (dwVersion == null && dwProfile == null) null
                    else mapOf("version" to dwVersion, "profile" to dwProfile, "codes" to dwCodes)
                )
                "installAllowed" -> {
                    val allowed = Build.VERSION.SDK_INT < 26 || packageManager.canRequestPackageInstalls()
                    if (!allowed && call.argument<Boolean>("ask") == true) {
                        // once per device: "Install unknown apps" for Stowmesh; Flutter goes on when the person returns
                        startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
                    }
                    result.success(allowed)
                }
                "installApk" -> installApk(call.argument<String>("path")!!, call.argument<String>("sha256")!!, result)
                "vibrate" -> {
                    vibrate(call.argument<List<Int>>("pattern") ?: listOf(150))
                    result.success(null)
                }
                "updateNotice" -> {
                    updateNotice(call.argument<String>("text"), call.argument<Int>("pct") ?: -1)
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
    }

    // The vibrator itself, not view haptics: those follow the system "vibrate on touch" switch, often off on readers.
    // pattern = ms on, off, on, …
    private fun vibrate(pattern: List<Int>) {
        val vibrator: Vibrator? = if (Build.VERSION.SDK_INT >= 31) {
            (getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager)?.defaultVibrator
        } else {
            @Suppress("DEPRECATION")
            getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
        }
        if (vibrator == null || !vibrator.hasVibrator()) return
        val timings = LongArray(pattern.size + 1) { if (it == 0) 0L else pattern[it - 1].toLong() }
        if (Build.VERSION.SDK_INT >= 26) {
            vibrator.vibrate(VibrationEffect.createWaveform(timings, -1))
        } else {
            @Suppress("DEPRECATION")
            vibrator.vibrate(timings, -1)
        }
    }

    // Update from inside the app: the downloaded APK goes to the system installer (PackageInstaller session). Android
    // still asks the person to confirm; after the install the app restarts as the new version. The Flutter call
    // waits for the end: "aborted" (person cancelled) or "failed: …"; success replaces the running app.
    private var installResult: MethodChannel.Result? = null

    private val installReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
                PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                    @Suppress("DEPRECATION")
                    val confirm = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return
                    confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    // Android does not let an app in the background open the window: it opens on return (onResume)
                    if (resumed) startActivity(confirm) else pendingConfirm = confirm
                }
                PackageInstaller.STATUS_SUCCESS -> finishInstall("installed")
                PackageInstaller.STATUS_FAILURE_ABORTED -> finishInstall("aborted")
                else -> finishInstall(
                    "failed: $status ${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: ""}".trim())
            }
        }
    }

    private fun finishInstall(answer: String) {
        pendingConfirm = null
        installResult?.success(answer)
        installResult = null
    }

    private var resumed = false
    private var pendingConfirm: Intent? = null
    private var noticeOn = false

    override fun onResume() {
        super.onResume()
        resumed = true
        pendingConfirm?.let {
            pendingConfirm = null
            startActivity(it)
        }
    }

    override fun onPause() {
        resumed = false
        super.onPause()
    }

    // The update download in Flutter runs under UpdateService (text null = done). The service starts on the tap, while
    // the app is in front; later progress only rewrites its notification, which Android allows from the background.
    private fun updateNotice(text: String?, pct: Int) {
        if (text == null) {
            if (noticeOn) stopService(Intent(this, UpdateService::class.java))
            noticeOn = false
            return
        }
        if (noticeOn) {
            (getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager)
                .notify(UpdateService.ID, UpdateService.notification(this, text, pct))
            return
        }
        try {
            val start = Intent(this, UpdateService::class.java)
                .putExtra(UpdateService.EXTRA_TEXT, text).putExtra(UpdateService.EXTRA_PCT, pct)
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(start) else startService(start)
            noticeOn = true
            if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 1) // progress in the bar
            }
        } catch (e: Exception) {
            // not allowed to start (rare): the download still runs, only without the guard
        }
    }

    private fun installApk(path: String, sha256: String, result: MethodChannel.Result) {
        if (Build.VERSION.SDK_INT >= 26 && !packageManager.canRequestPackageInstalls()) {
            // normally asked before the download (installAllowed); kept for a permission taken back meanwhile
            startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
            result.success("permission")
            return
        }
        Thread {
            try {
                val file = File(path)
                val digest = MessageDigest.getInstance("SHA-256")
                file.inputStream().use { input ->
                    val buf = ByteArray(1 shl 16)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        digest.update(buf, 0, n)
                    }
                }
                val actual = digest.digest().joinToString("") { "%02x".format(it) }
                if (!actual.equals(sha256, ignoreCase = true)) {
                    runOnUiThread { result.success("bad_hash") }
                    return@Thread
                }
                val installer = packageManager.packageInstaller
                val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
                params.setAppPackageName(packageName)
                val id = installer.createSession(params)
                installer.openSession(id).use { session ->
                    session.openWrite("stowmesh.apk", 0, file.length()).use { out ->
                        file.inputStream().use { it.copyTo(out) }
                        session.fsync(out)
                    }
                    val flags = PendingIntent.FLAG_UPDATE_CURRENT or
                        (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
                    val pending = PendingIntent.getBroadcast(
                        this, id, Intent(INSTALL_ACTION).setPackage(packageName), flags)
                    runOnUiThread {
                        installResult?.success("aborted")         // an older tap that never finished
                        installResult = result
                    }
                    session.commit(pending.intentSender)
                }
            } catch (e: Exception) {
                runOnUiThread { result.success("failed: ${e.message ?: e.javaClass.simpleName}") }
            }
        }.start()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        register(installReceiver, IntentFilter(INSTALL_ACTION), exported = false)
        register(receiver, IntentFilter(SCAN_ACTION).apply { addCategory(Intent.CATEGORY_DEFAULT) })
        register(resultReceiver, IntentFilter("$DW.RESULT_ACTION").apply { addCategory(Intent.CATEGORY_DEFAULT) })
        configureDataWedge()
        sendBroadcast(Intent("$DW.ACTION").putExtra("$DW.GET_VERSION_INFO", ""))
    }

    private fun register(r: BroadcastReceiver, filter: IntentFilter, exported: Boolean = true) {
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(r, filter, if (exported) Context.RECEIVER_EXPORTED else Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            registerReceiver(r, filter)
        }
    }

    override fun onDestroy() {
        unregisterReceiver(receiver)
        unregisterReceiver(resultReceiver)
        unregisterReceiver(installReceiver)
        updateNotice(null, 0)
        super.onDestroy()
    }

    private fun configureDataWedge() {
        val app = Bundle().apply {
            putString("PACKAGE_NAME", packageName)
            putStringArray("ACTIVITY_LIST", arrayOf("*"))
        }
        val barcode = Bundle().apply {
            putString("PLUGIN_NAME", "BARCODE")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply { putString("scanner_input_enabled", "true") })
        }
        val intentOut = Bundle().apply {
            putString("PLUGIN_NAME", "INTENT")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply {
                putString("intent_output_enabled", "true")
                putString("intent_action", SCAN_ACTION)
                putString("intent_category", Intent.CATEGORY_DEFAULT)
                putString("intent_delivery", "2") // broadcast
            })
        }
        val keystroke = Bundle().apply {
            putString("PLUGIN_NAME", "KEYSTROKE")
            putString("RESET_CONFIG", "true")
            putBundle("PARAM_LIST", Bundle().apply { putString("keystroke_output_enabled", "false") })
        }
        val profile = Bundle().apply {
            putString("PROFILE_NAME", "Stowmesh")
            putString("PROFILE_ENABLED", "true")
            putString("CONFIG_MODE", "CREATE_IF_NOT_EXIST")
            putParcelableArray("APP_LIST", arrayOf(app))
            putParcelableArrayList("PLUGIN_CONFIG", arrayListOf(barcode, intentOut, keystroke))
        }
        sendBroadcast(Intent("$DW.ACTION").apply {
            putExtra("$DW.SET_CONFIG", profile)
            putExtra("SEND_RESULT", "LAST_RESULT")
            putExtra("COMMAND_IDENTIFIER", PROFILE_COMMAND)
        })
    }

    companion object {
        const val DW = "com.symbol.datawedge.api"
        const val PROFILE_COMMAND = "stowmesh-profile"
        const val CHANNEL = "org.stowmesh.scanner/scan"
        const val DEVICE_CHANNEL = "org.stowmesh.scanner/device"
        const val SCAN_ACTION = "org.stowmesh.scanner.SCAN"
        const val INSTALL_ACTION = "org.stowmesh.scanner.INSTALL_RESULT"
    }
}
