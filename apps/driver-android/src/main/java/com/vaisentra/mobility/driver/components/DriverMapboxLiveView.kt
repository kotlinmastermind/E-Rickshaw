package com.vaisentra.mobility.driver.components

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.view.Surface
import android.view.WindowManager
import androidx.compose.ui.platform.LocalContext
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
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mapbox.android.gestures.MoveGestureDetector
import com.mapbox.common.MapboxOptions
import com.mapbox.geojson.Point
import com.mapbox.maps.CameraOptions
import com.mapbox.maps.Style
import com.mapbox.maps.coroutine.mapLoadedEvents
import com.mapbox.maps.coroutine.mapLoadingErrorEvents
import com.mapbox.maps.extension.style.layers.addLayer
import com.mapbox.maps.extension.style.layers.addLayerBelow
import com.mapbox.maps.extension.style.layers.generated.lineLayer
import com.mapbox.maps.extension.style.expressions.generated.Expression
import com.mapbox.maps.extension.style.layers.generated.symbolLayer
import com.mapbox.maps.extension.style.layers.properties.generated.SymbolPlacement
import com.mapbox.maps.extension.style.layers.properties.generated.LineCap
import com.mapbox.maps.extension.style.layers.properties.generated.LineJoin
import com.mapbox.maps.extension.style.sources.addSource
import com.mapbox.maps.extension.style.sources.generated.vectorSource
import com.mapbox.maps.coroutine.styleLoadedEvents
import com.mapbox.maps.extension.compose.MapEffect
import com.mapbox.maps.extension.compose.MapboxMap
import com.mapbox.maps.extension.compose.animation.viewport.rememberMapViewportState
import com.mapbox.maps.extension.compose.annotation.ViewAnnotation
import com.mapbox.maps.extension.compose.annotation.generated.PolylineAnnotation
import com.mapbox.maps.extension.compose.style.MapStyle
import com.mapbox.maps.plugin.animation.MapAnimationOptions
import com.mapbox.maps.plugin.gestures.OnMoveListener
import com.mapbox.maps.plugin.gestures.gestures
import com.mapbox.maps.viewannotation.geometry
import com.mapbox.maps.viewannotation.viewAnnotationOptions
import com.vaisentra.mobility.driver.data.DriverMapboxErrorClassification
import com.vaisentra.mobility.driver.data.DriverMapboxErrorKind
import com.vaisentra.mobility.driver.data.DriverMapboxTokenAndErrorEvaluator
import com.vaisentra.mobility.driver.data.DriverRepository
import com.vaisentra.mobility.driver.data.NativeLocationEvaluator
import com.vaisentra.mobility.driver.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

internal fun haversineMeters(lat1: Double, lng1: Double, lat2: Double, lng2: Double): Double {
    if (!lat1.isFinite() || !lng1.isFinite() || !lat2.isFinite() || !lng2.isFinite()) return Double.MAX_VALUE
    val r = 6_371_000.0
    val dLat = Math.toRadians(lat2 - lat1)
    val dLng = Math.toRadians(lng2 - lng1)
    val a = sin(dLat / 2) * sin(dLat / 2) +
        cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) *
        sin(dLng / 2) * sin(dLng / 2)
    return 2.0 * r * atan2(sqrt(a), sqrt(1.0 - a))
}

internal fun headingDeltaDegrees(a: Double, b: Double): Double {
    if (!a.isFinite() || !b.isFinite()) return 180.0
    val diff = abs(((a - b) % 360.0 + 540.0) % 360.0 - 180.0)
    return diff
}

internal fun shouldUpdateFollowCamera(
    isFollowMode: Boolean,
    lastLat: Double,
    lastLng: Double,
    lastHeading: Double,
    newLat: Double,
    newLng: Double,
    newHeading: Double,
    wasNavigating: Boolean?,
    isNavigating: Boolean,
    targetChanged: Boolean,
    headingThresholdDegrees: Double = 12.0
): Boolean {
    if (!isFollowMode) return false
    if (!lastLat.isFinite() || !lastLng.isFinite()) return true
    if (wasNavigating != isNavigating || targetChanged) return true
    if (haversineMeters(lastLat, lastLng, newLat, newLng) >= 15.0) return true
    if (headingDeltaDegrees(lastHeading, newHeading) >= headingThresholdDegrees) return true
    return false
}

@Composable
private fun rememberDeviceHeadingDegrees(): Double? {
    val context = LocalContext.current
    val sensorManager = remember(context) {
        context.getSystemService(Context.SENSOR_SERVICE) as? SensorManager
    }
    val rotationVectorSensor = remember(sensorManager) {
        sensorManager?.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
    }
    var headingDegrees by remember { mutableStateOf<Double?>(null) }

    DisposableEffect(sensorManager, rotationVectorSensor, context) {
        if (sensorManager == null || rotationVectorSensor == null) {
            onDispose { }
        } else {
            val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as? WindowManager
            val listener = object : SensorEventListener {
                private val rotationMatrix = FloatArray(9)
                private val displayRotationMatrix = FloatArray(9)
                private val orientation = FloatArray(3)
                private var previousHeading: Double? = null

                override fun onSensorChanged(event: SensorEvent) {
                    if (event.sensor.type != Sensor.TYPE_ROTATION_VECTOR) return
                    SensorManager.getRotationMatrixFromVector(rotationMatrix, event.values)
                    val (axisX, axisY) = when (windowManager?.defaultDisplay?.rotation ?: Surface.ROTATION_0) {
                        Surface.ROTATION_90 -> SensorManager.AXIS_Y to SensorManager.AXIS_MINUS_X
                        Surface.ROTATION_180 -> SensorManager.AXIS_MINUS_X to SensorManager.AXIS_MINUS_Y
                        Surface.ROTATION_270 -> SensorManager.AXIS_MINUS_Y to SensorManager.AXIS_X
                        else -> SensorManager.AXIS_X to SensorManager.AXIS_Y
                    }
                    if (!SensorManager.remapCoordinateSystem(rotationMatrix, axisX, axisY, displayRotationMatrix)) return
                    SensorManager.getOrientation(displayRotationMatrix, orientation)

                    val rawHeading = ((Math.toDegrees(orientation[0].toDouble()) % 360.0) + 360.0) % 360.0
                    val previous = previousHeading
                    val filteredHeading = if (previous == null) rawHeading else {
                        val delta = ((rawHeading - previous + 540.0) % 360.0) - 180.0
                        (previous + delta * 0.22 + 360.0) % 360.0
                    }
                    if (previous == null || headingDeltaDegrees(previous, filteredHeading) >= 1.0) {
                        previousHeading = filteredHeading
                        headingDegrees = filteredHeading
                    }
                }

                override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
            }
            sensorManager.registerListener(listener, rotationVectorSensor, SensorManager.SENSOR_DELAY_UI)
            onDispose { sensorManager.unregisterListener(listener, rotationVectorSensor) }
        }
    }
    return headingDegrees
}

private const val DRIVER_OSM_ROAD_SOURCE_ID = "vaisentra-osm-roads"
private const val DRIVER_OSM_ROAD_LAYER_ID = "vaisentra-osm-transportation"

private fun installDriverOsmRoadOverlay(mapView: com.mapbox.maps.MapView, tileTemplate: String) {
    val template = tileTemplate.trim()
    if (!template.startsWith("https://") ||
        !template.contains("{z}") || !template.contains("{x}") || !template.contains("{y}")
    ) return

    mapView.mapboxMap.getStyle { style ->
        if (!style.styleSourceExists(DRIVER_OSM_ROAD_SOURCE_ID)) {
            style.addSource(
                vectorSource(DRIVER_OSM_ROAD_SOURCE_ID) {
                    tiles(listOf(template))
                    attribution("© OpenStreetMap contributors")
                    minzoom(0)
                    maxzoom(14)
                }
            )
        }
        if (!style.styleLayerExists(DRIVER_OSM_ROAD_LAYER_ID)) {
            val roadLayer = lineLayer(DRIVER_OSM_ROAD_LAYER_ID, DRIVER_OSM_ROAD_SOURCE_ID) {
                sourceLayer("transportation")
                lineCap(LineCap.ROUND)
                lineJoin(LineJoin.ROUND)
                lineColor(android.graphics.Color.parseColor("#79AFC7"))
                lineOpacity(0.62)
                lineWidth(1.05)
                minZoom(10.0)
            }
            when {
                style.styleLayerExists("road-label-simple") ->
                    style.addLayerBelow(roadLayer, "road-label-simple")
                style.styleLayerExists("road-label") ->
                    style.addLayerBelow(roadLayer, "road-label")
                else -> style.addLayer(roadLayer)
            }
        }

        // OpenMapTiles names are separate from the transportation geometry layer.
        // Keep local street labels zoom-gated so residential lanes remain legible.
        val osmNameExpression = Expression.fromRaw(
            """["coalesce",["get","name:nonlatin"],["get","name"],["get","name:latin"],["get","ref"]]"""
        )
        val osmLabelFonts = listOf("Open Sans Regular", "Arial Unicode MS Regular")

        if (!style.styleLayerExists("vaisentra-osm-place-labels")) {
            style.addLayer(
                symbolLayer("vaisentra-osm-place-labels", DRIVER_OSM_ROAD_SOURCE_ID) {
                    sourceLayer("place")
                    filter(
                        Expression.fromRaw(
                            """["match",["get","class"],["suburb","quarter","neighbourhood","borough","hamlet","village","isolated_dwelling"],true,false]"""
                        )
                    )
                    textField(osmNameExpression)
                    textFont(osmLabelFonts)
                    textSize(11.0)
                    textColor("#263746")
                    textHaloColor("#FFFFFF")
                    textHaloWidth(1.25)
                    textAllowOverlap(false)
                    textIgnorePlacement(false)
                    minZoom(12.0)
                }
            )
        }

        if (!style.styleLayerExists("vaisentra-osm-poi-labels")) {
            style.addLayer(
                symbolLayer("vaisentra-osm-poi-labels", DRIVER_OSM_ROAD_SOURCE_ID) {
                    sourceLayer("poi")
                    filter(Expression.fromRaw("""["has","name"]"""))
                    textField(osmNameExpression)
                    textFont(osmLabelFonts)
                    textSize(9.5)
                    textColor("#263746")
                    textHaloColor("#FFFFFF")
                    textHaloWidth(1.2)
                    textAllowOverlap(false)
                    textIgnorePlacement(false)
                    minZoom(16.0)
                }
            )
        }

        if (!style.styleLayerExists("vaisentra-osm-major-road-labels")) {
            style.addLayer(
                symbolLayer("vaisentra-osm-major-road-labels", DRIVER_OSM_ROAD_SOURCE_ID) {
                    sourceLayer("transportation_name")
                    filter(
                        Expression.fromRaw(
                            """["match",["get","class"],["motorway","trunk","primary","secondary","tertiary"],true,false]"""
                        )
                    )
                    textField(osmNameExpression)
                    textFont(osmLabelFonts)
                    textSize(10.5)
                    textColor("#263746")
                    textHaloColor("#FFFFFF")
                    textHaloWidth(1.25)
                    symbolPlacement(SymbolPlacement.LINE)
                    symbolSpacing(360.0)
                    textMaxAngle(45.0)
                    textAllowOverlap(false)
                    textIgnorePlacement(false)
                    minZoom(11.5)
                }
            )
        }

        if (!style.styleLayerExists("vaisentra-osm-local-road-labels")) {
            style.addLayer(
                symbolLayer("vaisentra-osm-local-road-labels", DRIVER_OSM_ROAD_SOURCE_ID) {
                    sourceLayer("transportation_name")
                    filter(
                        Expression.fromRaw(
                            """["match",["get","class"],["minor","service","track","path"],true,false]"""
                        )
                    )
                    textField(osmNameExpression)
                    textFont(osmLabelFonts)
                    textSize(9.5)
                    textColor("#263746")
                    textHaloColor("#FFFFFF")
                    textHaloWidth(1.2)
                    symbolPlacement(SymbolPlacement.LINE)
                    symbolSpacing(300.0)
                    textMaxAngle(45.0)
                    textAllowOverlap(false)
                    textIgnorePlacement(false)
                    minZoom(14.0)
                }
            )
        }

        if (!style.styleLayerExists("vaisentra-osm-junction-labels")) {
            style.addLayer(
                symbolLayer("vaisentra-osm-junction-labels", DRIVER_OSM_ROAD_SOURCE_ID) {
                    sourceLayer("transportation_name")
                    filter(
                        Expression.fromRaw(
                            """["==",["get","class"],"motorway_junction"]"""
                        )
                    )
                    textField(osmNameExpression)
                    textFont(osmLabelFonts)
                    textSize(10.5)
                    textColor("#263746")
                    textHaloColor("#FFFFFF")
                    textHaloWidth(1.3)
                    textAllowOverlap(false)
                    textIgnorePlacement(false)
                    minZoom(12.0)
                }
            )
        }
    }
}

/**
 * Native Android Mapbox SDK (Kotlin + Jetpack Compose) for DriverGo Pilot Cockpit.
 * Supports Driver live GPS positioning, customer pickup heading, navigation polyline, and surge heatmap corridors.
 */
internal fun verifiedRoadRouteDisplayPoints(routePoints: List<Point>): List<Point> =
    routePoints.takeIf { it.size >= 2 }.orEmpty()

internal fun nearestVerifiedRouteProgressIndex(
    points: List<Point>,
    latitude: Double,
    longitude: Double,
    maxDistanceMeters: Double = 120.0
): Int? {
    if (points.size < 2 || !latitude.isFinite() || !longitude.isFinite()) return null
    var nearestIndex = -1
    var nearestDistance = Double.MAX_VALUE
    points.forEachIndexed { index, point ->
        val distance = haversineMeters(
            latitude,
            longitude,
            point.latitude(),
            point.longitude()
        )
        if (distance < nearestDistance) {
            nearestDistance = distance
            nearestIndex = index
        }
    }
    return nearestIndex.takeIf { it >= 0 && nearestDistance <= maxDistanceMeters }
}

internal fun splitVerifiedRouteProgress(
    points: List<Point>,
    progressIndex: Int?
): Pair<List<Point>, List<Point>> {
    if (points.size < 2 || progressIndex == null || progressIndex <= 0) {
        return emptyList<Point>() to points
    }
    val index = progressIndex.coerceIn(0, points.lastIndex)
    return points.take(index + 1) to points.drop(index)
}

@Composable
fun DriverMapboxLiveView(
    modifier: Modifier = Modifier,
    driverLat: Double = 0.0,
    driverLng: Double = 0.0,
    targetLat: Double? = null,
    targetLng: Double? = null,
    targetLabel: String = "Passenger Pickup",
    isNavigating: Boolean = false,
    headingDegrees: Double = 0.0,
    routePoints: List<Point> = emptyList(), // <-- CONNECTED REAL ROAD POLYLINE
    onRecenterClicked: (() -> Unit)? = null,
    onMapUnavailable: (() -> Unit)? = null
) {
    if (LocalInspectionMode.current) {
        Box(
            modifier = modifier
                .fillMaxSize()
                .background(PilotCanvas),
            contentAlignment = Alignment.Center
        ) {
            Text(text = "🗺️ Driver Native Mapbox ($targetLabel)", color = PilotTextDim, fontSize = 14.sp)
        }
        return
    }

    val appContext = androidx.compose.ui.platform.LocalContext.current.applicationContext
    var selectedStyleUri by remember { mutableStateOf(Style.DARK) }
    val repoMapToken by DriverRepository.mapboxAccessToken.collectAsState()
    val osmVectorTileTemplate by DriverRepository.osmVectorTileTemplate.collectAsState()
    LaunchedEffect(Unit) { DriverRepository.refreshOsmVectorTileTemplate() }
    var resolvedToken by remember {
        mutableStateOf(DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(repoMapToken))
    }
    var tokenVerified by remember { mutableStateOf(false) }
    var mapLoadError by remember { mutableStateOf<DriverMapboxErrorClassification?>(null) }
    var retryCounter by remember { mutableIntStateOf(0) }

    val hasDriverFix = NativeLocationEvaluator.isValidCoordinate(driverLat, driverLng)
    val hasTargetFix = targetLat != null && targetLng != null &&
        NativeLocationEvaluator.isValidCoordinate(targetLat, targetLng)
    val displayPoints = remember(routePoints) {
        verifiedRoadRouteDisplayPoints(routePoints)
    }
    var furthestRouteProgressIndex by remember(displayPoints) { mutableIntStateOf(0) }
    val nearestRouteProgressIndex = remember(displayPoints, driverLat, driverLng) {
        if (hasDriverFix) {
            nearestVerifiedRouteProgressIndex(displayPoints, driverLat, driverLng)
        } else null
    }
    LaunchedEffect(displayPoints, nearestRouteProgressIndex) {
        nearestRouteProgressIndex?.let { nearest ->
            if (nearest > furthestRouteProgressIndex) {
                furthestRouteProgressIndex = nearest
            }
        }
    }
    val (completedRoutePoints, remainingRoutePoints) = remember(
        displayPoints,
        furthestRouteProgressIndex
    ) {
        splitVerifiedRouteProgress(displayPoints, furthestRouteProgressIndex)
    }
    // GPS bearing changes with vehicle movement; the rotation-vector sensor also detects a stationary phone being turned.
    val deviceHeadingDegrees = rememberDeviceHeadingDegrees()
    val cameraHeadingDegrees = deviceHeadingDegrees ?: headingDegrees

    LaunchedEffect(retryCounter, selectedStyleUri) {
        tokenVerified = false
        mapLoadError = null
        val check = withContext(Dispatchers.IO) {
            DriverRepository.verifyMapboxAccess(
                styleUri = selectedStyleUri,
                forceRefresh = retryCounter > 0
            )
        }
        val clean = DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(DriverRepository.mapboxAccessToken.value)
        DriverRepository.ensureMapboxSdkInitialized(appContext)
        if (clean.isNotBlank()) {
            try {
                MapboxOptions.accessToken = clean
            } catch (_: Throwable) {
            }
        }
        resolvedToken = clean
        mapLoadError = if (check.isReady) null else check.classification
        tokenVerified = true
    }

    if (!tokenVerified) {
        Box(
            modifier = modifier
                .fillMaxSize()
                .background(PilotCanvas)
                .padding(16.dp),
            contentAlignment = Alignment.Center
        ) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                CircularProgressIndicator(color = PilotElectricCyan, modifier = Modifier.size(28.dp))
                Text(
                    text = "Verifying Mapbox tiles...",
                    color = PilotTextMuted,
                    fontSize = 12.sp
                )
            }
        }
        return
    }

    if (resolvedToken.isBlank() || mapLoadError != null) {
        val activeError = mapLoadError ?: DriverMapboxTokenAndErrorEvaluator.classifyMapError(
            rawMessage = null,
            token = resolvedToken
        )
        LaunchedEffect(activeError) {
            onMapUnavailable?.invoke()
        }
        Box(
            modifier = modifier
                .fillMaxSize()
                .background(PilotCanvas)
                .padding(16.dp),
            contentAlignment = Alignment.Center
        ) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Text(
                    text = activeError.title,
                    color = if (activeError.kind == DriverMapboxErrorKind.FORBIDDEN_403) PilotCrimson else PilotTextWhite,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold,
                    textAlign = TextAlign.Center
                )
                activeError.httpStatusCode?.let { code ->
                    Text(
                        text = "HTTP $code",
                        color = PilotCrimson,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold
                    )
                }
                Text(
                    text = activeError.userMessage,
                    color = PilotTextMuted,
                    fontSize = 11.sp,
                    textAlign = TextAlign.Center
                )
                if (hasDriverFix) {
                    Text(
                        text = "GPS: ${String.format(java.util.Locale.US, "%.4f, %.4f", driverLat, driverLng)}",
                        color = PilotOnlineGreen,
                        fontSize = 12.sp
                    )
                }
                if (hasTargetFix) {
                    Text(
                        text = "Target: $targetLabel",
                        color = PilotTextMuted,
                        fontSize = 11.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                OutlinedButton(
                    onClick = {
                        mapLoadError = null
                        retryCounter++
                    }
                ) {
                    Text("Retry Map", color = PilotElectricCyan, fontSize = 12.sp)
                }
            }
        }
        return
    }

    val driverPoint = remember(driverLat, driverLng, hasDriverFix) {
        if (hasDriverFix) Point.fromLngLat(driverLng, driverLat) else null
    }

    val targetPoint = remember(targetLat, targetLng, hasTargetFix) {
        if (hasTargetFix) Point.fromLngLat(targetLng!!, targetLat!!) else null
    }

    val indiaOverviewPoint = remember { Point.fromLngLat(78.9629, 20.5937) }

    var showStyleSwitcher by remember { mutableStateOf(false) }
    var isFollowMode by remember { mutableStateOf(true) }
    var lastCameraLat by remember { mutableDoubleStateOf(Double.NaN) }
    var lastCameraLng by remember { mutableDoubleStateOf(Double.NaN) }
    var lastCameraHeading by remember { mutableDoubleStateOf(Double.NaN) }
    var lastCameraWasNavigating by remember { mutableStateOf<Boolean?>(null) }
    var lastTargetCoords by remember { mutableStateOf<Pair<Double, Double>?>(null) }

    val mapViewportState = rememberMapViewportState {
        setCameraOptions {
            center(driverPoint ?: targetPoint ?: indiaOverviewPoint)
            zoom(if (driverPoint != null || targetPoint != null) 15.0 else 4.2)
            pitch(if (isNavigating && driverPoint != null) 45.0 else if (driverPoint != null) 30.0 else 0.0)
            bearing(if (driverPoint != null) cameraHeadingDegrees else 0.0)
        }
    }

    // Dynamic camera adjustment with follow-mode & 15m/12deg hysteresis to avoid GPU churn & fighting user pan
    LaunchedEffect(driverLat, driverLng, targetLat, targetLng, isNavigating, cameraHeadingDegrees, hasDriverFix, hasTargetFix, isFollowMode) {
        val currentTargetCoords = if (hasTargetFix) Pair(targetLat!!, targetLng!!) else null
        val targetChanged = currentTargetCoords != lastTargetCoords
        val camLat = driverPoint?.latitude() ?: targetPoint?.latitude() ?: Double.NaN
        val camLng = driverPoint?.longitude() ?: targetPoint?.longitude() ?: Double.NaN
        if (!camLat.isFinite() || !camLng.isFinite()) return@LaunchedEffect

        if (!shouldUpdateFollowCamera(
                isFollowMode = isFollowMode,
                lastLat = lastCameraLat,
                lastLng = lastCameraLng,
                lastHeading = lastCameraHeading,
                newLat = camLat,
                newLng = camLng,
                newHeading = cameraHeadingDegrees,
                wasNavigating = lastCameraWasNavigating,
                isNavigating = isNavigating,
                targetChanged = targetChanged,
                headingThresholdDegrees = if (deviceHeadingDegrees != null) 3.0 else 12.0
            )
        ) {
            return@LaunchedEffect
        }

        lastCameraLat = camLat
        lastCameraLng = camLng
        lastCameraHeading = cameraHeadingDegrees
        lastCameraWasNavigating = isNavigating
        lastTargetCoords = currentTargetCoords

        val anim = MapAnimationOptions.mapAnimationOptions { duration(if (deviceHeadingDegrees != null) 180L else 650L) }
        if (isNavigating && driverPoint != null && targetPoint != null) {
            mapViewportState.easeTo(
                CameraOptions.Builder()
                    .center(driverPoint)
                    .zoom(15.2)
                    .pitch(45.0)
                    .bearing(cameraHeadingDegrees)
                    .build(),
                anim
            )
        } else if (driverPoint != null) {
            mapViewportState.easeTo(
                CameraOptions.Builder()
                    .center(driverPoint)
                    .zoom(15.2)
                    .pitch(35.0)
                    .bearing(cameraHeadingDegrees)
                    .build(),
                anim
            )
        } else if (targetPoint != null) {
            mapViewportState.easeTo(
                CameraOptions.Builder()
                    .center(targetPoint)
                    .zoom(14.0)
                    .pitch(20.0)
                    .bearing(0.0)
                    .build(),
                anim
            )
        }
    }

    Box(
        modifier = modifier
            .fillMaxSize()
            .background(PilotCanvas)
    ) {
        // 1. Native Compose Mapbox Map
        key(retryCounter, selectedStyleUri) {
            MapboxMap(
                modifier = Modifier.fillMaxSize(),
                mapViewportState = mapViewportState,
                compass = {
                    Compass(
                        // Keep the compass clear of the home-screen status/expand overlays
                        // and the full-screen dialog close button, all of which occupy the top edge.
                        contentPadding = PaddingValues(start = 16.dp),
                        alignment = Alignment.CenterStart,
                        fadeWhenFacingNorth = false,
                        resetToNorthUponClick = true
                    )
                },
                style = {
                    MapStyle(style = selectedStyleUri)
                }
            ) {
                MapEffect(selectedStyleUri, retryCounter) { mapView ->
                    launch {
                        mapView.mapboxMap.styleLoadedEvents.collect {
                            installDriverOsmRoadOverlay(mapView, osmVectorTileTemplate)
                        }
                    }
                    mapView.gestures.addOnMoveListener(object : OnMoveListener {
                        override fun onMoveBegin(detector: MoveGestureDetector) {
                            isFollowMode = false
                        }
                        override fun onMove(detector: MoveGestureDetector): Boolean = false
                        override fun onMoveEnd(detector: MoveGestureDetector) {}
                    })
                    launch {
                        mapView.mapboxMap.mapLoadingErrorEvents.collect { errorEvent ->
                            mapLoadError = DriverMapboxTokenAndErrorEvaluator.classifyMapError(
                                rawMessage = errorEvent.message,
                                token = resolvedToken.ifBlank { null }
                            )
                        }
                    }
                    launch {
                        mapView.mapboxMap.mapLoadedEvents.collect {
                            mapLoadError = null
                            DriverRepository.recordMapboxTilesRendered()
                        }
                    }
                }

            // OSM tile URL updates are isolated from gesture/event listeners.
            MapEffect(osmVectorTileTemplate) { mapView ->
                installDriverOsmRoadOverlay(mapView, osmVectorTileTemplate)
            }

            // A. Driver EV Marker (Heading Indicator) — only when valid live GPS fix exists
            if (driverPoint != null) {
                ViewAnnotation(
                    options = viewAnnotationOptions {
                        geometry(driverPoint)
                        allowOverlap(true)
                    }
                ) {
                    DriverPuckNode()
                }
            }

            // B. Passenger Pickup / Drop Target Marker & Navigation Polyline
            if (targetPoint != null) {
                ViewAnnotation(
                    options = viewAnnotationOptions {
                        geometry(targetPoint)
                        allowOverlap(true)
                    }
                ) {
                    TargetLocationNode(label = targetLabel)
                }

                // Glowing Navigation Polyline Corridors
                // Only render verified road-network geometry. Never connect the driver
                // and pickup markers with a geodesic straight line as a navigation fallback.
                if (completedRoutePoints.size >= 2) {
                    PolylineAnnotation(points = completedRoutePoints) {
                        lineColor = Color(0xFF64748B)
                        lineWidth = 7.0
                        lineOpacity = 0.72
                    }
                }
                if (remainingRoutePoints.size >= 2) {
                    PolylineAnnotation(points = remainingRoutePoints) {
                        lineColor = Color(0xFF10B981)
                        lineWidth = 7.0
                        lineOpacity = 0.98
                    }
                }
            }
        }
        }

        // 2. Cockpit Quick Map Controls (Recenter & Style Mode)
        Column(
            modifier = Modifier
                .align(Alignment.CenterEnd)
                .padding(end = 16.dp, bottom = 30.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(PilotSurfaceElevated.copy(alpha = 0.9f))
                    .border(1.dp, PilotBorder, CircleShape)
                    .clickable { showStyleSwitcher = !showStyleSwitcher },
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    imageVector = Icons.Default.Layers,
                    contentDescription = "Map Style",
                    tint = PilotTextWhite,
                    modifier = Modifier.size(20.dp)
                )
            }

            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(PilotSurfaceElevated.copy(alpha = 0.9f))
                    .border(1.dp, if (isFollowMode) PilotElectricCyan else PilotBorder, CircleShape)
                    .clickable {
                        isFollowMode = true
                        lastCameraLat = Double.NaN
                        driverPoint?.let { pt ->
                            mapViewportState.easeTo(
                                CameraOptions.Builder()
                                    .center(pt)
                                    .zoom(15.5)
                                    .pitch(40.0)
                                    .bearing(cameraHeadingDegrees)
                                    .build(),
                                MapAnimationOptions.mapAnimationOptions { duration(500L) }
                            )
                        }
                        onRecenterClicked?.invoke()
                    },
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    imageVector = Icons.Default.GpsFixed,
                    contentDescription = "Recenter",
                    tint = PilotElectricCyan,
                    modifier = Modifier.size(20.dp)
                )
            }
        }

        // Style Switcher Card
        AnimatedVisibility(
            visible = showStyleSwitcher,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier
                .align(Alignment.CenterEnd)
                .padding(end = 68.dp)
        ) {
            Card(
                shape = RoundedCornerShape(14.dp),
                colors = CardDefaults.cardColors(containerColor = PilotSurfaceElevated.copy(alpha = 0.96f)),
                border = androidx.compose.foundation.BorderStroke(1.dp, PilotBorder),
                elevation = CardDefaults.cardElevation(8.dp)
            ) {
                Column(
                    modifier = Modifier.padding(10.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    Text(
                        text = "Cockpit Map",
                        color = PilotTextDim,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold
                    )
                    DriverStyleChip(
                        name = "🌙 Night Cockpit",
                        isSelected = selectedStyleUri == Style.DARK,
                        onClick = {
                            selectedStyleUri = Style.DARK
                            showStyleSwitcher = false
                        }
                    )
                    DriverStyleChip(
                        name = "☀️ Day Dispatch",
                        isSelected = selectedStyleUri == Style.MAPBOX_STREETS,
                        onClick = {
                            selectedStyleUri = Style.MAPBOX_STREETS
                            showStyleSwitcher = false
                        }
                    )
                    DriverStyleChip(
                        name = "🛰️ Satellite Corridors",
                        isSelected = selectedStyleUri == Style.SATELLITE_STREETS,
                        onClick = {
                            selectedStyleUri = Style.SATELLITE_STREETS
                            showStyleSwitcher = false
                        }
                    )
                    DriverStyleChip(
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
private fun DriverStyleChip(
    name: String,
    isSelected: Boolean,
    onClick: () -> Unit
) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (isSelected) PilotElectricCyan.copy(alpha = 0.2f) else Color.Transparent)
            .border(1.dp, if (isSelected) PilotElectricCyan else Color.Transparent, RoundedCornerShape(8.dp))
            .clickable { onClick() }
            .padding(horizontal = 10.dp, vertical = 6.dp)
    ) {
        Text(
            text = name,
            color = if (isSelected) PilotElectricCyan else PilotTextWhite,
            fontSize = 11.sp,
            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Normal
        )
    }
}

@Composable
private fun DriverPuckNode() {
    Box(
        modifier = Modifier
            .size(42.dp)
            .shadow(10.dp, CircleShape)
            .clip(CircleShape)
            .background(PilotSurfaceElevated)
            .border(2.5.dp, PilotElectricCyan, CircleShape),
        contentAlignment = Alignment.Center
    ) {
        Text(text = "🛺", fontSize = 20.sp)
    }
}

@Composable
private fun TargetLocationNode(label: String) {
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier.offset(y = (-14).dp)
    ) {
        Box(
            modifier = Modifier
                .shadow(8.dp, RoundedCornerShape(8.dp))
                .clip(RoundedCornerShape(8.dp))
                .background(PilotSurface.copy(alpha = 0.95f))
                .border(1.dp, PilotOnlineGreen.copy(alpha = 0.8f), RoundedCornerShape(8.dp))
                .padding(horizontal = 8.dp, vertical = 3.dp)
        ) {
            Text(
                text = "🎯 $label",
                color = PilotTextWhite,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold
            )
        }
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .size(18.dp)
                .clip(CircleShape)
                .background(PilotOnlineGreen)
                .border(2.5.dp, Color.White, CircleShape)
        )
    }
}

@Preview
@Composable
fun DriverMapboxLiveViewPreview() {
    DriverGoTheme {
        DriverMapboxLiveView()
    }
}
