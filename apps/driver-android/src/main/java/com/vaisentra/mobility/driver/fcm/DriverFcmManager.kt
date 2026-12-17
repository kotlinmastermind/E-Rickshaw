package com.vaisentra.mobility.driver.fcm

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import com.google.firebase.FirebaseApp
import com.google.firebase.messaging.FirebaseMessaging
import com.vaisentra.mobility.driver.data.DeviceTokenRegisterRequest
import com.vaisentra.mobility.driver.data.DriverNetworkClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

object DriverFcmDeepLinkResolver {
    const val EXTRA_FCM_ROUTE = "fcm_route"

    fun resolveRoute(data: Map<String, String>): String {
        val explicit = (data[EXTRA_FCM_ROUTE] ?: data["route"])?.trim()
        val actionUrl = (data["action_url"] ?: "")
            .trim()
            .lowercase()
            .substringBefore("?")
            .substringBefore("#")
            .trimEnd('/')
        val eventType = (data["event_type"] ?: "").trim().uppercase()

        // The backend's canonical customer deep-link is "in_trip_chat".
        // Translate it to the Driver app's registered destination before navigation.
        if (
            eventType == "RIDE_CHAT_MESSAGE" ||
            eventType == "RIDE_CHAT_READ" ||
            actionUrl.endsWith("/chat") ||
            explicit.equals("in_trip_chat", ignoreCase = true) ||
            explicit.equals("ride_chat", ignoreCase = true) ||
            explicit.equals("chat", ignoreCase = true)
        ) {
            return "RIDE_CHAT"
        }
        if (!explicit.isNullOrBlank()) return explicit

        return when {
            eventType.contains("OFFER") -> "incoming_offer"
            eventType.contains("EMERGENCY") || actionUrl.startsWith("/safety/") -> "emergency_sos"
            actionUrl.startsWith("/rides/") || actionUrl.startsWith("/shared-rides/") -> "active_ride_or_offer"
            actionUrl.startsWith("/support/") -> "helpdesk"
            actionUrl.startsWith("/payments/") -> "earnings"
            !data["ride_id"].isNullOrBlank() -> "incoming_offer"
            else -> "notifications"
        }
    }
}

object FcmTokenSyncPolicy {
    private val B64_URL_LOOKUP = IntArray(256) { -1 }.apply {
        for (c in 'A'..'Z') this[c.code] = c - 'A'
        for (c in 'a'..'z') this[c.code] = 26 + (c - 'a')
        for (c in '0'..'9') this[c.code] = 52 + (c - '0')
        this['-'.code] = 62
        this['_'.code] = 63
        this['+'.code] = 62
        this['/'.code] = 63
    }

    internal fun decodeBase64UrlToUtf8(input: String): String? {
        val clean = input.trimEnd('=')
        if (clean.isEmpty()) return null
        val out = ArrayList<Byte>((clean.length * 3) / 4)
        var buffer = 0
        var bitsCollected = 0
        for (ch in clean) {
            val code = ch.code
            val val6 = if (code in 0..255) B64_URL_LOOKUP[code] else -1
            if (val6 < 0) return null
            buffer = (buffer shl 6) or val6
            bitsCollected += 6
            if (bitsCollected >= 8) {
                bitsCollected -= 8
                out.add(((buffer shr bitsCollected) and 0xFF).toByte())
            }
        }
        return String(out.toByteArray(), Charsets.UTF_8)
    }

    fun extractUserSubject(jwtToken: String?): String? {
        if (jwtToken.isNullOrBlank()) return null
        val parts = jwtToken.split(".")
        if (parts.size < 2) return null
        val payload = decodeBase64UrlToUtf8(parts[1]) ?: return null
        return Regex("\"sub\"\\s*:\\s*\"([^\"]+)\"")
            .find(payload)
            ?.groupValues
            ?.getOrNull(1)
            ?.takeIf { it.isNotBlank() }
    }

    fun shouldRegisterWithBackend(
        fcmToken: String?,
        lastSyncedToken: String?,
        currentUserKey: String?,
        lastSyncedUserKey: String?,
        force: Boolean = false
    ): Boolean {
        val clean = fcmToken?.trim().orEmpty()
        if (clean.length < 8) return false
        if (force) return true
        if (clean != lastSyncedToken) return true
        if (!currentUserKey.isNullOrBlank() && currentUserKey != lastSyncedUserKey) return true
        return false
    }
}

object DriverFcmManager {
    private const val TAG = "DriverFcmManager"
    private const val PREFS_NAME = "driver_fcm_prefs"
    private const val KEY_FCM_TOKEN = "fcm_token"
    private const val KEY_SYNCED_TOKEN = "synced_fcm_token"
    private const val KEY_SYNCED_USER_KEY = "synced_user_key"

    const val CHANNEL_RIDE_NOTIFICATIONS = "ride_notifications"
    const val CHANNEL_DISPATCH_ALERTS = "dispatch_alerts"
    const val CHANNEL_SAFETY_ALERTS = "safety_alerts"

    private val initialized = AtomicBoolean(false)
    @Volatile
    private var appContext: Context? = null
    @Volatile
    private var inFlightSyncKey: String? = null
    private val syncLock = Any()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val logoutHttpClient: OkHttpClient by lazy {
        DriverNetworkClient.newRawHttpClient(timeoutSeconds = 15L)
    }

    private val _pendingNotificationRoute = MutableStateFlow<String?>(null)
    val pendingNotificationRoute: StateFlow<String?> = _pendingNotificationRoute.asStateFlow()

    fun init(context: Context) {
        if (!initialized.compareAndSet(false, true)) return
        val appCtx = context.applicationContext
        appContext = appCtx
        scope.launch {
            ensureNotificationChannels(appCtx)
        }
    }

    fun ensureNotificationChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return

        val rideChannel = NotificationChannel(
            CHANNEL_RIDE_NOTIFICATIONS,
            "Ride & Trip Notifications",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "Trip updates, rider arrivals, and fleet operational notices."
            enableVibration(true)
        }

        val dispatchChannel = NotificationChannel(
            CHANNEL_DISPATCH_ALERTS,
            "Ride Dispatch Offers",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "High-priority ride requests and dispatch alerts."
            enableVibration(true)
        }

        val safetyChannel = NotificationChannel(
            CHANNEL_SAFETY_ALERTS,
            "Safety & Emergency Alerts",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "Urgent SOS and safety sentinel notifications."
            enableVibration(true)
        }

        nm.createNotificationChannel(rideChannel)
        nm.createNotificationChannel(dispatchChannel)
        nm.createNotificationChannel(safetyChannel)
    }

    fun isFirebaseConfigured(context: Context): Boolean {
        return try {
            val appCtx = context.applicationContext
            if (FirebaseApp.getApps(appCtx).isNotEmpty()) {
                true
            } else {
                FirebaseApp.initializeApp(appCtx) != null
            }
        } catch (_: Throwable) {
            false
        }
    }

    fun syncTokenIfAuthenticated(context: Context? = null, force: Boolean = false) {
        val appCtx = (context ?: appContext)?.applicationContext ?: return
        appContext = appCtx
        scope.launch {
            ensureNotificationChannels(appCtx)
            if (!DriverNetworkClient.isAuthenticated()) return@launch

            // Always ask Firebase for the canonical current token before syncing.
            // The backend can deactivate a previously synced token after FCM returns UNREGISTERED,
            // while local preferences still remember it as synced. Re-registering the current
            // Firebase token on app startup repairs that stale server-side state.
            if (!isFirebaseConfigured(appCtx)) {
                Log.d(TAG, "Firebase config unavailable in this build; skipping FCM token fetch.")
                return@launch
            }

            try {
                FirebaseMessaging.getInstance().token
                    .addOnSuccessListener { token ->
                        if (!token.isNullOrBlank()) {
                            onNewToken(appCtx, token, forceRegistration = force)
                        }
                    }
                    .addOnFailureListener { exc ->
                        Log.w(TAG, "FCM token retrieval failed: ${exc.message}")
                    }
            } catch (t: Throwable) {
                Log.w(TAG, "FCM token retrieval skipped: ${t.message}")
            }
        }
    }

    fun onNewToken(context: Context, token: String, forceRegistration: Boolean = false) {
        val clean = token.trim()
        if (clean.length < 8) return
        val appCtx = context.applicationContext
        appContext = appCtx
        appCtx.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_FCM_TOKEN, clean)
            .apply()

        if (DriverNetworkClient.isAuthenticated()) {
            registerTokenWithBackend(appCtx, clean, force = forceRegistration)
        }
    }

    private fun registerTokenWithBackend(context: Context, token: String, force: Boolean = false) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val userKey = FcmTokenSyncPolicy.extractUserSubject(DriverNetworkClient.authToken)
        val attemptKey: String
        synchronized(syncLock) {
            val lastSyncedToken = prefs.getString(KEY_SYNCED_TOKEN, null)
            val lastSyncedUserKey = prefs.getString(KEY_SYNCED_USER_KEY, null)
            if (!FcmTokenSyncPolicy.shouldRegisterWithBackend(
                    fcmToken = token,
                    lastSyncedToken = lastSyncedToken,
                    currentUserKey = userKey,
                    lastSyncedUserKey = lastSyncedUserKey,
                    force = force
                )
            ) {
                return
            }
            attemptKey = "${userKey.orEmpty()}|$token"
            if (!force && inFlightSyncKey == attemptKey) {
                return
            }
            inFlightSyncKey = attemptKey
        }

        val deviceLabel = "${Build.MANUFACTURER} ${Build.MODEL}".take(64)
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.registerDeviceToken(
                    DeviceTokenRegisterRequest(
                        fcmToken = token,
                        deviceOs = "ANDROID",
                        deviceLabel = deviceLabel
                    )
                )
                if (res.isSuccessful) {
                    prefs.edit()
                        .putString(KEY_SYNCED_TOKEN, token)
                        .apply {
                            if (!userKey.isNullOrBlank()) putString(KEY_SYNCED_USER_KEY, userKey)
                        }
                        .apply()
                    Log.d(TAG, "FCM device token synced for driver.")
                } else {
                    Log.w(TAG, "FCM device token sync rejected: HTTP ${res.code()}")
                }
            } catch (e: Exception) {
                Log.w(TAG, "FCM device token sync error: ${e.message}")
            } finally {
                synchronized(syncLock) {
                    if (inFlightSyncKey == attemptKey) {
                        inFlightSyncKey = null
                    }
                }
            }
        }
    }

    /**
     * Snapshots bearer & FCM token BEFORE synchronously clearing local session state,
     * then asynchronously deactivates the device token and revokes backend session.
     */
    fun deactivateAndLogoutAsync(context: Context? = null) {
        val appCtx = (context ?: appContext)?.applicationContext
        val prefs = appCtx?.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val fcmToken = prefs?.getString(KEY_SYNCED_TOKEN, null)
            ?: prefs?.getString(KEY_FCM_TOKEN, null)
        synchronized(syncLock) {
            inFlightSyncKey = null
        }
        prefs?.edit()
            ?.remove(KEY_SYNCED_TOKEN)
            ?.remove(KEY_SYNCED_USER_KEY)
            ?.apply()

        val bearerSnapshot = DriverNetworkClient.authToken
        val baseUrl = DriverNetworkClient.baseUrl.trimEnd('/')
        DriverNetworkClient.clearAuthToken()

        if (bearerSnapshot.isNullOrBlank()) return

        scope.launch {
            val jsonType = "application/json; charset=utf-8".toMediaType()
            val payloadJson = JSONObject().apply {
                if (!fcmToken.isNullOrBlank()) put("fcm_token", fcmToken)
            }.toString()

            if (!fcmToken.isNullOrBlank()) {
                try {
                    val delReq = Request.Builder()
                        .url("$baseUrl/api/v1/drivers/device-token")
                        .header("Authorization", "Bearer $bearerSnapshot")
                        .header("Accept", "application/json")
                        .delete(payloadJson.toRequestBody(jsonType))
                        .build()
                    logoutHttpClient.newCall(delReq).execute().close()
                } catch (e: Exception) {
                    Log.w(TAG, "FCM token deactivate error on logout: ${e.message}")
                }
            }

            try {
                val logoutReq = Request.Builder()
                    .url("$baseUrl/api/v1/auth/logout")
                    .header("Authorization", "Bearer $bearerSnapshot")
                    .header("Accept", "application/json")
                    .post(payloadJson.toRequestBody(jsonType))
                    .build()
                logoutHttpClient.newCall(logoutReq).execute().close()
            } catch (_: Exception) {
            }
        }
    }

    fun getSavedToken(context: Context): String? {
        return context.applicationContext
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_FCM_TOKEN, null)
    }

    fun handleNotificationIntent(intent: Intent?) {
        if (intent == null) return
        val extras = intent.extras ?: return
        val data = HashMap<String, String>()
        for (key in extras.keySet()) {
            // FCM system-notification intents can include non-string extras such as sent_time/ttl.
            val value = runCatching { extras.get(key)?.toString() }.getOrNull()
            if (!value.isNullOrBlank()) {
                data[key] = value
            }
        }
        val hasPushExtras = data.containsKey(DriverFcmDeepLinkResolver.EXTRA_FCM_ROUTE) ||
            data.containsKey("action_url") ||
            data.containsKey("ride_id") ||
            data.containsKey("event_type") ||
            data.containsKey("google.message_id")
        if (!hasPushExtras) return

        val resolved = DriverFcmDeepLinkResolver.resolveRoute(data)
        if (resolved.isNotBlank()) {
            _pendingNotificationRoute.value = resolved
        }
    }

    fun consumePendingRoute() {
        _pendingNotificationRoute.value = null
    }
}
