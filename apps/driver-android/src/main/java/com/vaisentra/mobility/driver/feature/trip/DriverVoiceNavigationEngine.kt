package com.vaisentra.mobility.driver.feature.trip

import android.content.Context
import android.speech.tts.TextToSpeech
import android.util.Log
import com.mapbox.geojson.Point
import com.vaisentra.mobility.driver.components.haversineMeters
import com.vaisentra.mobility.driver.data.DriverNetworkClient
import com.vaisentra.mobility.driver.data.NavigationStepDto
import com.vaisentra.mobility.driver.data.RoutePointDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.Locale
import java.util.ArrayDeque
import kotlin.math.cos
import kotlin.math.hypot

internal data class RouteProjection(
    val distanceAlongMeters: Double,
    val distanceFromRouteMeters: Double,
)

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
    val bx = (bLng - aLng) * mPerDegLng
    val by = (bLat - aLat) * mPerDegLat
    val px = (pLng - aLng) * mPerDegLng
    val py = (pLat - aLat) * mPerDegLat
    val ab2 = bx * bx + by * by
    if (ab2 <= 1e-6) return hypot(px, py)
    val t = ((px * bx + py * by) / ab2).coerceIn(0.0, 1.0)
    return hypot(px - t * bx, py - t * by)
}

internal fun minDistanceToPolylineMeters(lat: Double, lng: Double, polyline: List<Point>): Double {
    return projectOntoPolylineMeters(lat, lng, polyline)?.distanceFromRouteMeters ?: Double.MAX_VALUE
}

/** Projects a GPS fix onto the closest route segment and returns monotonic chainage candidate. */
internal fun projectOntoPolylineMeters(lat: Double, lng: Double, polyline: List<Point>): RouteProjection? {
    if (!lat.isFinite() || !lng.isFinite() || polyline.isEmpty()) return null
    if (polyline.size == 1) {
        return RouteProjection(0.0, haversineMeters(lat, lng, polyline[0].latitude(), polyline[0].longitude()))
    }

    var bestDistance = Double.MAX_VALUE
    var bestAlong = 0.0
    var cumulative = 0.0
    for (index in 0 until polyline.size - 1) {
        val a = polyline[index]
        val b = polyline[index + 1]
        val cosLat = cos(Math.toRadians((a.latitude() + b.latitude()) / 2.0)).coerceAtLeast(0.1)
        val mPerDegLat = 111_320.0
        val mPerDegLng = 111_320.0 * cosLat
        val bx = (b.longitude() - a.longitude()) * mPerDegLng
        val by = (b.latitude() - a.latitude()) * mPerDegLat
        val px = (lng - a.longitude()) * mPerDegLng
        val py = (lat - a.latitude()) * mPerDegLat
        val lengthSquared = bx * bx + by * by
        val t = if (lengthSquared <= 1e-6) 0.0 else ((px * bx + py * by) / lengthSquared).coerceIn(0.0, 1.0)
        val crossTrack = hypot(px - t * bx, py - t * by)
        val segmentLength = haversineMeters(a.latitude(), a.longitude(), b.latitude(), b.longitude())
        if (crossTrack < bestDistance) {
            bestDistance = crossTrack
            bestAlong = cumulative + segmentLength * t
        }
        cumulative += segmentLength
    }
    return RouteProjection(bestAlong, bestDistance)
}

internal fun polylineLengthMeters(polyline: List<Point>): Double {
    if (polyline.size < 2) return 0.0
    return (0 until polyline.size - 1).sumOf { index ->
        haversineMeters(
            polyline[index].latitude(), polyline[index].longitude(),
            polyline[index + 1].latitude(), polyline[index + 1].longitude()
        )
    }
}

internal fun normalizedManeuver(maneuver: String, modifier: String): String {
    val normalizedModifier = modifier.trim().uppercase().replace('-', '_').replace(' ', '_')
    val normalizedType = maneuver.trim().uppercase().replace('-', '_').replace(' ', '_')
    return when {
        normalizedType.contains("ARRIV") -> "ARRIVE"
        normalizedType.contains("UTURN") || normalizedType.contains("U_TURN") || normalizedModifier.contains("UTURN") -> "UTURN"
        normalizedType.contains("ROUNDABOUT") || normalizedType.contains("ROTARY") -> "ROUNDABOUT"
        normalizedModifier.contains("LEFT") || normalizedType.contains("LEFT") -> "LEFT"
        normalizedModifier.contains("RIGHT") || normalizedType.contains("RIGHT") -> "RIGHT"
        normalizedType.contains("DEPART") -> "STRAIGHT"
        else -> "STRAIGHT"
    }
}

internal fun hindiManeuverAnnouncement(maneuver: String, modifier: String, distanceMeters: Int? = null): String {
    val direction = when (normalizedManeuver(maneuver, modifier)) {
        "LEFT" -> "बाएँ मुड़ें"
        "RIGHT" -> "दाएँ मुड़ें"
        "UTURN" -> "यू-टर्न लें"
        "ROUNDABOUT" -> "आगे गोल चक्कर से निकलें"
        "ARRIVE" -> "आपकी मंज़िल आ गई है"
        else -> "सीधे चलते रहें"
    }
    return if (distanceMeters != null && distanceMeters > 0) {
        "आगे $distanceMeters मीटर पर $direction"
    } else {
        "अब $direction"
    }
}

data class NavigationInstructionStep(
    val instruction: String,
    val maneuver: String,
    val modifier: String,
    val roadName: String?,
    val distanceMeters: Double,
    val durationSeconds: Double
)

/** Drops null, non-finite and out-of-range coordinates without inventing replacement geometry. */
internal fun normalizeNavigationPoints(points: List<RoutePointDto?>?): List<Point> {
    return points.orEmpty().mapNotNull { point ->
        val latitude = point?.latitude ?: return@mapNotNull null
        val longitude = point.longitude ?: return@mapNotNull null
        if (!latitude.isFinite() || !longitude.isFinite() ||
            latitude !in -90.0..90.0 || longitude !in -180.0..180.0
        ) {
            null
        } else {
            Point.fromLngLat(longitude, latitude)
        }
    }
}

/** Converts provider DTOs into safe domain values before they reach StateFlow or TTS. */
internal fun normalizeNavigationSteps(steps: List<NavigationStepDto?>?): List<NavigationInstructionStep> {
    return steps.orEmpty().mapNotNull { step ->
        step ?: return@mapNotNull null
        val maneuver = step.maneuver?.trim()?.takeIf { it.isNotEmpty() } ?: "STRAIGHT"
        val modifier = step.modifier?.trim().orEmpty()
        val normalized = normalizedManeuver(maneuver, modifier)
        val instruction = step.instruction?.trim()?.takeIf { it.isNotEmpty() } ?: when (normalized) {
            "LEFT" -> "Turn left"
            "RIGHT" -> "Turn right"
            "UTURN" -> "Make a U-turn"
            "ROUNDABOUT" -> "Continue through the roundabout"
            "ARRIVE" -> "You have arrived at your destination"
            else -> step.roadName?.trim()?.takeIf { it.isNotEmpty() }?.let { "Continue on $it" } ?: "Continue straight"
        }
        val distanceMeters = step.distanceMeters?.takeIf { it.isFinite() && it >= 0.0 } ?: 0.0
        val durationSeconds = step.durationSeconds?.takeIf { it.isFinite() && it >= 0.0 } ?: 0.0
        NavigationInstructionStep(
            instruction = instruction,
            maneuver = maneuver,
            modifier = modifier,
            roadName = step.roadName?.trim()?.takeIf { it.isNotEmpty() },
            distanceMeters = distanceMeters,
            durationSeconds = durationSeconds
        )
    }
}

/**
 * Driver turn-by-turn navigation. Booked rides use the exact saved route and its
 * maneuver list; off-route recalculations replace both geometry and maneuvers together.
 */
object DriverVoiceNavigationEngine : TextToSpeech.OnInitListener {

    private const val TAG = "VoiceNavEngine"
    private const val OFF_ROUTE_THRESHOLD_METERS = 80.0
    private const val REROUTE_COOLDOWN_MS = 15_000L
    private const val TURN_NOW_THRESHOLD_METERS = 20.0
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private var tts: TextToSpeech? = null
    private var isTtsReady = false
    private var isHindiVoiceSupported = true
    private val pendingSpeech = ArrayDeque<Pair<String, Int>>()

    private val _isNavigating = MutableStateFlow(false)
    val isNavigating: StateFlow<Boolean> = _isNavigating.asStateFlow()
    private val _isVoiceMuted = MutableStateFlow(false)
    val isVoiceMuted: StateFlow<Boolean> = _isVoiceMuted.asStateFlow()
    private val _routePoints = MutableStateFlow<List<Point>>(emptyList())
    val routePoints: StateFlow<List<Point>> = _routePoints.asStateFlow()
    private val _navSteps = MutableStateFlow<List<NavigationInstructionStep>>(emptyList())
    val navSteps: StateFlow<List<NavigationInstructionStep>> = _navSteps.asStateFlow()
    private val _currentStepIndex = MutableStateFlow(0)
    val currentStepIndex: StateFlow<Int> = _currentStepIndex.asStateFlow()
    private val _currentInstruction = MutableStateFlow("Preparing turn-by-turn navigation…")
    val currentInstruction: StateFlow<String> = _currentInstruction.asStateFlow()
    private val _currentManeuver = MutableStateFlow("STRAIGHT")
    val currentManeuver: StateFlow<String> = _currentManeuver.asStateFlow()
    private val _distanceToNextManeuverMeters = MutableStateFlow(0)
    val distanceToNextManeuverMeters: StateFlow<Int> = _distanceToNextManeuverMeters.asStateFlow()
    private val _travelledDistanceMeters = MutableStateFlow(0)
    val travelledDistanceMeters: StateFlow<Int> = _travelledDistanceMeters.asStateFlow()
    private val _remainingDistanceMeters = MutableStateFlow(0)
    val remainingDistanceMeters: StateFlow<Int> = _remainingDistanceMeters.asStateFlow()

    private var destinationLat: Double = 0.0
    private var destinationLng: Double = 0.0
    private var currentDestTitle: String = "Destination"
    private var activeRideId: String? = null
    private var lastRerouteTimestampMs: Long = 0L
    private var currentRouteProgressMeters: Double = 0.0
    private var currentRouteLengthMeters: Double = 0.0
    private var completedRouteMeters: Double = 0.0
    @Volatile private var isRerouting: Boolean = false

    private var announced300m = false
    private var announced200m = false
    private var announced100m = false
    private var announcedTurn = false

    fun init(context: Context) {
        if (tts == null) tts = TextToSpeech(context.applicationContext, this)
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            val hindi = tts?.setLanguage(Locale("hi", "IN"))
            isHindiVoiceSupported = hindi != null &&
                hindi != TextToSpeech.LANG_MISSING_DATA &&
                hindi != TextToSpeech.LANG_NOT_SUPPORTED
            if (!isHindiVoiceSupported) {
                val indianEnglish = tts?.setLanguage(Locale("en", "IN"))
                if (indianEnglish == TextToSpeech.LANG_MISSING_DATA || indianEnglish == TextToSpeech.LANG_NOT_SUPPORTED) {
                    tts?.setLanguage(Locale.US)
                }
            }
            tts?.setSpeechRate(0.95f)
            tts?.setPitch(1.0f)
            isTtsReady = true
            Log.d(TAG, "TextToSpeech voice guidance ready.")
            val queuedSpeech = synchronized(pendingSpeech) {
                pendingSpeech.toList().also { pendingSpeech.clear() }
            }
            queuedSpeech.forEach { (utterance, queueMode) -> speak(utterance, queueMode) }
        } else {
            Log.w(TAG, "TextToSpeech initialization failed.")
        }
    }

    fun toggleVoiceMute() {
        _isVoiceMuted.value = !_isVoiceMuted.value
        if (_isVoiceMuted.value) {
            synchronized(pendingSpeech) { pendingSpeech.clear() }
            tts?.stop()
        } else {
            speak(if (isHindiVoiceSupported) "आवाज़ से रास्ता बताना फिर से चालू है" else "Voice guidance is on")
        }
    }

    fun speak(text: String, queueMode: Int = TextToSpeech.QUEUE_FLUSH) {
        if (_isVoiceMuted.value || text.isBlank()) return
        if (!isTtsReady) {
            synchronized(pendingSpeech) {
                if (pendingSpeech.size >= 8) pendingSpeech.removeFirst()
                pendingSpeech.addLast(text to queueMode)
            }
            return
        }
        tts?.speak(text, queueMode, null, "NAV_${System.currentTimeMillis()}")
    }

    private fun maneuverAnnouncement(
        maneuver: String,
        modifier: String,
        distanceMeters: Int? = null,
    ): String {
        if (isHindiVoiceSupported) {
            return hindiManeuverAnnouncement(maneuver, modifier, distanceMeters)
        }
        val direction = when (normalizedManeuver(maneuver, modifier)) {
            "LEFT" -> "turn left"
            "RIGHT" -> "turn right"
            "UTURN" -> "make a U-turn"
            "ROUNDABOUT" -> "continue through the roundabout"
            "ARRIVE" -> "you have arrived at your destination"
            else -> "continue straight"
        }
        return if (distanceMeters != null && distanceMeters > 0) {
            "In $distanceMeters meters, $direction"
        } else {
            "$direction now"
        }
    }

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
        tts?.stop()
        synchronized(pendingSpeech) { pendingSpeech.clear() }
        destinationLat = destLat
        destinationLng = destLng
        currentDestTitle = destinationTitle
        activeRideId = rideId
        lastRerouteTimestampMs = 0L
        isRerouting = false
        currentRouteProgressMeters = 0.0
        currentRouteLengthMeters = 0.0
        completedRouteMeters = 0.0
        _travelledDistanceMeters.value = 0
        _remainingDistanceMeters.value = 0
        _routePoints.value = emptyList()
        _navSteps.value = emptyList()
        _currentInstruction.value = "Preparing turn-by-turn navigation…"
        _currentManeuver.value = "STRAIGHT"
        _distanceToNextManeuverMeters.value = 0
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
                if (!isReroute && !rideId.isNullOrBlank()) {
                    val response = DriverNetworkClient.apiService.getRidePersistedRoute(rideId)
                    val body = response.body()
                    val points = if (response.isSuccessful && body != null) {
                        normalizeNavigationPoints(body.points)
                    } else emptyList()
                    val steps = normalizeNavigationSteps(body?.steps)
                    if (points.size >= 2) {
                        applyGuidance(points, steps, isReroute = false)
                        if (steps.isEmpty()) {
                            _currentInstruction.value = "Turn-by-turn directions are unavailable for this previously booked route"
                            _currentManeuver.value = "STRAIGHT"
                            speak("इस बुक की गई राइड के लिए मोड़ की जानकारी उपलब्ध नहीं है। मैप पर दिखाए गए रास्ते पर चलें।")
                        } else {
                            announceRouteStart(destinationTitle, steps)
                        }
                    } else {
                        _routePoints.value = emptyList()
                        _navSteps.value = emptyList()
                        _isNavigating.value = false
                        _currentInstruction.value = "The customer's selected road route is unavailable. Navigation stopped."
                        _currentManeuver.value = "NONE"
                        _distanceToNextManeuverMeters.value = 0
                        publishDistanceProgress()
                        speak("ग्राहक द्वारा चुना गया सड़क का रास्ता उपलब्ध नहीं है। नेविगेशन रोक दिया गया है।")
                    }
                    return@launch
                }

                val response = DriverNetworkClient.apiService.getNavigationGuidance(
                    originLat = originLat,
                    originLng = originLng,
                    destLat = destLat,
                    destLng = destLng,
                    rideId = rideId
                )
                val body = response.body()
                val points = if (response.isSuccessful && body != null) {
                    normalizeNavigationPoints(body.points)
                } else emptyList()
                val steps = normalizeNavigationSteps(body?.steps)
                Log.i(
                    TAG,
                    "Navigation guidance response: http=${response.code()} success=${body?.success} " +
                        "provider=${body?.providerMode ?: "unknown"} points=${points.size} steps=${steps.size}"
                )
                if (points.size >= 2) {
                    applyGuidance(points, steps, isReroute)
                    if (steps.isEmpty()) {
                        _currentInstruction.value = "Follow the verified road route shown on the map"
                        _currentManeuver.value = "STRAIGHT"
                        if (!isReroute) {
                            speak("सड़क का रास्ता मिल गया है। मैप पर दिखाए गए रास्ते पर चलते रहें।")
                        }
                    } else if (isReroute) {
                        speak("रास्ता बदला जा रहा है। ${_currentInstruction.value}")
                    } else {
                        announceRouteStart(destinationTitle, steps)
                    }
                } else if (!isReroute) {
                    _routePoints.value = emptyList()
                    _navSteps.value = emptyList()
                    _isNavigating.value = false
                    _currentInstruction.value = "Verified road route unavailable. Navigation stopped."
                    _currentManeuver.value = "NONE"
                    _distanceToNextManeuverMeters.value = 0
                    publishDistanceProgress()
                    speak("सत्यापित सड़क का रास्ता उपलब्ध नहीं है। नेविगेशन रोक दिया गया है।")
                }
            } catch (error: Exception) {
                Log.w(TAG, "Navigation guidance response handling failed", error)
                if (!isReroute) {
                    _routePoints.value = emptyList()
                    _navSteps.value = emptyList()
                    _isNavigating.value = false
                    _currentInstruction.value = "Verified road route unavailable. Navigation stopped."
                    _currentManeuver.value = "NONE"
                    _distanceToNextManeuverMeters.value = 0
                    publishDistanceProgress()
                    speak("सत्यापित सड़क का रास्ता उपलब्ध नहीं है। नेविगेशन रोक दिया गया है।")
                }
            } finally {
                isRerouting = false
            }
        }
    }

    private fun announceRouteStart(destinationTitle: String, steps: List<NavigationInstructionStep>) {
        val nextTurn = steps.getOrNull(1) ?: steps.firstOrNull()
        val distanceToTurn = steps.firstOrNull()?.distanceMeters?.toInt()?.coerceAtLeast(0)
        val cue = nextTurn?.let {
            maneuverAnnouncement(it.maneuver, it.modifier, distanceToTurn)
        } ?: "सीधे चलते रहें"
        val startMessage = if (isHindiVoiceSupported) {
            "$destinationTitle तक रास्ता शुरू हो गया है। $cue"
        } else {
            "Navigation started to $destinationTitle. $cue"
        }
        speak(startMessage)
    }

    private fun applyGuidance(points: List<Point>, steps: List<NavigationInstructionStep>, isReroute: Boolean) {
        if (isReroute) completedRouteMeters += currentRouteProgressMeters
        else completedRouteMeters = 0.0
        currentRouteProgressMeters = 0.0
        currentRouteLengthMeters = polylineLengthMeters(points)
        _routePoints.value = points
        _navSteps.value = steps
        _currentStepIndex.value = 0
        resetAnnouncementGates()
        if (steps.isNotEmpty()) {
            _currentInstruction.value = steps.getOrNull(1)?.instruction ?: steps.first().instruction
            val nextStep = steps.getOrNull(1) ?: steps.first()
            _currentManeuver.value = normalizedManeuver(nextStep.maneuver, nextStep.modifier)
            _distanceToNextManeuverMeters.value = steps.first().distanceMeters.toInt().coerceAtLeast(0)
        } else {
            _currentInstruction.value = "Follow the road route displayed on the map"
            _currentManeuver.value = "STRAIGHT"
            _distanceToNextManeuverMeters.value = 0
        }
        publishDistanceProgress()
    }

    /** Called for every valid live GPS fix. Route chainage, not straight-line odometer deltas, drives progress. */
    fun onLocationUpdate(currentLat: Double, currentLng: Double) {
        if (!_isNavigating.value) return

        val metersToDestination = haversineMeters(currentLat, currentLng, destinationLat, destinationLng)
        if (metersToDestination <= 25.0) {
            _currentInstruction.value = "You have arrived at your destination"
            _currentManeuver.value = "ARRIVE"
            _distanceToNextManeuverMeters.value = 0
            currentRouteProgressMeters = currentRouteLengthMeters
            publishDistanceProgress()
            speak(maneuverAnnouncement("arrive", ""), TextToSpeech.QUEUE_ADD)
            // Do not call stopNavigation() here: it stops TTS and would cut off
            // the arrival announcement that was just queued.
            _isNavigating.value = false
            isRerouting = false
            return
        }

        val route = _routePoints.value
        val projection = projectOntoPolylineMeters(currentLat, currentLng, route)
        if (projection != null && projection.distanceFromRouteMeters <= OFF_ROUTE_THRESHOLD_METERS) {
            currentRouteProgressMeters = maxOf(currentRouteProgressMeters, projection.distanceAlongMeters)
            publishDistanceProgress()
        }

        val now = System.currentTimeMillis()
        if (route.size >= 2 && projection != null &&
            projection.distanceFromRouteMeters > OFF_ROUTE_THRESHOLD_METERS &&
            !isRerouting && now - lastRerouteTimestampMs >= REROUTE_COOLDOWN_MS
        ) {
            isRerouting = true
            lastRerouteTimestampMs = now
            fetchGuidance(
                currentLat,
                currentLng,
                destinationLat,
                destinationLng,
                currentDestTitle,
                isReroute = true,
                rideId = activeRideId
            )
            return
        }

        updateManeuverGuidance()
    }

    private fun updateManeuverGuidance() {
        val steps = _navSteps.value
        if (steps.isEmpty()) return

        var cumulativeMeters = 0.0
        var segmentIndex = steps.lastIndex
        var segmentStartMeters = 0.0
        for (index in steps.indices) {
            val segmentEnd = cumulativeMeters + steps[index].distanceMeters.coerceAtLeast(0.0)
            if (currentRouteProgressMeters < segmentEnd || index == steps.lastIndex) {
                segmentIndex = index
                segmentStartMeters = cumulativeMeters
                break
            }
            cumulativeMeters = segmentEnd
        }

        val previousIndex = _currentStepIndex.value
        if (segmentIndex > previousIndex) {
            val crossedManeuver = steps.getOrNull(segmentIndex)
            if (crossedManeuver != null && !announcedTurn) {
                speak(maneuverAnnouncement(crossedManeuver.maneuver, crossedManeuver.modifier))
            }
            _currentStepIndex.value = segmentIndex
            resetAnnouncementGates()
        }

        val activeSegment = steps[segmentIndex]
        val nextManeuver = steps.getOrNull(segmentIndex + 1)
        if (nextManeuver == null) {
            _currentInstruction.value = activeSegment.instruction
            _currentManeuver.value = normalizedManeuver(activeSegment.maneuver, activeSegment.modifier)
            _distanceToNextManeuverMeters.value = 0
            return
        }

        val segmentTravelled = (currentRouteProgressMeters - segmentStartMeters).coerceAtLeast(0.0)
        val remaining = (activeSegment.distanceMeters - segmentTravelled).toInt().coerceAtLeast(0)
        _currentInstruction.value = nextManeuver.instruction
        _currentManeuver.value = normalizedManeuver(nextManeuver.maneuver, nextManeuver.modifier)
        _distanceToNextManeuverMeters.value = remaining

        // When a GPS fix skips over one or more thresholds, announce only the closest
        // remaining cue and mark earlier thresholds so a stale alert is not spoken late.
        val dueThreshold = when {
            remaining <= 100 && !announced100m -> {
                announced300m = true; announced200m = true; announced100m = true; 100
            }
            remaining <= 200 && !announced200m -> {
                announced300m = true; announced200m = true; 200
            }
            remaining <= 300 && !announced300m -> {
                announced300m = true; 300
            }
            else -> null
        }
        if (dueThreshold != null) {
            speak(
                maneuverAnnouncement(nextManeuver.maneuver, nextManeuver.modifier, dueThreshold),
                TextToSpeech.QUEUE_ADD
            )
        }

        if (remaining <= TURN_NOW_THRESHOLD_METERS && !announcedTurn) {
            // Keep the active segment index until GPS actually crosses the maneuver.
            // Advancing early would reset the 300/200/100m gates and repeat alerts.
            announcedTurn = true
            speak(
                maneuverAnnouncement(nextManeuver.maneuver, nextManeuver.modifier),
                TextToSpeech.QUEUE_ADD
            )
        }
    }

    private fun publishDistanceProgress() {
        val travelled = completedRouteMeters + currentRouteProgressMeters
        val remaining = (currentRouteLengthMeters - currentRouteProgressMeters).coerceAtLeast(0.0)
        _travelledDistanceMeters.value = travelled.toInt().coerceAtLeast(0)
        _remainingDistanceMeters.value = remaining.toInt().coerceAtLeast(0)
    }

    private fun resetAnnouncementGates() {
        announced300m = false
        announced200m = false
        announced100m = false
        announcedTurn = false
    }

    fun stopNavigation() {
        _isNavigating.value = false
        isRerouting = false
        activeRideId = null
        synchronized(pendingSpeech) { pendingSpeech.clear() }
        tts?.stop()
    }
}
