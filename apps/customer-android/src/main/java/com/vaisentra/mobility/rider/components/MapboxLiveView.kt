package com.vaisentra.mobility.rider.components

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.GpsFixed
import androidx.compose.material.icons.filled.Layers
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mapbox.common.MapboxOptions
import com.mapbox.geojson.Point
import com.mapbox.maps.CameraOptions
import com.mapbox.maps.EdgeInsets
import com.mapbox.maps.Style
import com.mapbox.maps.coroutine.mapLoadingErrorEvents
import com.mapbox.maps.coroutine.styleLoadedEvents
import com.mapbox.maps.extension.compose.MapEffect
import com.mapbox.maps.extension.compose.MapboxMap
import com.mapbox.maps.extension.compose.animation.viewport.rememberMapViewportState
import com.mapbox.maps.extension.compose.annotation.ViewAnnotation
import com.mapbox.maps.extension.compose.annotation.generated.PolylineAnnotation
import com.mapbox.maps.extension.compose.style.MapStyle
import com.mapbox.maps.viewannotation.geometry
import com.mapbox.maps.viewannotation.viewAnnotationOptions
import com.vaisentra.mobility.rider.data.NativeLocationEvaluator
import com.vaisentra.mobility.rider.data.NearbyVehicleDto
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class MapRouteStop(
    val latitude: Double,
    val longitude: Double,
    val label: String = "Stop"
)

/**
 * Native Android Mapbox SDK (Kotlin + Jetpack Compose) Implementation.
 * Supports real road route polylines, intermediate stops, live driver markers,
 * token readiness resolution, non-blocking bounds fitting, and map-load fallback.
 */
@Composable
fun MapboxLiveView(
    modifier: Modifier = Modifier,
    pickupLat: Double = 0.0,
    pickupLng: Double = 0.0,
    dropLat: Double = 0.0,
    dropLng: Double = 0.0,
    showRoute: Boolean = true,
    pickupLabel: String = "Current Location",
    dropLabel: String = "Destination",
    nearbyVehicles: List<NearbyVehicleDto> = emptyList(),
    routePoints: List<Point> = emptyList(),
    intermediateStops: List<MapRouteStop> = emptyList(),
    driverLat: Double? = null,
    driverLng: Double? = null,
    driverLabel: String = "Pilot",
    onRecenterClicked: (() -> Unit)? = null
) {
    if (LocalInspectionMode.current) {
        Box(
            modifier = modifier
                .fillMaxSize()
                .background(CanvasBlack),
            contentAlignment = Alignment.Center
        ) {
            Text(text = "🗺️ Native Mapbox Map ($pickupLabel)", color = TextMuted, fontSize = 14.sp)
        }
        return
    }

    val scope = rememberCoroutineScope()
    val repoToken by RiderRepository.mapboxPublicToken.collectAsState()
    var resolvedToken by remember(repoToken) { mutableStateOf(repoToken.trim()) }
    var tokenResolved by remember { mutableStateOf(resolvedToken.isNotBlank()) }
    var mapLoadError by remember { mutableStateOf<String?>(null) }
    var retryCounter by remember { mutableIntStateOf(0) }

    suspend fun ensureMapboxToken() {
        val token = withContext(Dispatchers.IO) {
            RiderRepository.ensureMapboxTokenReady()
        }.trim()
        if (token.isNotBlank()) {
            MapboxOptions.accessToken = token
        }
        resolvedToken = token
        tokenResolved = true
    }

    LaunchedEffect(retryCounter) {
        mapLoadError = null
        ensureMapboxToken()
    }

    val hasPickup = NativeLocationEvaluator.isValidCoordinate(pickupLat, pickupLng)
    val hasDrop = NativeLocationEvaluator.isValidCoordinate(dropLat, dropLng)
    val hasDriver = driverLat != null && driverLng != null &&
        NativeLocationEvaluator.isValidCoordinate(driverLat, driverLng)

    val pickupPoint = remember(pickupLat, pickupLng, hasPickup) {
        if (hasPickup) Point.fromLngLat(pickupLng, pickupLat) else null
    }
    val dropPoint = remember(dropLat, dropLng, hasDrop) {
        if (hasDrop) Point.fromLngLat(dropLng, dropLat) else null
    }
    val driverPoint = remember(driverLat, driverLng, hasDriver) {
        if (hasDriver && driverLat != null && driverLng != null) {
            Point.fromLngLat(driverLng, driverLat)
        } else null
    }
    val validStops = remember(intermediateStops) {
        intermediateStops.filter { NativeLocationEvaluator.isValidCoordinate(it.latitude, it.longitude) }
    }
    val indiaOverviewPoint = remember { Point.fromLngLat(78.9629, 20.5937) }

    var selectedStyleUri by remember { mutableStateOf(Style.DARK) }
    var showStyleSwitcher by remember { mutableStateOf(false) }

    val mapViewportState = rememberMapViewportState {
        setCameraOptions {
            center(driverPoint ?: pickupPoint ?: dropPoint ?: indiaOverviewPoint)
            zoom(if (driverPoint != null || pickupPoint != null || dropPoint != null) 14.2 else 4.2)
            pitch(if (pickupPoint != null) 30.0 else 0.0)
            bearing(0.0)
        }
    }

    val effectivePolylinePoints = remember(routePoints, pickupPoint, dropPoint, validStops) {
        if (routePoints.size >= 2) {
            routePoints
        } else if (pickupPoint != null && dropPoint != null) {
            buildList {
                add(pickupPoint)
                validStops.forEach { add(Point.fromLngLat(it.longitude, it.latitude)) }
                add(dropPoint)
            }
        } else {
            emptyList()
        }
    }

    // Only fit bounds when coordinates/route change so user pan/zoom gestures are never fought
    val cameraBoundsKey = remember(
        pickupLat, pickupLng,
        dropLat, dropLng,
        driverLat, driverLng,
        showRoute,
        effectivePolylinePoints.size,
        validStops.size
    ) {
        listOf(
            pickupLat, pickupLng, dropLat, dropLng,
            driverLat ?: 0.0, driverLng ?: 0.0,
            showRoute, effectivePolylinePoints.size, validStops.size
        ).joinToString(":")
    }

    Box(
        modifier = modifier
            .fillMaxSize()
            .background(CanvasBlack)
    ) {
        if (!tokenResolved) {
            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    CircularProgressIndicator(color = ElectricCyan, modifier = Modifier.size(28.dp))
                    Spacer(modifier = Modifier.height(10.dp))
                    Text(text = "Initializing live map...", color = TextMuted, fontSize = 12.sp)
                }
            }
        } else if (resolvedToken.isBlank() || mapLoadError != null) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(CanvasBlack)
                    .padding(24.dp),
                contentAlignment = Alignment.Center
            ) {
                NeoCard(borderColor = BorderSubtle, backgroundColor = SurfaceElevated) {
                    Text(
                        text = if (resolvedToken.isBlank()) "🗺️ Map Token Unavailable" else "🗺️ Map Tiles Unavailable",
                        color = AmberGold,
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold
                    )
                    Spacer(modifier = Modifier.height(6.dp))
                    Text(
                        text = mapLoadError ?: "Mapbox access token could not be verified. Route and fare calculations continue normally.",
                        color = TextMuted,
                        fontSize = 12.sp
                    )
                    if (hasPickup || hasDrop) {
                        Spacer(modifier = Modifier.height(8.dp))
                        Text(
                            text = "Pickup: $pickupLabel${if (hasDrop) " → $dropLabel" else ""}",
                            color = ElectricCyan,
                            fontSize = 11.sp,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Spacer(modifier = Modifier.height(12.dp))
                    NeoButton(
                        text = "Retry Map",
                        fillMaxWidth = false,
                        backgroundColor = SapphirePrimary,
                        onClick = {
                            retryCounter++
                            scope.launch { ensureMapboxToken() }
                        }
                    )
                }
            }
        } else {
            key(retryCounter) {
                MapboxMap(
                    modifier = Modifier.fillMaxSize(),
                    mapViewportState = mapViewportState,
                    style = {
                        MapStyle(style = selectedStyleUri)
                    }
                ) {
                    // Observe map loading / style loaded events cleanly
                    MapEffect(Unit) { mapView ->
                        launch {
                            mapView.mapboxMap.mapLoadingErrorEvents.collect { errorEvent ->
                                val msg = errorEvent.message
                                if (msg.isNotBlank()) {
                                    mapLoadError = msg
                                }
                            }
                        }
                        launch {
                            mapView.mapboxMap.styleLoadedEvents.collect {
                                mapLoadError = null
                            }
                        }
                    }

                    // Fit bounds cleanly only when route/pickup/drop/driver coordinates update
                    MapEffect(cameraBoundsKey) { mapView ->
                        val boundPoints = buildList {
                            if (showRoute) {
                                if (effectivePolylinePoints.size >= 2) {
                                    val step = (effectivePolylinePoints.size / 12).coerceAtLeast(1)
                                    effectivePolylinePoints.forEachIndexed { idx, pt ->
                                        if (idx == 0 || idx == effectivePolylinePoints.lastIndex || idx % step == 0) {
                                            add(pt)
                                        }
                                    }
                                }
                                pickupPoint?.let { add(it) }
                                dropPoint?.let { add(it) }
                                validStops.forEach { add(Point.fromLngLat(it.longitude, it.latitude)) }
                            } else {
                                pickupPoint?.let { add(it) }
                            }
                            driverPoint?.let { add(it) }
                        }.distinctBy { "${it.latitude()},${it.longitude()}" }

                        if (boundPoints.size >= 2) {
                            mapView.mapboxMap.cameraForCoordinates(
                                boundPoints,
                                CameraOptions.Builder()
                                    .pitch(20.0)
                                    .bearing(0.0)
                                    .build(),
                                EdgeInsets(140.0, 64.0, 320.0, 64.0),
                                15.8,
                                null
                            ) { fitted ->
                                mapViewportState.flyTo(fitted)
                            }
                        } else if (boundPoints.size == 1) {
                            mapViewportState.flyTo(
                                CameraOptions.Builder()
                                    .center(boundPoints.first())
                                    .zoom(14.5)
                                    .pitch(30.0)
                                    .build()
                            )
                        }
                    }

                    // A. Pickup Marker
                    if (pickupPoint != null) {
                        ViewAnnotation(
                            options = viewAnnotationOptions {
                                geometry(pickupPoint)
                                allowOverlap(true)
                            }
                        ) {
                            PickupMarkerNode(label = pickupLabel)
                        }
                    }

                    // B. Intermediate Stops, Drop Marker & Road Polyline Route
                    if (showRoute) {
                        validStops.forEachIndexed { index, stop ->
                            key("${stop.latitude}_${stop.longitude}_$index") {
                                ViewAnnotation(
                                    options = viewAnnotationOptions {
                                        geometry(Point.fromLngLat(stop.longitude, stop.latitude))
                                        allowOverlap(true)
                                    }
                                ) {
                                    StopMarkerNode(index = index + 1, label = stop.label)
                                }
                            }
                        }

                        if (dropPoint != null) {
                            ViewAnnotation(
                                options = viewAnnotationOptions {
                                    geometry(dropPoint)
                                    allowOverlap(true)
                                }
                            ) {
                                DropMarkerNode(label = dropLabel)
                            }
                        }

                        if (effectivePolylinePoints.size >= 2) {
                            PolylineAnnotation(
                                points = effectivePolylinePoints
                            ) {
                                lineColor = Color(0xFF00F2FE)
                                lineWidth = 5.5
                                lineOpacity = 0.95
                            }
                        }
                    }

                    // C. Live Assigned Driver Marker (In-Trip)
                    if (driverPoint != null) {
                        ViewAnnotation(
                            options = viewAnnotationOptions {
                                geometry(driverPoint)
                                allowOverlap(true)
                            }
                        ) {
                            DriverMarkerNode(label = driverLabel)
                        }
                    }

                    // D. Live Nearby EV Drivers (PERF-004: keyed by stable vehicle.id)
                    nearbyVehicles.forEach { vehicle ->
                        key(vehicle.id) {
                            val vehiclePoint = remember(vehicle.latitude, vehicle.longitude) {
                                Point.fromLngLat(vehicle.longitude, vehicle.latitude)
                            }
                            val iconEmoji = when (vehicle.iconType) {
                                "electric_auto" -> "⚡"
                                "shared_e_rickshaw" -> "👥"
                                "cargo_e_rickshaw" -> "📦"
                                else -> "🛺"
                            }

                            ViewAnnotation(
                                options = viewAnnotationOptions {
                                    geometry(vehiclePoint)
                                    allowOverlap(true)
                                }
                            ) {
                                VehicleMarkerNode(emoji = iconEmoji, batteryPercent = vehicle.batteryLevel)
                            }
                        }
                    }
                }
            }
        }

        // 2. Modern Glassmorphic Map Control HUD (Floating Recenter & Style Toggles)
        Column(
            modifier = Modifier
                .align(Alignment.CenterEnd)
                .padding(end = 16.dp, bottom = 40.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(SurfaceElevated.copy(alpha = 0.88f))
                    .border(1.dp, BorderSubtle, CircleShape)
                    .clickable { showStyleSwitcher = !showStyleSwitcher },
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    imageVector = Icons.Default.Layers,
                    contentDescription = "Map Style",
                    tint = TextWhite,
                    modifier = Modifier.size(20.dp)
                )
            }

            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(SurfaceElevated.copy(alpha = 0.88f))
                    .border(1.dp, BorderSubtle, CircleShape)
                    .clickable {
                        val target = driverPoint ?: pickupPoint ?: dropPoint
                        target?.let { pt ->
                            mapViewportState.flyTo(
                                CameraOptions.Builder()
                                    .center(pt)
                                    .zoom(15.0)
                                    .pitch(35.0)
                                    .build()
                            )
                        }
                        onRecenterClicked?.invoke()
                    },
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    imageVector = Icons.Default.GpsFixed,
                    contentDescription = "Recenter",
                    tint = EmeraldGreen,
                    modifier = Modifier.size(20.dp)
                )
            }
        }

        // Style Selection Dropdown Dialog / Overlay
        AnimatedVisibility(
            visible = showStyleSwitcher,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier
                .align(Alignment.CenterEnd)
                .padding(end = 68.dp)
        ) {
            Card(
                shape = RoundedCornerShape(16.dp),
                colors = CardDefaults.cardColors(containerColor = SurfaceElevated.copy(alpha = 0.95f)),
                border = androidx.compose.foundation.BorderStroke(1.dp, BorderSubtle),
                elevation = CardDefaults.cardElevation(8.dp)
            ) {
                Column(
                    modifier = Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text(
                        text = "Map Mode",
                        color = TextMuted,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        softWrap = false
                    )
                    StyleOptionChip(
                        name = "🌙 Dark Cyber",
                        isSelected = selectedStyleUri == Style.DARK,
                        onClick = {
                            selectedStyleUri = Style.DARK
                            showStyleSwitcher = false
                        }
                    )
                    StyleOptionChip(
                        name = "☀️ Clean Day",
                        isSelected = selectedStyleUri == Style.MAPBOX_STREETS,
                        onClick = {
                            selectedStyleUri = Style.MAPBOX_STREETS
                            showStyleSwitcher = false
                        }
                    )
                    StyleOptionChip(
                        name = "🛰️ Satellite 3D",
                        isSelected = selectedStyleUri == Style.SATELLITE_STREETS,
                        onClick = {
                            selectedStyleUri = Style.SATELLITE_STREETS
                            showStyleSwitcher = false
                        }
                    )
                    StyleOptionChip(
                        name = "🚦 Traffic Live",
                        isSelected = selectedStyleUri == Style.TRAFFIC_NIGHT,
                        onClick = {
                            selectedStyleUri = Style.TRAFFIC_NIGHT
                            showStyleSwitcher = false
                        }
                    )
                }
            }
        }
    }
}

@Composable
private fun StyleOptionChip(
    name: String,
    isSelected: Boolean,
    onClick: () -> Unit
) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (isSelected) SapphireGlow.copy(alpha = 0.25f) else Color.Transparent)
            .border(1.dp, if (isSelected) SapphireGlow else Color.Transparent, RoundedCornerShape(8.dp))
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 6.dp)
    ) {
        Text(
            text = name,
            color = if (isSelected) ElectricCyan else TextWhite,
            fontSize = 12.sp,
            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Normal,
            maxLines = 1,
            softWrap = false
        )
    }
}

@Composable
private fun PickupMarkerNode(label: String) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.offset(y = (-14).dp)
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 180.dp)
                .shadow(8.dp, RoundedCornerShape(10.dp))
                .clip(RoundedCornerShape(10.dp))
                .background(SurfaceDark.copy(alpha = 0.92f))
                .border(1.dp, EmeraldGreen.copy(alpha = 0.6f), RoundedCornerShape(10.dp))
                .padding(horizontal = 8.dp, vertical = 3.dp)
        ) {
            Text(
                text = "📍 $label",
                color = TextWhite,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                softWrap = false,
                overflow = TextOverflow.Ellipsis
            )
        }
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .size(20.dp)
                .clip(CircleShape)
                .background(EmeraldGreen)
                .border(3.dp, Color.White, CircleShape)
        )
    }
}

@Composable
private fun StopMarkerNode(index: Int, label: String) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.offset(y = (-12).dp)
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 180.dp)
                .shadow(6.dp, RoundedCornerShape(10.dp))
                .clip(RoundedCornerShape(10.dp))
                .background(SurfaceDark.copy(alpha = 0.92f))
                .border(1.dp, AmberGold.copy(alpha = 0.7f), RoundedCornerShape(10.dp))
                .padding(horizontal = 8.dp, vertical = 3.dp)
        ) {
            Text(
                text = "Stop $index: $label",
                color = AmberGold,
                fontSize = 10.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                softWrap = false,
                overflow = TextOverflow.Ellipsis
            )
        }
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .size(16.dp)
                .clip(CircleShape)
                .background(AmberGold)
                .border(2.dp, Color.White, CircleShape)
        )
    }
}

@Composable
private fun DropMarkerNode(label: String) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.offset(y = (-14).dp)
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 180.dp)
                .shadow(8.dp, RoundedCornerShape(10.dp))
                .clip(RoundedCornerShape(10.dp))
                .background(SurfaceDark.copy(alpha = 0.92f))
                .border(1.dp, CrimsonRed.copy(alpha = 0.6f), RoundedCornerShape(10.dp))
                .padding(horizontal = 8.dp, vertical = 3.dp)
        ) {
            Text(
                text = "🏁 $label",
                color = TextWhite,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                softWrap = false,
                overflow = TextOverflow.Ellipsis
            )
        }
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .size(20.dp)
                .clip(CircleShape)
                .background(CrimsonRed)
                .border(3.dp, Color.White, CircleShape)
        )
    }
}

@Composable
private fun DriverMarkerNode(label: String) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.offset(y = (-14).dp)
    ) {
        Box(
            modifier = Modifier
                .widthIn(max = 180.dp)
                .shadow(8.dp, RoundedCornerShape(10.dp))
                .clip(RoundedCornerShape(10.dp))
                .background(SapphirePrimary.copy(alpha = 0.95f))
                .border(1.dp, ElectricCyan, RoundedCornerShape(10.dp))
                .padding(horizontal = 8.dp, vertical = 3.dp)
        ) {
            Text(
                text = "🛺 $label",
                color = TextWhite,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                softWrap = false,
                overflow = TextOverflow.Ellipsis
            )
        }
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .size(22.dp)
                .clip(CircleShape)
                .background(ElectricCyan)
                .border(3.dp, Color.White, CircleShape)
        )
    }
}

@Composable
private fun VehicleMarkerNode(emoji: String, @Suppress("UNUSED_PARAMETER") batteryPercent: Int?) {
    Box(
        modifier = Modifier
            .size(36.dp)
            .shadow(6.dp, CircleShape)
            .clip(CircleShape)
            .background(SurfaceDark.copy(alpha = 0.9f))
            .border(1.5.dp, ElectricCyan.copy(alpha = 0.7f), CircleShape),
        contentAlignment = Alignment.Center
    ) {
        Text(text = emoji, fontSize = 16.sp)
    }
}

@Preview
@Composable
fun MapboxLiveViewPreview() {
    RiderGoTheme {
        MapboxLiveView()
    }
}
