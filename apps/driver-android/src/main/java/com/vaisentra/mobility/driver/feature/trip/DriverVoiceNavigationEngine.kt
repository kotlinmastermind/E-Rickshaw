package com.vaisentra.mobility.driver.feature.trip

import android.content.Context
import android.speech.tts.TextToSpeech
import android.util.Log
import com.mapbox.geojson.Point
import com.vaisentra.mobility.driver.components.haversineMeters
import com.vaisentra.mobility.driver.data.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.Locale
import kotlin.math.cos
import kotlin.math.hypot

internal fun distancePointToSegmentMeters(
    pLat: Double,
    pLng: Double,
    aLat: Double,
    aLng: Double,
    bLat: Double,
    bLng: Double
): Double {
    val cosLat = cos(Math.toRadians((aLat + bLat) / 2.0)).coerceAtLeast(0.1)
    val mPerDegLat = 111_320.0
    val mPerDegLng = 111_320.0 * cosLat
    val ax = 0.0
    val ay = 0.0
    val bx = (bLng - aLng) * mPerDegLng
    val by = (bLat - aLat) * mPerDegLat
    val px = (pLng - aLng) * mPerDegLng
    val py = (pLat - aLat) * mPerDegLat
    val ab2 = bx * bx + by * by
    if (ab2 <= 1e-6) return hypot(px - ax, py - ay)
    val t = ((px * bx + py * by) / ab2).coerceIn(0.0, 1.0)
    val projX = t * bx
    val projY = t * by
    return hypot(px - projX, py - projY)
}

internal fun minDistanceToPolylineMeters(lat: Double, lng: Double, polyline: List<Point>): Double {
    if (polyline.isEmpty()) return Double.MAX_VALUE
    if (polyline.size == 1) {
        return haversineMeters(lat, lng, polyline[0].latitude(), polyline[0].longitude())
    }
    var minDist = Double.MAX_VALUE
    for (i in 0 until polyline.size - 1) {
        val a = polyline[i]
        val b = polyline[i + 1]
        val d = distancePointToSegmentMeters(lat, lng, a.latitude(), a.longitude(), b.latitude(), b.longitude())
        if (d < minDist) minDist = d
    }
    return minDist
}

/**
 * Production Turn-by-Turn Voice Navigation Engine for Driver Cockpit.
 * Handles:
 * - Dynamic route calculation (Backend / Mapbox Directions)
 * - Road polyline coordinate generation
 * - Step-by-step maneuver advancement & off-route rerouting
 * - Real-time Voice Audio Guidance (TTS at 300m, 80m, and turn execution)
 */
object DriverVoiceNavigationEngine : TextToSpeech.OnInitListener {

    private const val TAG = "VoiceNavEngine"
    private const val OFF_ROUTE_THRESHOLD_METERS = 80.0
    private const val REROUTE_COOLDOWN_MS = 15_000L
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private var tts: TextToSpeech? = null
    private var isTtsReady = false

    // Live State
    private val _isNavigating = MutableStateFlow(false)
    val isNavigating: StateFlow<Boolean> = _isNavigating.asStateFlow()

    private val _isVoiceMuted = MutableStateFlow(false)
    val isVoiceMuted: StateFlow<Boolean> = _isVoiceMuted.asStateFlow()

    private val _routePoints = MutableStateFlow<List<Point>>(emptyList())
    val routePoints: StateFlow<List<Point>> = _routePoints.asStateFlow()

    private val _navSteps = MutableStateFlow<List<NavigationStepDto>>(emptyList())
    val navSteps: StateFlow<List<NavigationStepDto>> = _navSteps.asStateFlow()

    private val _currentStepIndex = MutableStateFlow(0)
    val currentStepIndex: StateFlow<Int> = _currentStepIndex.asStateFlow()

    private val _currentInstruction = MutableStateFlow("Starting navigation...")
    val currentInstruction: StateFlow<String> = _currentInstruction.asStateFlow()

    private val _currentManeuver = MutableStateFlow("STRAIGHT")
    val currentManeuver: StateFlow<String> = _currentManeuver.asStateFlow()

    private val _distanceToNextManeuverMeters = MutableStateFlow(0)
    val distanceToNextManeuverMeters: StateFlow<Int> = _distanceToNextManeuverMeters.asStateFlow()

    private var destinationLat: Double = 0.0
    private var destinationLng: Double = 0.0
    private var currentDestTitle: String = "Destination"
    private var prevUpdateLat: Double = Double.NaN
    private var prevUpdateLng: Double = Double.NaN
    private var stepDistanceTraveledMeters: Double = 0.0
    private var lastRerouteTimestampMs: Long = 0L
    @Volatile
    private var isRerouting: Boolean = false

    // Voice announcement threshold gates to avoid repeating prompts
    private var announced300m = false
    private var announced80m = false
    private var announcedTurn = false

    fun init(context: Context) {
        if (tts == null) {
            tts = TextToSpeech(context.applicationContext, this)
        }
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            val result = tts?.setLanguage(Locale("en", "IN"))
            if (result == TextToSpeech.LANG_MISSING_DATA || result == TextToSpeech.LANG_NOT_SUPPORTED) {
                tts?.setLanguage(Locale.US)
            }
            tts?.setSpeechRate(0.95f)
            tts?.setPitch(1.0f)
            isTtsReady = true
            Log.d(TAG, "TextToSpeech Voice Engine ready.")
        } else {
            Log.w(TAG, "TextToSpeech init failed.")
        }
    }

    fun toggleVoiceMute() {
        _isVoiceMuted.value = !_isVoiceMuted.value
        if (!_isVoiceMuted.value) {
            speak("Voice guidance unmuted")
        }
    }

    fun speak(text: String) {
        if (_isVoiceMuted.value || !isTtsReady) return
        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "NAV_${System.currentTimeMillis()}")
    }

    /**
     * Starts active navigation: fetches backend road directions, polyline & maneuver steps
     */
    fun startNavigation(
        context: Context,
        originLat: Double,
        originLng: Double,
        destLat: Double,
        destLng: Double,
        destinationTitle: String = "Destination",
        rideId: String? = null
    ) {
        init(context)
        destinationLat = destLat
        destinationLng = destLng
        currentDestTitle = destinationTitle
        prevUpdateLat = Double.NaN
        prevUpdateLng = Double.NaN
        stepDistanceTraveledMeters = 0.0
        lastRerouteTimestampMs = 0L
        isRerouting = false
        _isNavigating.value = true
        _currentStepIndex.value = 0
        resetAnnouncementGates()

        fetchGuidance(originLat, originLng, destLat, destLng, destinationTitle, isReroute = false, rideId = rideId)
    }

    private fun fetchGuidance(
        originLat: Double,
        originLng: Double,
        destLat: Double,
        destLng: Double,
        destinationTitle: String,
        isReroute: Boolean,
        rideId: String? = null
    ) {
        scope.launch {
            try {
                // For an assigned ride, the persisted customer-selected route is
                // authoritative. Do not combine its geometry with maneuvers from a
                // separately recalculated route: those instructions may describe
                // different roads.
                if (!isReroute && !rideId.isNullOrBlank()) {
                    val persistedRes = DriverNetworkClient.apiService.getRidePersistedRoute(rideId)
                    val persistedBody = persistedRes.body()
                    val persistedPoints = if (persistedRes.isSuccessful && persistedBody != null) {
                        persistedBody.points.map {
                            Point.fromLngLat(it.longitude, it.latitude)
                        }
                    } else {
                        emptyList()
                    }
                    if (persistedPoints.size >= 2) {
                        _routePoints.value = persistedPoints
                        _navSteps.value = emptyList()
                        _currentStepIndex.value = 0
                        _currentInstruction.value = "Follow the selected road route displayed on the map"
                        _currentManeuver.value = "STRAIGHT"
                        _distanceToNextManeuverMeters.value = 0
                        resetAnnouncementGates()
                        speak("Follow the selected road route displayed on the map to $destinationTitle.")
                    } else {
                        _routePoints.value = emptyList()
                        _navSteps.value = emptyList()
                        _isNavigating.value = false
                        _currentInstruction.value = "The customer's selected road route is unavailable. Navigation stopped."
                        _currentManeuver.value = "NONE"
                        _distanceToNextManeuverMeters.value = 0
                        speak("The selected road route is unavailable. Navigation has been stopped.")
                    }
                    return@launch
                }

                // Non-ride navigation and off-route refreshes may use live guidance.
                // Accept live guidance only when it contains real road geometry and
                // explicit maneuvers; never fabricate a straight-line route or turns.
                val res = DriverNetworkClient.apiService.getNavigationGuidance(
                    originLat = originLat,
                    originLng = originLng,
                    destLat = destLat,
                    destLng = destLng
                )
                val data = res.body()
                val guidancePoints = if (res.isSuccessful && data != null) {
                    data.points.map { Point.fromLngLat(it.longitude, it.latitude) }
                } else {
                    emptyList()
                }
                val guidanceSteps = data?.steps.orEmpty()

                if (guidancePoints.size >= 2 && guidanceSteps.isNotEmpty()) {
                    _routePoints.value = guidancePoints
                    _navSteps.value = guidanceSteps
                    _currentStepIndex.value = 0
                    resetAnnouncementGates()
                    applyStep(0)
                    if (isReroute) {
                        speak("Rerouting. ${_currentInstruction.value}")
                    } else {
                        speak("Starting route to $destinationTitle. In ${_distanceToNextManeuverMeters.value} meters, ${_currentInstruction.value}.")
                    }
                } else if (!isReroute) {
                    _routePoints.value = emptyList()
                    _navSteps.value = emptyList()
                    _isNavigating.value = false
                    _currentInstruction.value = "Verified road route unavailable. Navigation stopped."
                    _currentManeuver.value = "NONE"
                    _distanceToNextManeuverMeters.value = 0
                    speak("Verified road route unavailable. Navigation has been stopped.")
                }
            } catch (e: Exception) {
                Log.w(TAG, "getNavigationGuidance error: ${e.message}")
                if (!isReroute) {
                    _routePoints.value = emptyList()
                    _navSteps.value = emptyList()
                    _isNavigating.value = false
                    _currentInstruction.value = "Verified road route unavailable. Navigation stopped."
                    _currentManeuver.value = "NONE"
                    _distanceToNextManeuverMeters.value = 0
                    speak("Verified road route unavailable. Navigation has been stopped.")
                }
            } finally {
                isRerouting = false
            }
        }
    }

    /**
     * Called automatically on high-frequency GPS ping to evaluate turn proximity & off-route rerouting.
     */
    fun onLocationUpdate(currentLat: Double, currentLng: Double) {
        if (!_isNavigating.value) return

        val steps = _navSteps.value
        val idx = _currentStepIndex.value

        // Check overall distance to final destination
        val metersToDest = haversineMeters(currentLat, currentLng, destinationLat, destinationLng).toInt()

        if (metersToDest <= 30) {
            _currentInstruction.value = "You have arrived at your destination"
            _currentManeuver.value = "ARRIVE"
            _distanceToNextManeuverMeters.value = 0
            speak("You have arrived at your destination.")
            stopNavigation()
            return
        }

        // Off-route detection (> 80m from route polyline with 15s cooldown)
        val poly = _routePoints.value
        val nowMs = System.currentTimeMillis()
        if (poly.size >= 2 &&
            !isRerouting &&
            (nowMs - lastRerouteTimestampMs) >= REROUTE_COOLDOWN_MS &&
            minDistanceToPolylineMeters(currentLat, currentLng, poly) > OFF_ROUTE_THRESHOLD_METERS
        ) {
            isRerouting = true
            lastRerouteTimestampMs = nowMs
            fetchGuidance(currentLat, currentLng, destinationLat, destinationLng, currentDestTitle, isReroute = true)
            return
        }

        if (idx >= steps.size) return
        val currentStep = steps[idx]

        // Track actual distance traveled along current step using consecutive GPS pings
        if (prevUpdateLat.isFinite() && prevUpdateLng.isFinite()) {
            val delta = haversineMeters(prevUpdateLat, prevUpdateLng, currentLat, currentLng)
            if (delta.isFinite() && delta in 0.0..500.0) {
                stepDistanceTraveledMeters += delta
            }
        }
        prevUpdateLat = currentLat
        prevUpdateLng = currentLng

        val remainingInStep = (currentStep.distanceMeters - stepDistanceTraveledMeters).toInt().coerceAtLeast(0)
        _distanceToNextManeuverMeters.value = remainingInStep

        // 300 Meters Announcement Gate
        if (remainingInStep in 250..350 && !announced300m) {
            announced300m = true
            speak("In 300 meters, ${currentStep.instruction}")
        }

        // 80 Meters Immediate Warning Gate
        if (remainingInStep in 60..100 && !announced80m) {
            announced80m = true
            speak("In 80 meters, ${currentStep.instruction}")
        }

        // Turn Execution Gate (< 25 meters -> Advance Step)
        if (remainingInStep <= 25 && !announcedTurn) {
            announcedTurn = true
            speak(currentStep.instruction)

            // Advance to next step
            val nextIdx = idx + 1
            if (nextIdx < steps.size) {
                stepDistanceTraveledMeters = 0.0
                _currentStepIndex.value = nextIdx
                applyStep(nextIdx)
                resetAnnouncementGates()
            }
        }
    }

    private fun applyStep(index: Int) {
        val steps = _navSteps.value
        if (index in steps.indices) {
            val step = steps[index]
            stepDistanceTraveledMeters = 0.0
            _currentInstruction.value = step.instruction
            _currentManeuver.value = step.maneuver.uppercase()
            _distanceToNextManeuverMeters.value = step.distanceMeters.toInt()
        }
    }

    private fun resetAnnouncementGates() {
        announced300m = false
        announced80m = false
        announcedTurn = false
    }

    fun stopNavigation() {
        _isNavigating.value = false
        isRerouting = false
        prevUpdateLat = Double.NaN
        prevUpdateLng = Double.NaN
        stepDistanceTraveledMeters = 0.0
        tts?.stop()
    }

    private fun generateFallbackSteps(oLat: Double, oLng: Double, dLat: Double, dLng: Double): List<NavigationStepDto> {
        val totalMeters = haversineMeters(oLat, oLng, dLat, dLng)
        return listOf(
            NavigationStepDto("Head straight towards destination corridor", "STRAIGHT", (totalMeters * 0.4).coerceAtLeast(100.0)),
            NavigationStepDto("Continue straight along the transit corridor", "STRAIGHT", (totalMeters * 0.4).coerceAtLeast(100.0)),
            NavigationStepDto("Destination is approaching on your left", "ARRIVE", (totalMeters * 0.2).coerceAtLeast(30.0))
        )
    }
}