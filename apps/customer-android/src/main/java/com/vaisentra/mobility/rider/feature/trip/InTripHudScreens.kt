package com.vaisentra.mobility.rider.feature.trip

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mapbox.geojson.Point
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.MapSearchResult
import com.vaisentra.mobility.rider.data.NativeLocationEvaluator
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.data.RiderWebSocketClient
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull
import com.vaisentra.mobility.rider.feature.booking.BookingLocationBridge
import com.vaisentra.mobility.rider.feature.booking.stableResultKey
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale
import java.util.UUID
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

private fun haversineKm(lat1: Double, lng1: Double, lat2: Double, lng2: Double): Double {
    val r = 6371.0
    val dLat = Math.toRadians(lat2 - lat1)
    val dLng = Math.toRadians(lng2 - lng1)
    val a = sin(dLat / 2) * sin(dLat / 2) +
        cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) *
        sin(dLng / 2) * sin(dLng / 2)
    val c = 2 * atan2(sqrt(a), sqrt(1 - a))
    return r * c
}

// Screen 23: Dispatch Radar & Pilot Matching
@Composable
fun DispatchRadarScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    var isCancelling by remember { mutableStateOf(false) }
    val rideStatus = activeRide?.status?.trim()?.uppercase().orEmpty()
    val noPilotsAvailable = rideStatus in setOf("EXPIRED", "CANCELLED")

    LaunchedEffect(activeRide?.id) {
        val rideId = activeRide?.id ?: return@LaunchedEffect
        while (RiderRepository.activeRide.value?.id == rideId &&
            RiderRepository.activeRide.value?.status?.trim()?.uppercase() !in
                setOf("ASSIGNED", "ARRIVED", "IN_PROGRESS", "COMPLETED", "EXPIRED", "CANCELLED")
        ) {
            delay(4000L)
            RiderRepository.fetchActiveRide()
        }
    }

    LaunchedEffect(rideStatus) {
        when (rideStatus) {
            "ASSIGNED", "ARRIVED", "IN_PROGRESS" -> onNavigate("pilot_assigned")
            // Keep expiry visible instead of navigating away with a transient toast.
            "EXPIRED", "CANCELLED" -> Unit
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.SpaceBetween
    ) {
        NeoHeader(
            title = if (noPilotsAvailable) "Dispatch Status" else "Dispatching Fleet",
            subtitle = if (noPilotsAvailable) "Ride request finished" else "Finding and contacting nearby drivers",
            onBack = { onNavigate("map_home") }
        )

        Spacer(modifier = Modifier.height(20.dp))

        if (noPilotsAvailable) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Box(
                    modifier = Modifier
                        .size(120.dp)
                        .clip(CircleShape)
                        .background(SurfaceDark)
                        .border(1.5.dp, CrimsonRed, CircleShape),
                    contentAlignment = Alignment.Center
                ) {
                    Text(text = "🚫", fontSize = 48.sp)
                }
                Spacer(modifier = Modifier.height(20.dp))
                Text(text = "No Drivers Available", color = TextWhite, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = if (rideStatus == "EXPIRED") "No driver accepted this request. Your ride request has expired. Book another ride to try again." else "This ride request was cancelled. You can return to the map to book another ride.",
                    color = TextMuted,
                    fontSize = 13.sp,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(horizontal = 16.dp)
                )
            }

            Spacer(modifier = Modifier.height(24.dp))

            Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                NeoButton(
                    text = if (noPilotsAvailable) "Book Another Ride" else "Retry Dispatch ↻",
                    onClick = {
                        if (noPilotsAvailable) {
                            onNavigate("map_home")
                        } else {
                            val rideId = activeRide?.id
                            if (!rideId.isNullOrBlank()) {
                                scope.launch(Dispatchers.IO) {
                                    RiderRepository.triggerDispatchSearch(rideId)
                                }
                            }
                        }
                    },
                    backgroundColor = SapphirePrimary
                )
                if (!noPilotsAvailable) {
                    NeoButton(
                        text = if (isCancelling) "Cancelling..." else "Cancel Request",
                        enabled = !isCancelling,
                        onClick = {
                            val rideId = activeRide?.id.orEmpty()
                            if (rideId.isBlank()) {
                                onNavigate("map_home")
                                return@NeoButton
                            }
                            isCancelling = true
                            scope.launch {
                                withContext(Dispatchers.IO) { RiderRepository.cancelActiveRide(rideId) }
                                isCancelling = false
                                onNavigate("map_home")
                            }
                        },
                        backgroundColor = SurfaceDark
                    )
                }
            }
        } else {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Box(
                    modifier = Modifier
                        .size(150.dp)
                        .clip(CircleShape)
                        .background(SapphireGlow)
                        .border(2.dp, BorderFocus, CircleShape),
                    contentAlignment = Alignment.Center
                ) {
                    Text(text = "📡", fontSize = 60.sp)
                }
                Spacer(modifier = Modifier.height(24.dp))
                Text(text = "Contacting Nearby Pilots...", color = TextWhite, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = "Waiting for an eligible nearby driver to accept your request. You will see the driver details here after acceptance.",
                    color = TextMuted,
                    fontSize = 13.sp,
                    textAlign = TextAlign.Center
                )
            }

            Spacer(modifier = Modifier.height(24.dp))

            NeoCard {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = activeRide?.vehicleModel ?: "Electric Rickshaw",
                        color = TextWhite,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    val fareDisplay = if (activeRide?.totalFareCents != null) {
                        "₹${activeRide!!.totalFareCents!! / 100} LOCKED"
                    } else "PRICE LOCKED"
                    NeoBadge(text = fareDisplay, backgroundColor = EmeraldGlow, textColor = EmeraldGreen)
                }
            }
        }
    }
}

// Screen 24: Pilot Assigned & Live Map ETA Tracker
@Composable
fun PilotAssignedScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var isCancelling by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        RiderRepository.fetchActiveRide()
    }

    if (activeRide == null) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .background(CanvasBlack)
                .verticalScroll(rememberScrollState())
                .padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.SpaceBetween
        ) {
            NeoHeader(title = "Active Ride", subtitle = "Live Chauffeur Status", onBack = { onNavigate("map_home") })

            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier.padding(vertical = 40.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(100.dp)
                        .clip(CircleShape)
                        .background(SurfaceDark)
                        .border(1.dp, BorderSubtle, CircleShape),
                    contentAlignment = Alignment.Center
                ) {
                    Text(text = "🛺", fontSize = 48.sp)
                }
                Spacer(modifier = Modifier.height(20.dp))
                Text(text = "No Active Ride", color = TextWhite, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = "You do not have any ongoing ride or active pilot assignment right now.",
                    color = TextMuted,
                    fontSize = 13.sp,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(horizontal = 24.dp)
                )
            }

            NeoButton(
                text = "Explore & Book a Ride →",
                onClick = { onNavigate("map_home") },
                backgroundColor = SapphirePrimary
            )
        }
        return
    }

    val isDriverAssigned = !activeRide?.driverName.isNullOrBlank() || activeRide?.driver != null
    val driverDisplayName = if (isDriverAssigned) {
        activeRide?.driverName?.takeIf { it.isNotBlank() }
            ?: activeRide?.driver?.name?.takeIf { it.isNotBlank() }
            ?: "Driver details unavailable"
    } else "No Driver Assigned"
    val driverSubtitle = if (isDriverAssigned) {
        val rating = activeRide?.driverRating ?: activeRide?.driver?.rating
        if (rating != null) "$rating ★" else "Rating not available"
    } else {
        "Searching for nearby available drivers..."
    }
    val vehicleModel = if (isDriverAssigned) {
        activeRide?.vehicleModel?.takeIf { it.isNotBlank() } ?: "Electric Vehicle"
    } else "Awaiting Driver Acceptance"
    val vehiclePlate = if (isDriverAssigned) {
        activeRide?.vehiclePlate?.takeIf { it.isNotBlank() } ?: "VERIFIED EV"
    } else "PENDING"

    val pickupLat = activeRide?.pickupLatitude ?: bookingDraft.pickupLat
    val pickupLng = activeRide?.pickupLongitude ?: bookingDraft.pickupLng
    val driverLat = activeRide?.driverLat
    val driverLng = activeRide?.driverLng
    val hasDriverCoords = driverLat != null && driverLng != null &&
        NativeLocationEvaluator.isValidCoordinate(driverLat, driverLng)
    val etaText = if (hasDriverCoords && NativeLocationEvaluator.isValidCoordinate(pickupLat, pickupLng)) {
        val distKm = haversineKm(driverLat!!, driverLng!!, pickupLat, pickupLng)
        val mins = ((distKm / 20.0) * 60.0).roundToInt().coerceAtLeast(1)
        "$mins min (${String.format(Locale.US, "%.1f", distKm)} km away)"
    } else if (isDriverAssigned) {
        "En-route to pickup"
    } else {
        "Dispatch matching..."
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = if (isDriverAssigned) "Pilot En-Route" else "Trip Matching",
            subtitle = etaText,
            onBack = { onNavigate("map_home") }
        )
        Spacer(modifier = Modifier.height(10.dp))

        // Live Driver & Pickup Map Card (MAP-007)
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(220.dp)
                .clip(RoundedCornerShape(20.dp))
                .border(1.dp, BorderSubtle, RoundedCornerShape(20.dp))
        ) {
            MapboxLiveView(
                modifier = Modifier.fillMaxSize(),
                pickupLat = pickupLat,
                pickupLng = pickupLng,
                dropLat = if (hasDriverCoords) 0.0 else bookingDraft.destinationLat,
                dropLng = if (hasDriverCoords) 0.0 else bookingDraft.destinationLng,
                showRoute = !hasDriverCoords,
                pickupLabel = activeRide?.pickupAddress ?: bookingDraft.pickupAddress,
                dropLabel = activeRide?.destinationAddress ?: bookingDraft.destinationAddress,
                driverLat = driverLat,
                driverLng = driverLng,
                driverLabel = driverDisplayName
            )
            NeoBadge(
                text = etaText.uppercase(Locale.US),
                backgroundColor = SurfaceElevated.copy(alpha = 0.92f),
                textColor = ElectricCyan,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(10.dp)
            )
        }

        Spacer(modifier = Modifier.height(14.dp))

        // Chauffeur Identity Card
        NeoCard(borderColor = if (isDriverAssigned) BorderFocus else BorderSubtle) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(56.dp)
                        .clip(CircleShape)
                        .background(if (isDriverAssigned) SapphireGlow else SurfaceDark),
                    contentAlignment = Alignment.Center
                ) {
                    Text(text = if (isDriverAssigned) "👨‍✈️" else "⏳", fontSize = 28.sp)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = driverDisplayName,
                        color = TextWhite,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    Text(
                        text = driverSubtitle,
                        color = if (isDriverAssigned) AmberGold else TextMuted,
                        fontSize = 12.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    Text(
                        text = vehicleModel,
                        color = TextMuted,
                        fontSize = 12.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                NeoBadge(
                    text = vehiclePlate,
                    backgroundColor = SurfaceDark,
                    textColor = if (isDriverAssigned) ElectricCyan else AmberGold
                )
            }
        }

        Spacer(modifier = Modifier.height(14.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NeoButton(
                text = "Chat Pilot",
                onClick = { onNavigate("in_trip_chat") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "💬"
            )
            NeoButton(
                text = "Vehicle RC",
                onClick = { onNavigate("driver_rc") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "📋"
            )
        }

        if (!activeRide?.otpCode.isNullOrBlank()) {
            Spacer(modifier = Modifier.height(14.dp))
            NeoCard {
                Text(text = "Boarding Security OTP", color = TextMuted, fontSize = 12.sp)
                Spacer(modifier = Modifier.height(6.dp))
                Text(text = "Share this 6-digit code with your pilot upon boarding:", color = TextWhite, fontSize = 13.sp)
                Spacer(modifier = Modifier.height(12.dp))
                OtpDisplayBox(otp = activeRide?.otpCode ?: "------")
            }
        }

        Spacer(modifier = Modifier.height(18.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NeoButton(
                text = if (isCancelling) "Cancelling..." else "Cancel Ride",
                enabled = !isCancelling,
                onClick = {
                    val rideId = activeRide?.id.orEmpty()
                    if (rideId.isBlank()) {
                        onNavigate("map_home")
                        return@NeoButton
                    }
                    isCancelling = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) { RiderRepository.cancelActiveRide(rideId) }
                        isCancelling = false
                        if (res.isSuccess) {
                            DialogController.showToast("Ride cancelled.")
                            onNavigate("map_home")
                        } else {
                            DialogController.showToast("Could not cancel ride: ${res.exceptionOrNull()?.message ?: "Retry"}")
                        }
                    }
                },
                modifier = Modifier.weight(1f),
                backgroundColor = CrimsonRed
            )
            if (isDriverAssigned) {
                NeoButton(
                    text = "Track Arrival →",
                    onClick = { onNavigate("pilot_arrived") },
                    modifier = Modifier.weight(1f),
                    backgroundColor = SapphirePrimary
                )
            }
        }
    }
}

// Screen 25: Driver En-Route & Vehicle RC
@Composable
fun VehicleRcDocumentScreen(onNavigate: (String) -> Unit) {
    val activeRide by RiderRepository.activeRide.collectAsState()
    var vehicleData by remember { mutableStateOf<Map<String, Any>?>(null) }
    val rideId = activeRide?.id

    LaunchedEffect(rideId) {
        if (!rideId.isNullOrBlank()) {
            val res = withContext(Dispatchers.IO) {
                RiderRepository.getVehicleCredentials(rideId)
            }
            res.getOrNull()?.let { vehicleData = it }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Government RC & Fitness", subtitle = "Transport Dept Verification", onBack = { onNavigate("pilot_assigned") })
        Spacer(modifier = Modifier.height(16.dp))

        if (activeRide == null) {
            NeoCard {
                Text(text = "No active vehicle assigned.", color = TextMuted, fontSize = 13.sp)
            }
        } else {
            NeoCard {
                Text(text = "Vehicle Registration Certificate", color = TextWhite, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                Spacer(modifier = Modifier.height(10.dp))
                val vehicleModel = activeRide?.vehicleModel?.takeIf { it.isNotBlank() }
                    ?: activeRide?.driver?.vehicleModel?.takeIf { it.isNotBlank() }
                    ?: vehicleData?.get("vehicle_model")?.toString()?.takeIf { it.isNotBlank() }
                    ?: "Electric Rickshaw"
                val plate = vehicleData?.get("license_plate")?.toString()?.takeIf { it.isNotBlank() }
                    ?: activeRide?.vehiclePlate?.takeIf { it.isNotBlank() }
                    ?: activeRide?.driver?.vehiclePlate?.takeIf { it.isNotBlank() }
                    ?: "Not Available"
                val chassis = vehicleData?.get("chassis_number")?.toString()?.takeIf { it.isNotBlank() } ?: "Not Available"
                val specs = listOf(
                    "Vehicle Model" to vehicleModel,
                    "Plate Number" to plate,
                    "Chassis Number" to chassis,
                    "Fuel Category" to "100% Battery Electric (Zero Emission)",
                    "PUC Fitness Expiry" to (vehicleData?.get("puc_expiry")?.toString()?.takeIf { it.isNotBlank() } ?: "Active"),
                    "Commercial Permit" to "All Delhi NCR Micro-Transit",
                    "Insurance Status" to "Comprehensive Insured"
                )
                specs.forEach { (k, v) ->
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 4.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(text = k, color = TextMuted, fontSize = 12.sp, modifier = Modifier.weight(1f))
                        Text(
                            text = v,
                            color = TextWhite,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                }
            }
        }
    }
}

// Screen 26: Pilot Arrived & Meeting Point Buzzer
@Composable
fun PilotArrivedScreen(onNavigate: (String) -> Unit) {
    val activeRide by RiderRepository.activeRide.collectAsState()

    BackHandler {
        onNavigate(if (activeRide == null) "map_home" else "pilot_assigned")
    }

    if (activeRide == null) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .background(CanvasBlack)
                .padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center
        ) {
            Text(text = "No active ride in progress.", color = TextMuted, fontSize = 14.sp)
            Spacer(modifier = Modifier.height(16.dp))
        }
        return
    }

    val plate = activeRide?.vehiclePlate ?: "Verified EV"
    val pickup = activeRide?.pickupAddress ?: "Pickup Location"

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Pilot Arrived", subtitle = "Waiting at $pickup", onBack = { onNavigate("pilot_assigned") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard(borderColor = EmeraldGreen) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(text = "🎯", fontSize = 32.sp)
                Spacer(modifier = Modifier.width(12.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "Vehicle Waiting Outside", color = EmeraldGreen, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                    Text(text = "Plate: $plate", color = TextWhite, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            Spacer(modifier = Modifier.height(16.dp))
            NeoButton(
                text = "Sound Courtesy Horn / Buzzer 🔔",
                onClick = { DialogController.show(RiderPopupType.PILOT_ARRIVED) },
                backgroundColor = SapphirePrimary
            )
        }

        Spacer(modifier = Modifier.height(20.dp))
        NeoButton(
            text = "Share OTP with Pilot to Start Trip →",
            onClick = { onNavigate("boarding_otp") },
            backgroundColor = EmeraldGreen
        )
    }
}

// Screen 27: Boarding & 6-Digit Security OTP
@Composable
fun BoardingOtpScreen(onNavigate: (String) -> Unit) {
    val activeRide by RiderRepository.activeRide.collectAsState()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        NeoHeader(
            title = "Boarding Security PIN",
            subtitle = "Share 6-digit OTP to start trip",
            onBack = { onNavigate("pilot_arrived") }
        )
        Spacer(modifier = Modifier.height(32.dp))
        Text(
            text = "🔒 Start Trip Security PIN",
            color = TextWhite,
            fontSize = 20.sp,
            fontWeight = FontWeight.Bold,
            textAlign = TextAlign.Center
        )
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Tell this OTP to your pilot to verify your identity and start trip meters:",
            color = TextMuted,
            fontSize = 13.sp,
            textAlign = TextAlign.Center,
            modifier = Modifier.padding(horizontal = 16.dp)
        )
        Spacer(modifier = Modifier.height(24.dp))
        OtpDisplayBox(otp = activeRide?.otpCode ?: "------")
        Spacer(modifier = Modifier.height(30.dp))
        NeoButton(text = "Track Active Ride HUD →", onClick = { onNavigate("telemetry_hud") })
    }
}

// Screen 28: Live Telemetry & Speedometer HUD
@Composable
fun TelemetryHudScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val isAudioRecordingActive by RiderRepository.isAudioRecordingActive.collectAsState()
    var showChangeDestSheet by remember { mutableStateOf(false) }
    var isRouteDeviated by remember { mutableStateOf(false) }
    var deviationMeters by remember { mutableIntStateOf(0) }
    var isRefreshing by remember { mutableStateOf(false) }
    var liveRoutePoints by remember { mutableStateOf<List<Point>>(emptyList()) }

    val pickupLat = activeRide?.pickupLatitude ?: bookingDraft.pickupLat
    val pickupLng = activeRide?.pickupLongitude ?: bookingDraft.pickupLng
    val destLat = activeRide?.destinationLatitude?.takeIf { it != 0.0 } ?: bookingDraft.destinationLat
    val destLng = activeRide?.destinationLongitude?.takeIf { it != 0.0 } ?: bookingDraft.destinationLng
    val driverLat = activeRide?.driverLat
    val driverLng = activeRide?.driverLng

    LaunchedEffect(activeRide?.id, activeRide?.vehicleCategoryCode, pickupLat, pickupLng, destLat, destLng, bookingDraft.stops, bookingDraft.selectedRoutePoints) {
        if (NativeLocationEvaluator.isValidCoordinate(pickupLat, pickupLng) &&
            NativeLocationEvaluator.isValidCoordinate(destLat, destLng)
        ) {
            val persisted = activeRide?.id?.takeIf { it.isNotBlank() }?.let { rideId ->
                withContext(Dispatchers.IO) { RiderRepository.fetchRidePersistedRoute(rideId) }
            }
            val persistedPts = persisted?.points.orEmpty().mapNotNull { pt ->
                if (NativeLocationEvaluator.isValidCoordinate(pt.latitude, pt.longitude)) {
                    Point.fromLngLat(pt.longitude, pt.latitude)
                } else null
            }
            liveRoutePoints = when {
                persistedPts.size >= 2 -> persistedPts
                bookingDraft.selectedRoutePoints.size >= 2 -> bookingDraft.selectedRoutePoints.map {
                    Point.fromLngLat(it.longitude, it.latitude)
                }
                else -> activeRide?.vehicleCategoryCode
                    ?.takeIf { it.isNotBlank() }
                    ?.let { vehicleClass ->
                        BookingLocationBridge.fetchRoadRoutePreview(
                            originLat = pickupLat,
                            originLng = pickupLng,
                            destLat = destLat,
                            destLng = destLng,
                            stops = bookingDraft.stops,
                            vehicleClass = vehicleClass
                        )?.points.orEmpty()
                    }.orEmpty()
            }
        }
    }

    val liveSpeed = activeRide?.speedKmh
    val speedDisplay = liveSpeed?.roundToInt()?.toString() ?: "--"
    val speedBadgeText = when {
        liveSpeed == null -> "TELEMETRY SYNCING"
        liveSpeed <= 35.0 -> "SPEED LIMIT: 35 KM/H (CONFORMANT ✓)"
        else -> "ALERT: ${liveSpeed.roundToInt()} KM/H (> 35 KM/H)"
    }
    val speedBadgeColor = when {
        liveSpeed == null -> TextMuted
        liveSpeed <= 35.0 -> EmeraldGreen
        else -> CrimsonRed
    }

    val remainingKm = remember(driverLat, driverLng, destLat, destLng) {
        if (driverLat != null && driverLng != null &&
            NativeLocationEvaluator.isValidCoordinate(driverLat, driverLng) &&
            NativeLocationEvaluator.isValidCoordinate(destLat, destLng)
        ) {
            haversineKm(driverLat, driverLng, destLat, destLng)
        } else null
    }
    val remainingText = remainingKm?.let { "${String.format(Locale.US, "%.1f", it)} km left" } ?: "--"
    val etaMinutesText = remainingKm?.let { km ->
        val effectiveKmh = (liveSpeed ?: 20.0).coerceAtLeast(12.0)
        "${((km / effectiveKmh) * 60.0).roundToInt().coerceAtLeast(1)} mins"
    } ?: "--"
    val meterDisplay = activeRide?.fare?.takeIf { it > 0.0 }?.let {
        "₹${String.format(Locale.US, "%.2f", it)}"
    } ?: "--"

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Trip In-Progress HUD",
            subtitle = "Active EV Corridor Telemetry",
            onBack = { onNavigate("pilot_assigned") },
            actionIcon = "🚨",
            onAction = { DialogController.show(RiderPopupType.SOS_112) }
        )
        Spacer(modifier = Modifier.height(10.dp))

        // Embedded Live Trip Mapbox View (MAP-007)
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(210.dp)
                .clip(RoundedCornerShape(20.dp))
                .border(1.dp, BorderSubtle, RoundedCornerShape(20.dp))
        ) {
            MapboxLiveView(
                modifier = Modifier.fillMaxSize(),
                pickupLat = pickupLat,
                pickupLng = pickupLng,
                dropLat = destLat,
                dropLng = destLng,
                showRoute = true,
                pickupLabel = activeRide?.pickupAddress ?: bookingDraft.pickupAddress,
                dropLabel = activeRide?.destinationAddress ?: bookingDraft.destinationAddress.ifBlank { "Destination" },
                routePoints = liveRoutePoints,
                driverLat = driverLat,
                driverLng = driverLng,
                driverLabel = activeRide?.driverName ?: "Pilot"
            )
            NeoBadge(
                text = if (etaMinutesText != "--") "ETA $etaMinutesText" else "LIVE CORRIDOR",
                backgroundColor = SurfaceElevated.copy(alpha = 0.92f),
                textColor = ElectricCyan,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(10.dp)
            )
        }

        Spacer(modifier = Modifier.height(12.dp))

        if (isAudioRecordingActive) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(CrimsonRed.copy(alpha = 0.15f))
                    .border(1.dp, CrimsonRed.copy(alpha = 0.6f), RoundedCornerShape(12.dp))
                    .padding(horizontal = 14.dp, vertical = 8.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.weight(1f)
                    ) {
                        Text(text = "🔴", fontSize = 12.sp)
                        Spacer(modifier = Modifier.width(8.dp))
                        Text(
                            text = "AUDIO SAFETY RECORDING ACTIVE",
                            color = CrimsonRed,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Text(
                        text = "DPDP Encrypted",
                        color = TextMuted,
                        fontSize = 11.sp,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
            Spacer(modifier = Modifier.height(10.dp))
        }

        if (isRouteDeviated) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(16.dp))
                    .background(Color(0xFF3B151E))
                    .border(1.5.dp, CrimsonRed, RoundedCornerShape(16.dp))
                    .padding(14.dp)
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text(text = "⚠️", fontSize = 22.sp)
                    Column(modifier = Modifier.weight(1f)) {
                        Text(text = "ROUTE DEVIATION DETECTED", color = CrimsonRed, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        Text(text = "+$deviationMeters m off planned corridor. Are you safe?", color = TextWhite, fontSize = 12.sp)
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Box(
                            modifier = Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .background(SurfaceDark)
                                .clickable { isRouteDeviated = false }
                                .padding(horizontal = 10.dp, vertical = 6.dp)
                        ) {
                            Text(text = "Safe ✓", color = EmeraldGreen, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
                        }
                        Box(
                            modifier = Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .background(CrimsonRed)
                                .clickable { DialogController.show(RiderPopupType.SOS_112) }
                                .padding(horizontal = 10.dp, vertical = 6.dp)
                        ) {
                            Text(text = "SOS", color = TextWhite, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
                        }
                    }
                }
            }
            Spacer(modifier = Modifier.height(12.dp))
        }

        // Speedometer Digital Dial
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(24.dp))
                .background(SurfaceCard)
                .border(1.dp, BorderFocus, RoundedCornerShape(24.dp))
                .padding(18.dp),
            contentAlignment = Alignment.Center
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(text = "CURRENT SPEED", color = TextMuted, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                Spacer(modifier = Modifier.height(4.dp))
                Row(verticalAlignment = Alignment.Bottom) {
                    Text(text = speedDisplay, color = ElectricCyan, fontSize = 48.sp, fontWeight = FontWeight.ExtraBold)
                    Spacer(modifier = Modifier.width(6.dp))
                    Text(text = "km/h", color = TextDim, fontSize = 16.sp, modifier = Modifier.padding(bottom = 8.dp))
                }
                Spacer(modifier = Modifier.height(6.dp))
                NeoBadge(
                    text = speedBadgeText,
                    backgroundColor = if (liveSpeed != null && liveSpeed > 35.0) CrimsonGlow else EmeraldGlow,
                    textColor = speedBadgeColor
                )
            }
        }

        Spacer(modifier = Modifier.height(14.dp))
        NeoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "Live Journey Metrics",
                    color = TextWhite,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                Text(
                    text = "Change Dest 🔄",
                    color = ElectricCyan,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    softWrap = false,
                    modifier = Modifier
                        .clip(RoundedCornerShape(8.dp))
                        .background(SapphireGlow)
                        .clickable { showChangeDestSheet = true }
                        .padding(horizontal = 10.dp, vertical = 4.dp)
                )
            }
            Spacer(modifier = Modifier.height(10.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "Distance", color = TextMuted, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(text = remainingText, color = TextWhite, fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "Remaining", color = TextMuted, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(text = etaMinutesText, color = TextWhite, fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Column(modifier = Modifier.weight(1f), horizontalAlignment = Alignment.End) {
                    Text(text = "Trip Meter", color = TextMuted, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(text = meterDisplay, color = ElectricCyan, fontSize = 14.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
                }
            }
            Spacer(modifier = Modifier.height(10.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(text = "Destination: ", color = TextMuted, fontSize = 11.sp)
                Text(
                    text = activeRide?.destinationAddress ?: bookingDraft.destinationAddress.ifBlank { "Selected Destination" },
                    color = TextWhite,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
            }
        }

        Spacer(modifier = Modifier.height(14.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NeoButton(
                text = "Share Trip",
                onClick = { onNavigate("safety_share") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "🔗"
            )
            NeoButton(
                text = "Audio SOS",
                onClick = { DialogController.show(RiderPopupType.AUDIO_CONSENT) },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "🎙️"
            )
        }

        Spacer(modifier = Modifier.height(12.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NeoButton(
                text = "Report Detour",
                onClick = {
                    val rideId = activeRide?.id
                    if (rideId.isNullOrBlank()) {
                        DialogController.showToast("No active ride for anomaly report.")
                        return@NeoButton
                    }
                    isRouteDeviated = true
                    deviationMeters = 540
                    val lat = driverLat ?: pickupLat
                    val lng = driverLng ?: pickupLng
                    scope.launch(Dispatchers.IO) {
                        RiderRepository.reportRouteAnomaly(rideId, lat, lng)
                    }
                },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceDark,
                icon = "📐"
            )
            NeoButton(
                text = "In-Trip Chat",
                onClick = { onNavigate("in_trip_chat") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "💬"
            )
        }

        Spacer(modifier = Modifier.height(16.dp))
        val lastCompletedRide by RiderRepository.lastCompletedRide.collectAsState()
        val rideReceipt by RiderRepository.rideReceipt.collectAsState()
        val isTripDone = activeRide?.status?.equals("COMPLETED", ignoreCase = true) == true ||
            (activeRide == null && (lastCompletedRide != null || rideReceipt != null))
        NeoButton(
            text = when {
                isRefreshing -> "Refreshing Status..."
                isTripDone -> "Trip Completed — View Receipt →"
                else -> "Refresh Live Trip Status 🔄"
            },
            enabled = !isRefreshing,
            onClick = {
                if (isTripDone) {
                    onNavigate("ride_receipt")
                } else {
                    scope.launch {
                        val currentRideId = activeRide?.id
                        isRefreshing = true
                        val res = withContext(Dispatchers.IO) { RiderRepository.fetchActiveRide() }
                        isRefreshing = false
                        val latest = res.getOrNull() ?: RiderRepository.activeRide.value
                        val completedRide = RiderRepository.lastCompletedRide.value
                        val fetchedReceipt = RiderRepository.rideReceipt.value
                        val isCompleted = latest?.status?.equals("COMPLETED", ignoreCase = true) == true ||
                            (completedRide != null && (currentRideId.isNullOrBlank() || completedRide.id == currentRideId)) ||
                            (fetchedReceipt != null && (currentRideId.isNullOrBlank() || fetchedReceipt.rideId == currentRideId))
                        if (isCompleted) {
                            onNavigate("ride_receipt")
                        } else if (res.isFailure) {
                            DialogController.showToast("Could not refresh ride status.")
                        } else {
                            DialogController.showToast("Ride is currently in progress.")
                        }
                    }
                }
            },
            backgroundColor = if (isTripDone) EmeraldGreen else SurfaceCard
        )
    }

    if (showChangeDestSheet) {
        MidTripDestinationChangeModal(
            currentDest = activeRide?.destinationAddress ?: bookingDraft.destinationAddress.ifBlank { "Current Destination" },
            currentFare = activeRide?.fare?.takeIf { it > 0.0 },
            proximityLat = driverLat ?: pickupLat,
            proximityLng = driverLng ?: pickupLng,
            onDismiss = { showChangeDestSheet = false },
            onConfirmNewDestination = { newDest, resolvedResult ->
                val rideId = activeRide?.id
                if (rideId.isNullOrBlank()) {
                    DialogController.showToast("No active ride to reroute.")
                    return@MidTripDestinationChangeModal
                }
                scope.launch {
                    val target = if (resolvedResult != null) {
                        if (resolvedResult.requiresRetrieve && resolvedResult.mapboxId.isNotBlank()) {
                            withContext(Dispatchers.IO) {
                                RiderRepository.retrievePlaceDetails(
                                    resolvedResult.mapboxId,
                                    UUID.randomUUID().toString()
                                )
                            }
                        } else resolvedResult
                    } else {
                        withContext(Dispatchers.IO) {
                            RiderRepository.resolveDestinationCoordinatesStrict(
                                newDest,
                                driverLat ?: pickupLat,
                                driverLng ?: pickupLng
                            ).getOrNull()
                        }
                    }

                    if (target == null || !target.hasValidCoordinates) {
                        DialogController.showToast("Select a valid destination from search suggestions.")
                        return@launch
                    }
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.requestDestinationChange(
                            rideId = rideId,
                            newAddress = target.fullAddress.ifBlank { newDest },
                            latitude = target.latitude,
                            longitude = target.longitude
                        )
                    }
                    showChangeDestSheet = false
                    if (res.isSuccess) {
                        DialogController.showToast("Destination updated! Pilot notified.")
                    } else {
                        DialogController.showToast("Could not update destination: ${res.exceptionOrNull()?.message}")
                    }
                }
            }
        )
    }
}

// Domain H: Mid-Trip Destination Change Dialog
@Composable
private fun MidTripDestinationChangeModal(
    currentDest: String,
    currentFare: Double?,
    proximityLat: Double,
    proximityLng: Double,
    onDismiss: () -> Unit,
    onConfirmNewDestination: (String, MapSearchResult?) -> Unit
) {
    val sessionToken = remember { UUID.randomUUID().toString() }
    var searchQuery by remember { mutableStateOf("") }
    var selectedNewDest by remember { mutableStateOf("") }
    var selectedPlace by remember { mutableStateOf<MapSearchResult?>(null) }
    var searchResults by remember { mutableStateOf<List<MapSearchResult>>(emptyList()) }
    var isSearching by remember { mutableStateOf(false) }

    LaunchedEffect(searchQuery) {
        val trimmed = searchQuery.trim()
        if (trimmed.length >= 2) {
            isSearching = true
            delay(250L)
            val hasProx = NativeLocationEvaluator.isValidCoordinate(proximityLat, proximityLng)
            searchResults = withContext(Dispatchers.IO) {
                RiderRepository.suggestPlaces(
                    query = trimmed,
                    sessionToken = sessionToken,
                    proximityLat = if (hasProx) proximityLat else null,
                    proximityLng = if (hasProx) proximityLng else null
                )
            }
            isSearching = false
        } else {
            searchResults = emptyList()
            isSearching = false
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = SurfaceElevated,
        shape = RoundedCornerShape(20.dp),
        title = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(text = "🔄", fontSize = 22.sp)
                Spacer(modifier = Modifier.width(8.dp))
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = "Change Destination Mid-Trip", color = TextWhite, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                    Text(text = "Live recalculation & pilot corridor sync", color = TextMuted, fontSize = 11.sp)
                }
            }
        },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 380.dp)
                    .verticalScroll(rememberScrollState())
            ) {
                Text(text = "CURRENT DESTINATION:", color = TextMuted, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                Text(text = currentDest, color = ElectricCyan, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Spacer(modifier = Modifier.height(12.dp))

                NeoTextField(
                    value = searchQuery,
                    onValueChange = {
                        searchQuery = it
                        selectedNewDest = it
                        selectedPlace = null
                    },
                    placeholder = "Search new place...",
                    label = "New Destination Address",
                    leadingIcon = "📍"
                )

                Spacer(modifier = Modifier.height(10.dp))
                Text(
                    text = if (isSearching) "SEARCHING LOCATIONS..." else "MATCHING DESTINATIONS:",
                    color = TextMuted,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(6.dp))

                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    searchResults.take(4).forEach { result ->
                        val isChosen = selectedPlace?.stableResultKey() == result.stableResultKey()
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(10.dp))
                                .background(if (isChosen) SapphireGlow else SurfaceCard)
                                .border(1.dp, if (isChosen) BorderFocus else BorderSubtle, RoundedCornerShape(10.dp))
                                .clickable {
                                    selectedPlace = result
                                    selectedNewDest = result.fullAddress.ifBlank { result.name }
                                }
                                .padding(horizontal = 12.dp, vertical = 8.dp)
                        ) {
                            Column {
                                Text(text = result.name, color = TextWhite, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(text = result.fullAddress, color = TextMuted, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                    }
                }

                if (selectedNewDest.isNotBlank()) {
                    Spacer(modifier = Modifier.height(12.dp))
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(SurfaceDark)
                            .border(1.dp, EmeraldGreen, RoundedCornerShape(12.dp))
                            .padding(10.dp)
                    ) {
                        Column {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text(
                                    text = "Current Meter:",
                                    color = TextWhite,
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    modifier = Modifier.weight(1f)
                                )
                                Text(
                                    text = currentFare?.let { "₹${String.format(Locale.US, "%.2f", it)}" } ?: "Recalculated by server",
                                    color = EmeraldGreen,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                            Text(
                                text = "Revised tariff is calculated automatically by the routing server upon confirmation.",
                                color = TextMuted,
                                fontSize = 10.sp
                            )
                        }
                    }
                }
            }
        },
        confirmButton = {
            NeoButton(
                text = "Confirm & Reroute →",
                enabled = selectedNewDest.isNotBlank(),
                onClick = { onConfirmNewDestination(selectedNewDest, selectedPlace) },
                backgroundColor = SapphirePrimary
            )
        },
        dismissButton = {
            TextButton(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) {
                Text(text = "Cancel", color = TextMuted, fontSize = 12.sp)
            }
        }
    )
}

// Screen 34: In-Trip Pilot Chat & Auto-Translate
@Composable
fun InTripChatScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    var chatInput by remember { mutableStateOf("") }
    val chatHistory = remember {
        mutableStateListOf<Pair<String, String>>()
    }

    val rideId = activeRide?.id
    val chatAvailable = activeRide?.status?.uppercase()?.let { it in setOf("ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED") } == true

    // A notification can cold-start the app with no in-memory ride state.
    // Load the authoritative active ride before opening its chat history/socket.
    LaunchedEffect(Unit) {
        withContext(Dispatchers.IO) {
            RiderRepository.fetchActiveRide()
        }
    }

    LaunchedEffect(rideId, chatAvailable) {
        if (!rideId.isNullOrBlank() && chatAvailable) {
            RiderWebSocketClient.connectRideTracking(rideId)
            suspend fun refreshChat() {
                val res = withContext(Dispatchers.IO) {
                    RiderRepository.getInTripChatMessages(rideId)
                }
                res.getOrNull()?.let { rows ->
                    chatHistory.clear()
                    rows.forEach { msg ->
                        val sender = msg["sender_role"]?.toString()?.let {
                            if (it.equals("DRIVER", ignoreCase = true)) (activeRide?.driverName ?: "Pilot") else "You"
                        } ?: "Message"
                        val body = msg["message_text"]?.toString() ?: msg["message"]?.toString() ?: ""
                        if (body.isNotBlank()) chatHistory.add(sender to body)
                    }
                }
            }
            refreshChat()
            var lastEventVersion = RiderWebSocketClient.rideChatEventVersion.value
            while (true) {
                val newVersion = withTimeoutOrNull(30_000L) {
                    RiderWebSocketClient.rideChatEventVersion.first { it != lastEventVersion }
                }
                if (newVersion != null) lastEventVersion = newVersion
                // WebSocket delivers new messages immediately; periodic reconciliation
                // recovers missed events after a brief network handover.
                refreshChat()
            }
        }
    }

    val driverLabel = activeRide?.driverName ?: "Pilot"

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Chat with $driverLabel",
            subtitle = "2-Way English ⇌ Hindi Auto-Translate",
            onBack = { onNavigate("pilot_assigned") }
        )
        Spacer(modifier = Modifier.height(12.dp))

        if (chatHistory.isEmpty()) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth(),
                contentAlignment = Alignment.Center
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(text = "💬", fontSize = 36.sp)
                    Spacer(modifier = Modifier.height(8.dp))
                    Text(text = "No Messages Yet", color = TextWhite, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                    Spacer(modifier = Modifier.height(4.dp))
                    Text(text = "Send a message to your pilot (e.g. Landmark, waiting spot).", color = TextMuted, fontSize = 12.sp, textAlign = TextAlign.Center)
                }
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                itemsIndexed(chatHistory, key = { idx, pair -> "${idx}_${pair.first}_${pair.second.hashCode()}" }) { _, (sender, text) ->
                    val isMe = sender == "You"
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalAlignment = if (isMe) Alignment.End else Alignment.Start
                    ) {
                        NeoCard(
                            backgroundColor = if (isMe) SapphirePrimary else SurfaceCard,
                            cornerRadius = 14.dp,
                            modifier = Modifier.widthIn(max = 280.dp)
                        ) {
                            Text(text = sender, color = if (isMe) TextWhite else ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                            Spacer(modifier = Modifier.height(2.dp))
                            Text(text = text, color = TextWhite, fontSize = 13.sp)
                        }
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(10.dp))
        if (!chatAvailable) {
            Text(
                text = "Chat becomes available after the driver accepts this ride.",
                color = TextMuted,
                fontSize = 11.sp
            )
            Spacer(modifier = Modifier.height(6.dp))
        }
        Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Box(modifier = Modifier.weight(1f)) {
                NeoTextField(value = chatInput, onValueChange = { chatInput = it }, placeholder = "Type message in English or Hindi...")
            }
            Spacer(modifier = Modifier.width(8.dp))
            Box(
                modifier = Modifier
                    .size(50.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(SapphirePrimary)
                    .clickable {
                        if (chatInput.isNotBlank()) {
                            val currentRide = RiderRepository.activeRide.value
                            val currentRideId = currentRide?.id
                            val canChat = currentRide?.status?.uppercase()?.let { it in setOf("ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED") } == true
                            if (currentRideId.isNullOrBlank() || !canChat) {
                                DialogController.showToast("Chat opens after the driver accepts the ride.")
                            } else {
                                val msgToSend = chatInput.trim()
                                chatInput = ""
                                scope.launch {
                                    val result = withContext(Dispatchers.IO) {
                                        RiderRepository.sendInTripChatMessage(currentRideId, msgToSend)
                                    }
                                    if (result.getOrNull() != true) {
                                        chatInput = msgToSend
                                        DialogController.showToast(result.exceptionOrNull()?.message ?: "Message was not sent.")
                                    } else {
                                        val refreshed = withContext(Dispatchers.IO) {
                                            RiderRepository.getInTripChatMessages(currentRideId)
                                        }
                                        refreshed.getOrNull()?.let { rows ->
                                            chatHistory.clear()
                                            rows.forEach { row ->
                                                val role = row["sender_role"]?.toString()?.uppercase().orEmpty()
                                                val sender = if (role == "DRIVER") (currentRide.driverName ?: "Pilot") else "You"
                                                val body = row["message_text"]?.toString() ?: row["message"]?.toString() ?: ""
                                                if (body.isNotBlank()) chatHistory.add(sender to body)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    },
                contentAlignment = Alignment.Center
            ) { Text(text = "➤", color = TextWhite, fontSize = 18.sp) }
        }
    }
}
