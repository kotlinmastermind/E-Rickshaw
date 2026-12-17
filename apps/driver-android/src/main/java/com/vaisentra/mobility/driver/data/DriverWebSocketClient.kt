package com.vaisentra.mobility.driver.data

import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject

/**
 * Pure JSON parser for DISPATCH_OFFER WebSocket frames.
 */
internal fun parseDispatchOfferJson(raw: String): DispatchOfferDto? {
    val element = try {
        com.google.gson.JsonParser.parseString(raw)
    } catch (_: Exception) {
        return null
    }
    if (!element.isJsonObject) return null
    val json = element.asJsonObject

    fun optString(key: String, fallback: String = ""): String {
        val el = json.get(key) ?: return fallback
        return if (!el.isJsonNull && el.isJsonPrimitive) el.asString else fallback
    }
    fun optInt(key: String, fallback: Int): Int {
        val el = json.get(key) ?: return fallback
        return if (!el.isJsonNull && el.isJsonPrimitive) {
            try { el.asInt } catch (_: Exception) { fallback }
        } else fallback
    }
    fun optLongOrNull(key: String): Long? {
        val el = json.get(key) ?: return null
        return if (!el.isJsonNull && el.isJsonPrimitive) {
            try { el.asLong } catch (_: Exception) { null }
        } else null
    }
    fun optDoubleOrNull(key: String): Double? {
        val el = json.get(key) ?: return null
        return if (!el.isJsonNull && el.isJsonPrimitive) {
            try { el.asDouble } catch (_: Exception) { null }
        } else null
    }
    fun optBooleanOrNull(key: String): Boolean? {
        val el = json.get(key) ?: return null
        return if (!el.isJsonNull && el.isJsonPrimitive) {
            try { el.asBoolean } catch (_: Exception) { null }
        } else null
    }

    val rideId = optString("ride_id")
    val assignmentId = optString("assignment_id")
    val expiresAt = optString("expires_at")
    val timeoutSeconds = optInt("timeout_seconds", 0)
    if (rideId.isBlank() || assignmentId.isBlank() || expiresAt.isBlank() || timeoutSeconds <= 0) {
        return null
    }

    val fareCents = optLongOrNull("estimated_fare_cents")
        ?: optDoubleOrNull("estimated_fare_rupees")?.let { (it * 100.0).toLong() }
        ?: 0L

    val driverEarningsCents = optLongOrNull("estimated_driver_earnings_cents") ?: 0L
    val commissionCents = optLongOrNull("estimated_commission_cents")
    val commissionPercentage = optDoubleOrNull("estimated_commission_percentage")
    val commissionClassification = optString("commission_classification").takeIf { it.isNotBlank() }
    val commissionEstimateAvailable = optBooleanOrNull("commission_estimate_available")
        ?: (commissionCents != null)

    return DispatchOfferDto(
        rideId = rideId,
        assignmentId = assignmentId,
        passengerName = optString("passenger_name"),
        passengerPhone = optString("passenger_phone"),
        passengerRating = optDoubleOrNull("passenger_rating") ?: 0.0,
        pickupAddress = optString("pickup_address"),
        destinationAddress = optString("destination_address").ifBlank { optString("destination_area") },
        vehicleCategory = optString("vehicle_category"),
        distanceKm = optDoubleOrNull("estimated_trip_distance_km")
            ?: optDoubleOrNull("distance_km")
            ?: 0.0,
        pickupDistanceKm = optDoubleOrNull("pickup_distance_km"),
        pickupDurationMinutes = optInt("pickup_duration_minutes", -1).takeIf { it >= 0 },
        tripDurationMinutes = optInt("trip_duration_minutes", -1).takeIf { it >= 0 },
        estimatedFareCents = fareCents,
        estimatedDriverEarningsCents = driverEarningsCents,
        estimatedCommissionCents = commissionCents,
        estimatedCommissionPercentage = commissionPercentage,
        commissionClassification = commissionClassification,
        commissionEstimateAvailable = commissionEstimateAvailable,
        paymentMode = optString("payment_mode"),
        expiresAt = expiresAt,
        escalationLevel = optInt("escalation_level", 0),
        timeoutSeconds = timeoutSeconds
    )
}

/**
 * Real-time WebSocket Client for DriverGo Pilot Cockpit
 * Connects to:
 * 1. /api/v1/ws/driver/dispatch (Listens for incoming H3 corridor ride offers)
 * 2. /api/v1/ws/rides/{ride_id}/tracking (Listens for active ride updates & cancellations)
 */
object DriverWebSocketClient {

    private const val TAG = "DriverWebSocket"
    private var dispatchWebSocket: WebSocket? = null
    private var rideTrackingWebSocket: WebSocket? = null
    private var activeTrackingRideId: String? = null
    private var dispatchReconnectAttempt: Int = 0
    private var rideTrackingReconnectAttempt: Int = 0
    @Volatile
    private var isManualShutdown: Boolean = false
    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private var pendingDispatchReconnect: Runnable? = null
    private var pendingRideTrackingReconnect: Runnable? = null

    private val _isDispatchConnected = MutableStateFlow(false)
    val isDispatchConnected: StateFlow<Boolean> = _isDispatchConnected.asStateFlow()

    private val _isRideTrackingConnected = MutableStateFlow(false)
    private val _rideChatEventVersion = MutableStateFlow(0L)
    val rideChatEventVersion: StateFlow<Long> = _rideChatEventVersion.asStateFlow()
    val isRideTrackingConnected: StateFlow<Boolean> = _isRideTrackingConnected.asStateFlow()

    @Volatile
    var onDispatchRefresh: (() -> Unit)? = { DriverRepository.onDispatchRefresh() }

    private fun handleSessionRevoked() {
        isManualShutdown = true
        mainHandler.removeCallbacksAndMessages(null)
        disconnectAll()
        DriverNetworkClient.clearAuthToken()
        mainHandler.post { DriverNetworkClient.onAuthExpired?.invoke() }
    }

    internal fun computeReconnectDelayMs(attempt: Int): Long {
        return (1500L shl attempt.coerceAtMost(4)).coerceAtMost(24_000L)
    }

    private fun scheduleDispatchReconnect() {
        if (isManualShutdown || !DriverRepository.isOnline.value || DriverNetworkClient.authToken.isNullOrBlank()) return
        pendingDispatchReconnect?.let { mainHandler.removeCallbacks(it) }
        val delayMs = computeReconnectDelayMs(dispatchReconnectAttempt)
        dispatchReconnectAttempt++
        val task = Runnable {
            pendingDispatchReconnect = null
            if (!isManualShutdown && DriverRepository.isOnline.value && dispatchWebSocket == null && !DriverNetworkClient.authToken.isNullOrBlank()) {
                connectDispatchChannel()
            }
        }
        pendingDispatchReconnect = task
        mainHandler.postDelayed(task, delayMs)
    }

    private fun scheduleRideTrackingReconnect(rideId: String) {
        val activeRideId = DriverRepository.activeRide.value?.id
        if (isManualShutdown || activeRideId != rideId || DriverNetworkClient.authToken.isNullOrBlank()) return
        pendingRideTrackingReconnect?.let { mainHandler.removeCallbacks(it) }
        val delayMs = computeReconnectDelayMs(rideTrackingReconnectAttempt)
        rideTrackingReconnectAttempt++
        val task = Runnable {
            pendingRideTrackingReconnect = null
            val currentActive = DriverRepository.activeRide.value?.id
            if (!isManualShutdown && currentActive == rideId && rideTrackingWebSocket == null && !DriverNetworkClient.authToken.isNullOrBlank()) {
                connectRideTracking(rideId)
            }
        }
        pendingRideTrackingReconnect = task
        mainHandler.postDelayed(task, delayMs)
    }

    private val client: OkHttpClient by lazy {
        DriverNetworkClient.newWebSocketClient(pingIntervalSeconds = 25L)
    }

    private fun buildWsBaseUrl(): String {
        val baseHttpUrl = DriverNetworkClient.baseUrl.trimEnd('/')
        return if (baseHttpUrl.startsWith("https://")) {
            baseHttpUrl.replaceFirst("https://", "wss://")
        } else {
            baseHttpUrl.replaceFirst("http://", "ws://")
        }
    }

    fun connectDispatchChannel() {
        val token = DriverNetworkClient.authToken
        if (token.isNullOrBlank()) {
            Log.w(TAG, "Cannot connect Dispatch WebSocket: authToken is null/blank.")
            return
        }
        if (dispatchWebSocket != null) return
        isManualShutdown = false
        pendingDispatchReconnect?.let { mainHandler.removeCallbacks(it) }
        pendingDispatchReconnect = null

        val targetUrl = "${buildWsBaseUrl()}/api/v1/ws/driver/dispatch"
        val request = Request.Builder()
            .url(targetUrl)
            .addHeader("Authorization", "Bearer $token")
            .build()

        Log.i(TAG, "Connecting Driver Dispatch WebSocket: $targetUrl")
        dispatchWebSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (this@DriverWebSocketClient.dispatchWebSocket !== webSocket) return
                dispatchReconnectAttempt = 0
                _isDispatchConnected.value = true
                Log.i(TAG, "Driver Dispatch WebSocket connected.")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (this@DriverWebSocketClient.dispatchWebSocket !== webSocket) return
                if (text == "pong") return
                try {
                    val json = JSONObject(text)
                    val eventType = json.optString("event")
                        .ifBlank { json.optString("type") }
                        .ifBlank { json.optString("event_type") }
                        .trim()
                        .uppercase()

                    when {
                        eventType == "SESSION_REVOKED" -> {
                            Log.w(TAG, "Dispatch WebSocket session revoked by backend.")
                            handleSessionRevoked()
                        }
                        eventType == "DISPATCH_REFRESH" -> {
                            Log.i(TAG, "Dispatch refresh received; syncing active offers and ride.")
                            onDispatchRefresh?.invoke()
                        }
                        eventType == "DISPATCH_OFFER" -> {
                            val offer = parseDispatchOfferJson(text)
                            if (offer == null) {
                                Log.w(TAG, "Ignoring dispatch offer without a live persisted assignment identity/expiry.")
                                return
                            }

                            // Send delivery acknowledgement expected by backend ws.py
                            val ackPayload = JSONObject().apply {
                                put("type", "OFFER_ACK")
                                put("ride_id", offer.rideId)
                            }
                            webSocket.send(ackPayload.toString())

                            DriverRepository.onNewDispatchOfferReceived(offer)
                        }
                        eventType == "DISPATCH_OFFER_EXPIRED" -> {
                            val expiredRideId = json.optString("ride_id")
                            val expiredAssignmentId = json.optString("assignment_id")
                            DriverRepository.onDispatchOfferExpired(expiredRideId, expiredAssignmentId)
                            Log.i(TAG, "Dispatch offer expired; clearing matching pending offer.")
                        }
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Error parsing dispatch offer message: ${e.message}", e)
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "Driver Dispatch WebSocket closed: $code $reason")
                if (this@DriverWebSocketClient.dispatchWebSocket === webSocket) {
                    this@DriverWebSocketClient.dispatchWebSocket = null
                    _isDispatchConnected.value = false
                    if (code != 1000 && code != 1008) scheduleDispatchReconnect()
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "Driver Dispatch WebSocket failure (${response?.code}): ${t.message}")
                if (this@DriverWebSocketClient.dispatchWebSocket === webSocket) {
                    this@DriverWebSocketClient.dispatchWebSocket = null
                    _isDispatchConnected.value = false
                    if (response?.code != 401 && response?.code != 403) scheduleDispatchReconnect()
                }
            }
        })
    }

    fun connectRideTracking(rideId: String) {
        val token = DriverNetworkClient.authToken
        if (token.isNullOrBlank()) {
            Log.w(TAG, "Cannot connect Ride Tracking WebSocket: authToken is null/blank.")
            return
        }
        if (rideTrackingWebSocket != null && activeTrackingRideId == rideId) return
        disconnectRideTracking()
        isManualShutdown = false
        activeTrackingRideId = rideId

        val targetUrl = "${buildWsBaseUrl()}/api/v1/ws/rides/$rideId/tracking"
        val request = Request.Builder()
            .url(targetUrl)
            .addHeader("Authorization", "Bearer $token")
            .build()

        Log.i(TAG, "Connecting Pilot Ride Tracking WebSocket: $targetUrl")
        rideTrackingWebSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (this@DriverWebSocketClient.rideTrackingWebSocket !== webSocket) return
                rideTrackingReconnectAttempt = 0
                _isRideTrackingConnected.value = true
                Log.i(TAG, "Pilot Ride Tracking WebSocket connected for $rideId")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (!isCurrentRideTrackingCallback(
                        this@DriverWebSocketClient.rideTrackingWebSocket,
                        webSocket,
                        activeTrackingRideId,
                        rideId
                    )
                ) return
                if (text == "pong") return
                try {
                    val json = JSONObject(text)
                    val eventPayload = json.optJSONObject("payload") ?: json
                    val event = json.optString("event_type")
                        .ifBlank { json.optString("event") }
                        .ifBlank { json.optString("type") }
                        .uppercase()
                    if (event == "SESSION_REVOKED") {
                        Log.w(TAG, "Ride tracking session revoked by backend.")
                        handleSessionRevoked()
                        return
                    }

                    val eventRideId = eventPayload.optString("ride_id")
                        .ifBlank { json.optString("ride_id") }
                    if (eventRideId != rideId) return

                    if (event == "RIDE_CHAT_MESSAGE") {
                        _rideChatEventVersion.value = _rideChatEventVersion.value + 1L
                        return
                    }

                    val status = eventPayload.optString("status")
                        .ifBlank { json.optString("status") }
                        .ifBlank {
                            when (event) {
                                "RIDE_ACCEPTED" -> "ASSIGNED"
                                "DRIVER_ARRIVED" -> "ARRIVED"
                                "TRIP_STARTED", "TRIP_RESUMED" -> "IN_PROGRESS"
                                "TRIP_PAUSED" -> "PAUSED"
                                "TRIP_COMPLETED", "RIDE_COMPLETED" -> "COMPLETED"
                                "RIDE_CANCELLED" -> "CANCELLED"
                                "RIDE_EXPIRED" -> "EXPIRED"
                                else -> ""
                            }
                        }
                        .uppercase()

                    if (eventRideId.isNotBlank() && status.isNotBlank()) {
                        DriverRepository.updateActiveRideStatus(eventRideId, status)
                        if (status == "CANCELLED" || event == "RIDE_CANCELLED") {
                            DriverRepository.handleRideCancelledByPassenger()
                        }
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Error in ride tracking message: ${e.message}", e)
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (rideTrackingWebSocket === webSocket && activeTrackingRideId == rideId) {
                    rideTrackingWebSocket = null
                    _isRideTrackingConnected.value = false
                    if (code != 1000 && code != 1008) {
                        scheduleRideTrackingReconnect(rideId)
                    } else {
                        activeTrackingRideId = null
                    }
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "Ride tracking WebSocket failure: ${t.message}")
                if (rideTrackingWebSocket === webSocket && activeTrackingRideId == rideId) {
                    rideTrackingWebSocket = null
                    _isRideTrackingConnected.value = false
                    if (response?.code != 401 && response?.code != 403) {
                        scheduleRideTrackingReconnect(rideId)
                    } else {
                        activeTrackingRideId = null
                    }
                }
            }
        })
    }

    fun disconnectRideTracking() {
        pendingRideTrackingReconnect?.let { mainHandler.removeCallbacks(it) }
        pendingRideTrackingReconnect = null
        rideTrackingReconnectAttempt = 0
        try {
            rideTrackingWebSocket?.close(1000, "Trip concluded")
        } catch (_: Exception) {}
        rideTrackingWebSocket = null
        activeTrackingRideId = null
        _isRideTrackingConnected.value = false
    }

    fun disconnectAll() {
        isManualShutdown = true
        mainHandler.removeCallbacksAndMessages(null)
        pendingDispatchReconnect = null
        pendingRideTrackingReconnect = null
        dispatchReconnectAttempt = 0
        disconnectRideTracking()
        try {
            dispatchWebSocket?.close(1000, "Driver went offline")
        } catch (_: Exception) {}
        dispatchWebSocket = null
        _isDispatchConnected.value = false
    }
}
