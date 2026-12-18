package com.vaisentra.mobility.rider.data

import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Real-time WebSocket Client for RiderGo
 * Connects to /api/v1/ws/rides/{ride_id}/tracking to receive:
 * - Driver dispatch and assignment updates
 * - Real-time vehicle GPS telemetry
 * - Trip state transitions (ASSIGNED -> ARRIVED -> IN_PROGRESS -> COMPLETED)
 */
object RiderWebSocketClient {

    private const val TAG = "RiderWebSocket"
    private var webSocket: WebSocket? = null
    private var activeRideId: String? = null
    private var reconnectAttempt: Int = 0
    @Volatile
    private var isManualDisconnect: Boolean = false
    @Volatile
    private var isSocketOpen: Boolean = false
    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private val _rideChatEventVersion = MutableStateFlow(0L)
    val rideChatEventVersion: StateFlow<Long> = _rideChatEventVersion.asStateFlow()
    private val _connectedRideId = MutableStateFlow<String?>(null)
    val connectedRideId: StateFlow<String?> = _connectedRideId.asStateFlow()

    fun isRideTrackingConnected(rideId: String): Boolean {
        return isSocketOpen && activeRideId == rideId && webSocket != null
    }

    private fun scheduleReconnect(rideId: String) {
        if (isManualDisconnect || activeRideId != rideId || NetworkClient.authToken.isNullOrBlank()) return
        val delayMs = (1500L shl reconnectAttempt.coerceAtMost(4)).coerceAtMost(24_000L)
        reconnectAttempt++
        mainHandler.postDelayed({
            if (!isManualDisconnect && activeRideId == rideId && webSocket == null) {
                connectRideTracking(rideId)
            }
        }, delayMs)
    }

    private val client: OkHttpClient by lazy {
        NetworkClient.newWebSocketClient()
    }

    fun connectRideTracking(rideId: String) {
        if (webSocket != null && activeRideId == rideId) {
            Log.d(TAG, "WebSocket already connected for ride: $rideId")
            return
        }
        disconnect()
        isManualDisconnect = false
        isSocketOpen = false
        activeRideId = rideId
        val baseHttpUrl = NetworkClient.baseUrl.trimEnd('/')
        val wsBaseUrl = if (baseHttpUrl.startsWith("https://")) {
            baseHttpUrl.replaceFirst("https://", "wss://")
        } else {
            baseHttpUrl.replaceFirst("http://", "ws://")
        }
        val targetUrl = "$wsBaseUrl/api/v1/ws/rides/$rideId/tracking"

        val requestBuilder = Request.Builder().url(targetUrl)
        NetworkClient.authToken?.let { token ->
            requestBuilder.addHeader("Authorization", "Bearer $token")
        }

        Log.i(TAG, "Connecting WebSocket to: $targetUrl")
        webSocket = client.newWebSocket(requestBuilder.build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (this@RiderWebSocketClient.webSocket === webSocket && activeRideId == rideId) {
                    isSocketOpen = true
                    _connectedRideId.value = rideId
                    reconnectAttempt = 0
                }
                Log.i(TAG, "WebSocket connection established for ride $rideId")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (!isCurrentRideTrackingCallback(
                        this@RiderWebSocketClient.webSocket,
                        webSocket,
                        activeRideId,
                        rideId
                    )
                ) return
                try {
                    val json = JSONObject(text)
                    val eventType = json.optString("event_type")
                        .ifBlank { json.optString("type") }
                        .ifBlank { json.optString("event") }
                        .trim()
                        .uppercase()
                    val payload = json.optJSONObject("payload") ?: json

                    when (eventType) {
                        "RIDE_CHAT_MESSAGE" -> {
                            val eventRideId = payload.optString("ride_id")
                                .ifBlank { json.optString("ride_id") }
                            if (eventRideId == rideId) {
                                _rideChatEventVersion.value = _rideChatEventVersion.value + 1L
                            }
                        }
                        "STATUS_UPDATE", "RIDE_UPDATE", "RIDE_STATE_SNAPSHOT",
                        "RIDE_ACCEPTED", "DRIVER_ARRIVED", "TRIP_STARTED",
                        "TRIP_PAUSED", "TRIP_RESUMED", "TRIP_COMPLETED",
                        "RIDE_COMPLETED", "RIDE_CANCELLED", "RIDE_EXPIRED" -> {
                            val eventRideId = payload.optString("ride_id")
                                .ifBlank { json.optString("ride_id") }
                            if (eventRideId != rideId) return

                            val mappedEventStatus = when (eventType) {
                                "RIDE_ACCEPTED" -> "ASSIGNED"
                                "DRIVER_ARRIVED" -> "ARRIVED"
                                "TRIP_STARTED", "TRIP_RESUMED" -> "IN_PROGRESS"
                                "TRIP_PAUSED" -> "PAUSED"
                                "TRIP_COMPLETED", "RIDE_COMPLETED" -> "COMPLETED"
                                "RIDE_CANCELLED" -> "CANCELLED"
                                "RIDE_EXPIRED" -> "EXPIRED"
                                else -> ""
                            }
                            val status = payload.optString("status")
                                .ifBlank { json.optString("status") }
                                .trim()
                                .uppercase()
                                .ifBlank { mappedEventStatus }
                            if (status.isNotBlank()) {
                                RiderRepository.updateActiveRideStatus(rideId, status)
                            }
                        }
                        "DRIVER_LOCATION_UPDATE" -> {
                            // A ride channel may carry many event types; accept location only
                            // when its envelope matches this socket's authorized ride.
                            if (json.optString("ride_id") != rideId ||
                                json.optString("driver_id").isBlank()
                            ) return

                            val timestamp = payload.optString("timestamp")
                                .ifBlank { json.optString("timestamp") }
                            if (timestamp.isBlank()) return

                            val lat = payload.optDouble("latitude", Double.NaN)
                            val lng = payload.optDouble("longitude", Double.NaN)
                            val speedMps = if (payload.has("speed_mps") && !payload.isNull("speed_mps")) {
                                payload.optDouble("speed_mps", Double.NaN)
                            } else null
                            val speedKmh = speedMps?.takeIf { it.isFinite() && it >= 0.0 }?.times(3.6)

                            if (lat.isFinite() && lng.isFinite() &&
                                lat in -90.0..90.0 && lng in -180.0..180.0
                            ) {
                                RiderRepository.updateDriverLiveLocation(lat, lng, speedKmh)
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "Error parsing WebSocket event: ${e.message}", e)
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                Log.d(TAG, "WebSocket closing (code=$code, reason=$reason)")
                if (this@RiderWebSocketClient.webSocket === webSocket) {
                    isSocketOpen = false
                    _connectedRideId.value = null
                }
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                Log.i(TAG, "WebSocket closed for ride $rideId")
                if (this@RiderWebSocketClient.webSocket === webSocket && activeRideId == rideId) {
                    isSocketOpen = false
                    _connectedRideId.value = null
                    this@RiderWebSocketClient.webSocket = null
                    if (code != 1000 && code != 1008) scheduleReconnect(rideId)
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w(TAG, "WebSocket failure on ride $rideId: ${t.message}")
                if (this@RiderWebSocketClient.webSocket === webSocket && activeRideId == rideId) {
                    isSocketOpen = false
                    _connectedRideId.value = null
                    this@RiderWebSocketClient.webSocket = null
                    if (response?.code != 401 && response?.code != 403) scheduleReconnect(rideId)
                }
            }
        })
    }

    fun disconnect() {
        isManualDisconnect = true
        isSocketOpen = false
        _connectedRideId.value = null
        mainHandler.removeCallbacksAndMessages(null)
        try {
            webSocket?.close(1000, "App disconnected WebSocket")
        } catch (e: Exception) {
            Log.w(TAG, "Error closing WebSocket: ${e.message}")
        } finally {
            webSocket = null
            activeRideId = null
            reconnectAttempt = 0
        }
    }
}

