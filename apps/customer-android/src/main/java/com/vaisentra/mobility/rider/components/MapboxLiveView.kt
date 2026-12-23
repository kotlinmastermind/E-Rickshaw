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
import com.mapbox.maps.coroutine.cameraChangedEvents
import com.mapbox.maps.coroutine.mapIdleEvents
import com.mapbox.maps.coroutine.mapLoadedEvents
import com.mapbox.maps.coroutine.mapLoadingErrorEvents
import com.mapbox.maps.coroutine.styleLoadedEvents
import com.mapbox.maps.extension.compose.MapEffect
import com.mapbox.maps.extension.compose.MapboxMap
import com.mapbox.maps.extension.compose.animation.viewport.rememberMapViewportState
import com.mapbox.maps.extension.compose.annotation.ViewAnnotation
import com.mapbox.maps.extension.compose.annotation.generated.PolylineAnnotation
import com.mapbox.maps.extension.compose.style.MapStyle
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
import com.mapbox.maps.viewannotation.geometry
import com.mapbox.maps.viewannotation.viewAnnotationOptions
import com.vaisentra.mobility.rider.data.MapboxErrorClassification
import com.vaisentra.mobility.rider.data.MapboxErrorKind
import com.vaisentra.mobility.rider.data.MapboxTokenAndErrorEvaluator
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
 * Resolves the Mapbox public token cleanly (never exposing or allowing sk. secret tokens),
 * verifies live style AND tile endpoint access (distinguishing 401/403/invalid-style/network),
 * and pushes the verified token into MapboxOptions.accessToken.
 */
@Composable
private fun rememberMapboxSessionState(selectedStyleUri: String): MapboxSessionController {
    val appContext = androidx.compose.ui.platform.LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    val repoToken by RiderRepository.mapboxPublicToken.collectAsState()
    var resolvedToken by remember { mutableStateOf(MapboxTokenAndErrorEvaluator.sanitizePublicToken(repoToken)) }
    var tokenResolved by remember { mutableStateOf(false) }
    var mapLoadError by remember { mutableStateOf<MapboxErrorClassification?>(null) }
    var tilesLoaded by remember { mutableStateOf(false) }
    var retryCounter by remember { mutableIntStateOf(0) }

    suspend fun resolveAndVerify(forceRefresh: Boolean) {
        tokenResolved = false
        tilesLoaded = false
        mapLoadError = null
        val accessCheck = withContext(Dispatchers.IO) {
            RiderRepository.verifyMapboxAccess(styleUri = selectedStyleUri, forceRefresh = forceRefresh)
        }
        val cleanToken = MapboxTokenAndErrorEvaluator.sanitizePublicToken(RiderRepository.mapboxPublicToken.value)
        RiderRepository.ensureMapboxSdkInitialized(appContext)
        if (cleanToken.isNotBlank()) {
            MapboxOptions.accessToken = cleanToken
        }
        resolvedToken = cleanToken
        mapLoadError = if (accessCheck.isReady) null else accessCheck.classification
        tokenResolved = true
    }

    LaunchedEffect(retryCounter, selectedStyleUri) {
        resolveAndVerify(forceRefresh = retryCounter > 0)
    }

    return remember {
        MapboxSessionController(
            getResolvedToken = { resolvedToken },
            isTokenResolved = { tokenResolved },
            getError = { mapLoadError },
            isTilesLoaded = { tilesLoaded },
            getRetryCounter = { retryCounter },
            onSdkError = { message ->
                if (message.isNotBlank()) {
                    tilesLoaded = false
                    mapLoadError = MapboxTokenAndErrorEvaluator.classifyMapError(
                        rawMessage = message,
                        token = resolvedToken.ifBlank { null }
                    )
                }
            },
            onTilesLoaded = {
                tilesLoaded = true
                mapLoadError = null
                RiderRepository.recordMapboxTilesRendered()
            },
            retry = {
                mapLoadError = null
                tilesLoaded = false
                tokenResolved = false
                retryCounter++
                scope.launch { resolveAndVerify(forceRefresh = true) }
            }
        )
    }
}

private class MapboxSessionController(
    val getResolvedToken: () -> String,
    val isTokenResolved: () -> Boolean,
    val getError: () -> MapboxErrorClassification?,
    val isTilesLoaded: () -> Boolean,
    val getRetryCounter: () -> Int,
    val onSdkError: (String) -> Unit,
    val onTilesLoaded: () -> Unit,
    val retry: () -> Unit
)

@Composable
private fun MapboxErrorOverlay(
    classification: MapboxErrorClassification,
    pickupLabel: String,
    dropLabel: String,
    hasPickup: Boolean,
    hasDrop: Boolean,
    onRetry: () -> Unit
) {
    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .padding(24.dp),
        contentAlignment = Alignment.Center
    ) {
        NeoCard(borderColor = if (classification.kind == MapboxErrorKind.FORBIDDEN_403) CrimsonRed.copy(alpha = 0.55f) else BorderSubtle, backgroundColor = SurfaceElevated) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "🗺️ ${classification.title}",
                    color = AmberGold,
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
                classification.httpStatusCode?.let { code ->
                    Spacer(modifier = Modifier.width(8.dp))
                    NeoBadge(
                        text = "HTTP $code",
                        backgroundColor = CrimsonGlow,
                        textColor = CrimsonRed
                    )
                }
            }
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = classification.userMessage,
                color = TextMuted,
                fontSize = 12.sp
            )
            if (hasPickup || hasDrop) {
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = "${if (hasPickup) "Pickup: $pickupLabel" else "Pickup not selected"}${if (hasDrop) " → $dropLabel" else ""}",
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
                onClick = onRetry
            )
        }
    }
}

private const val OSM_ROAD_SOURCE_ID = "vaisentra-osm-roads"
private const val OSM_ROAD_LAYER_ID = "vaisentra-osm-transportation"

private fun installOsmRoadOverlay(mapView: com.mapbox.maps.MapView, tileTemplate: String) {
    val template = tileTemplate.trim()
    if (!template.startsWith("https://") ||
        !template.contains("{z}") || !template.contains("{x}") || !template.contains("{y}")
    ) return

    mapView.mapboxMap.getStyle { style ->
        if (!style.styleSourceExists(OSM_ROAD_SOURCE_ID)) {
            style.addSource(
                vectorSource(OSM_ROAD_SOURCE_ID) {
                    tiles(listOf(template))
                    attribution("© OpenStreetMap contributors")
                    minzoom(0)
                    maxzoom(14)
                }
            )
        }
        if (!style.styleLayerExists(OSM_ROAD_LAYER_ID)) {
            val roadLayer = lineLayer(OSM_ROAD_LAYER_ID, OSM_ROAD_SOURCE_ID) {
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
                symbolLayer("vaisentra-osm-place-labels", OSM_ROAD_SOURCE_ID) {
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
                symbolLayer("vaisentra-osm-poi-labels", OSM_ROAD_SOURCE_ID) {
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
                symbolLayer("vaisentra-osm-major-road-labels", OSM_ROAD_SOURCE_ID) {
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
                symbolLayer("vaisentra-osm-local-road-labels", OSM_ROAD_SOURCE_ID) {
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
                symbolLayer("vaisentra-osm-junction-labels", OSM_ROAD_SOURCE_ID) {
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

internal fun usableRoadRouteGeometry(points: List<Point>): List<Point> =
    points.takeIf { it.size >= 2 }.orEmpty()

internal fun nearestRiderRouteProgressIndex(
    points: List<Point>,
    latitude: Double,
    longitude: Double,
    maxDistanceMeters: Double = 120.0
): Int? {
    if (points.size < 2 || !latitude.isFinite() || !longitude.isFinite()) return null
    var nearestIndex = -1
    var nearestDistanceMeters = Double.MAX_VALUE
    points.forEachIndexed { index, point ->
        val targetLat = point.latitude()
        val targetLng = point.longitude()
        val dLat = Math.toRadians(targetLat - latitude)
        val dLng = Math.toRadians(targetLng - longitude)
        val a = kotlin.math.sin(dLat / 2) * kotlin.math.sin(dLat / 2) +
            kotlin.math.cos(Math.toRadians(latitude)) *
            kotlin.math.cos(Math.toRadians(targetLat)) *
            kotlin.math.sin(dLng / 2) * kotlin.math.sin(dLng / 2)
        val distanceMeters = 2.0 * 6_371_000.0 *
            kotlin.math.atan2(kotlin.math.sqrt(a), kotlin.math.sqrt(1.0 - a))
        if (distanceMeters < nearestDistanceMeters) {
            nearestDistanceMeters = distanceMeters
            nearestIndex = index
        }
    }
    return nearestIndex.takeIf { it >= 0 && nearestDistanceMeters <= maxDistanceMeters }
}

internal fun splitRiderRouteProgress(
    points: List<Point>,
    progressIndex: Int?
): Pair<List<Point>, List<Point>> {
    if (points.size < 2 || progressIndex == null || progressIndex <= 0) {
        return emptyList<Point>() to points
    }
    val index = progressIndex.coerceIn(0, points.lastIndex)
    return points.take(index + 1) to points.drop(index)
}

/**
 * Native Android Mapbox SDK (Kotlin + Jetpack Compose) Implementation.
 * Supports real road route polylines, intermediate stops, live driver markers,
 * token & tile access verification, error classification, non-blocking bounds fitting,
 * and retry reinitialization without hiding 401/403 failures.
 */
@Composable
fun MapboxLiveView(
    modifier: Modifier = Modifier,
    pickupLat: Double = 0.0,
    pickupLng: Double = 0.0,
    dropLat: Double = 0.0,
    dropLng: Double = 0.0,
    showRoute: Boolean = true,
    pickupLabel: String = "Select Pickup",
    dropLabel: String = "Destination",
    nearbyVehicles: List<NearbyVehicleDto> = emptyList(),
    routePoints: List<Point> = emptyList(),
    alternativeRoutePoints: List<List<Point>> = emptyList(),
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

    var selectedStyleUri by remember { mutableStateOf(Style.DARK) }
    var showStyleSwitcher by remember { mutableStateOf(false) }
    val sessionController = rememberMapboxSessionState(selectedStyleUri)
    val osmVectorTileTemplate by RiderRepository.osmVectorTileTemplate.collectAsState()
    LaunchedEffect(Unit) { RiderRepository.refreshOsmVectorTileTemplate() }
    val resolvedToken = sessionController.getResolvedToken()
    val tokenResolved = sessionController.isTokenResolved()
    val mapLoadError = sessionController.getError()
    val retryCounter = sessionController.getRetryCounter()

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

    val mapViewportState = rememberMapViewportState {
        setCameraOptions {
            center(driverPoint ?: pickupPoint ?: dropPoint ?: indiaOverviewPoint)
            zoom(if (driverPoint != null || pickupPoint != null || dropPoint != null) 14.2 else 4.2)
            pitch(if (pickupPoint != null) 30.0 else 0.0)
            bearing(0.0)
        }
    }

    // A route line is rendered only from road-router geometry. Never connect pickup/drop
    // with a straight segment when a routing response is missing or unavailable.
    val effectivePolylinePoints = remember(routePoints) {
        usableRoadRouteGeometry(routePoints)
    }
    var furthestRouteProgressIndex by remember(effectivePolylinePoints) { mutableIntStateOf(0) }
    val nearestRouteProgressIndex = remember(effectivePolylinePoints, driverLat, driverLng) {
        if (
            driverLat != null && driverLng != null &&
            NativeLocationEvaluator.isValidCoordinate(driverLat, driverLng)
        ) {
            nearestRiderRouteProgressIndex(
                effectivePolylinePoints,
                driverLat,
                driverLng
            )
        } else null
    }
    LaunchedEffect(effectivePolylinePoints, nearestRouteProgressIndex) {
        nearestRouteProgressIndex?.let { nearest ->
            if (nearest > furthestRouteProgressIndex) {
                furthestRouteProgressIndex = nearest
            }
        }
    }
    val (completedRoutePoints, remainingRoutePoints) = remember(
        effectivePolylinePoints,
        furthestRouteProgressIndex
    ) {
        splitRiderRouteProgress(effectivePolylinePoints, furthestRouteProgressIndex)
    }
    val effectiveAlternativeRoutes = remember(alternativeRoutePoints) {
        alternativeRoutePoints.filter { it.size >= 2 }
    }

    // Only fit bounds when coordinates/route change so user pan/zoom gestures are never fought
    val cameraBoundsKey = remember(
        pickupLat, pickupLng,
        dropLat, dropLng,
        driverLat, driverLng,
        showRoute,
        effectivePolylinePoints,
        effectiveAlternativeRoutes,
        validStops.size
    ) {
        listOf(
            pickupLat, pickupLng, dropLat, dropLng,
            driverLat ?: 0.0, driverLng ?: 0.0,
            showRoute, effectivePolylinePoints.hashCode(), effectiveAlternativeRoutes.hashCode(), validStops.size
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
                    Text(text = "Verifying Mapbox tiles...", color = TextMuted, fontSize = 12.sp)
                }
            }
        } else if (resolvedToken.isBlank() || mapLoadError != null) {
            val activeError = mapLoadError ?: MapboxTokenAndErrorEvaluator.classifyMapError(null, token = resolvedToken)
            MapboxErrorOverlay(
                classification = activeError,
                pickupLabel = pickupLabel.ifBlank { "Not set" },
                dropLabel = dropLabel,
                hasPickup = hasPickup,
                hasDrop = hasDrop,
                onRetry = { sessionController.retry() }
            )
        } else {
            key(retryCounter, selectedStyleUri) {
                MapboxMap(
                    modifier = Modifier.fillMaxSize(),
                    scaleBar = {},
                    mapViewportState = mapViewportState,
                    style = {
                        MapStyle(style = selectedStyleUri)
                    }
                ) {
                    // Observe both map-loading errors AND actual map/style completion events
                    MapEffect(selectedStyleUri, retryCounter) { mapView ->
                        launch {
                            mapView.mapboxMap.mapLoadingErrorEvents.collect { errorEvent ->
                                sessionController.onSdkError(errorEvent.message)
                            }
                        }
                        launch {
                            mapView.mapboxMap.styleLoadedEvents.collect {
                                installOsmRoadOverlay(mapView, osmVectorTileTemplate)
                            }
                        }
                        launch {
                            mapView.mapboxMap.mapLoadedEvents.collect {
                                sessionController.onTilesLoaded()
                            }
                        }
                    }

                    // Tile configuration updates must not re-register map listeners.
                    MapEffect(osmVectorTileTemplate) { mapView ->
                        installOsmRoadOverlay(mapView, osmVectorTileTemplate)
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
                                effectiveAlternativeRoutes.forEach { route ->
                                    val step = (route.size / 12).coerceAtLeast(1)
                                    route.forEachIndexed { idx, point ->
                                        if (idx == 0 || idx == route.lastIndex || idx % step == 0) {
                                            add(point)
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

                        effectiveAlternativeRoutes.forEachIndexed { index, points ->
                            key("alternative-road-route-$index") {
                                PolylineAnnotation(points = points) {
                                    lineColor = Color(0xFF78909C)
                                    lineWidth = 3.5
                                    lineOpacity = 0.72
                                }
                            }
                        }
                        if (completedRoutePoints.size >= 2) {
                            PolylineAnnotation(points = completedRoutePoints) {
                                lineColor = Color(0xFF10B981)
                                lineWidth = 6.0
                                lineOpacity = 0.82
                            }
                        }
                        if (remainingRoutePoints.size >= 2) {
                            PolylineAnnotation(points = remainingRoutePoints) {
                                lineColor = Color(0xFF00F2FE)
                                lineWidth = 6.0
                                lineOpacity = 1.0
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
        modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 8.dp, bottom = 10.dp)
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
        modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 8.dp, bottom = 10.dp)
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
        modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 8.dp, bottom = 10.dp)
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
        modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 8.dp, bottom = 10.dp)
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

/**
 * Full-screen interactive Mapbox pin picker with a stationary center pin overlay.
 * Pan/zoom moves the underlying camera while keeping the center pin fixed;
 * supports programmatic focus moves (from Search or GPS) without fighting gestures.
 */
@Composable
fun MapboxPinPickerView(
    modifier: Modifier = Modifier,
    initialLat: Double = 0.0,
    initialLng: Double = 0.0,
    focusLat: Double? = null,
    focusLng: Double? = null,
    focusTrigger: Int = 0,
    onCameraCenterMoved: (Double, Double) -> Unit,
    onCameraIdleAtCenter: (Double, Double) -> Unit,
    onRecenterClicked: (() -> Unit)? = null
) {
    if (LocalInspectionMode.current) {
        Box(
            modifier = modifier
                .fillMaxSize()
                .background(CanvasBlack),
            contentAlignment = Alignment.Center
        ) {
            Text(text = "📍 Native Mapbox Pin Picker", color = TextMuted, fontSize = 14.sp)
        }
        return
    }

    var selectedStyleUri by remember { mutableStateOf(Style.DARK) }
    val sessionController = rememberMapboxSessionState(selectedStyleUri)
    val osmVectorTileTemplate by RiderRepository.osmVectorTileTemplate.collectAsState()
    LaunchedEffect(Unit) { RiderRepository.refreshOsmVectorTileTemplate() }
    val resolvedToken = sessionController.getResolvedToken()
    val tokenResolved = sessionController.isTokenResolved()
    val mapLoadError = sessionController.getError()
    val retryCounter = sessionController.getRetryCounter()

    val startPoint = remember(initialLat, initialLng) {
        when {
            NativeLocationEvaluator.isValidCoordinate(initialLat, initialLng) ->
                Point.fromLngLat(initialLng, initialLat)
            else -> Point.fromLngLat(78.9629, 20.5937)
        }
    }
    val startZoom = if (NativeLocationEvaluator.isValidCoordinate(initialLat, initialLng)) 16.0 else 4.5

    val mapViewportState = rememberMapViewportState {
        setCameraOptions {
            center(startPoint)
            zoom(startZoom)
            pitch(0.0)
            bearing(0.0)
        }
    }

    LaunchedEffect(focusTrigger) {
        if (focusTrigger > 0 &&
            focusLat != null &&
            focusLng != null &&
            NativeLocationEvaluator.isValidCoordinate(focusLat, focusLng)
        ) {
            mapViewportState.flyTo(
                CameraOptions.Builder()
                    .center(Point.fromLngLat(focusLng, focusLat))
                    .zoom(16.2)
                    .pitch(0.0)
                    .bearing(0.0)
                    .build()
            )
        }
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
                    Text(text = "Loading pickup map...", color = TextMuted, fontSize = 12.sp)
                }
            }
        } else if (resolvedToken.isBlank() || mapLoadError != null) {
            val activeError = mapLoadError ?: MapboxTokenAndErrorEvaluator.classifyMapError(null, token = resolvedToken)
            MapboxErrorOverlay(
                classification = activeError,
                pickupLabel = if (NativeLocationEvaluator.isValidCoordinate(initialLat, initialLng)) {
                    String.format(java.util.Locale.US, "%.4f, %.4f", initialLat, initialLng)
                } else "Unset",
                dropLabel = "",
                hasPickup = NativeLocationEvaluator.isValidCoordinate(initialLat, initialLng),
                hasDrop = false,
                onRetry = { sessionController.retry() }
            )
        } else {
            key(retryCounter, selectedStyleUri) {
                MapboxMap(
                    modifier = Modifier.fillMaxSize(),
                    scaleBar = {},
                    mapViewportState = mapViewportState,
                    style = {
                        MapStyle(style = selectedStyleUri)
                    }
                ) {
                    MapEffect(selectedStyleUri, retryCounter) { mapView ->
                        launch {
                            mapView.mapboxMap.styleLoadedEvents.collect {
                                installOsmRoadOverlay(mapView, osmVectorTileTemplate)
                            }
                        }
                        launch {
                            mapView.mapboxMap.mapLoadingErrorEvents.collect { errorEvent ->
                                sessionController.onSdkError(errorEvent.message)
                            }
                        }
                        launch {
                            mapView.mapboxMap.mapLoadedEvents.collect {
                                sessionController.onTilesLoaded()
                            }
                        }
                        launch {
                            mapView.mapboxMap.cameraChangedEvents.collect {
                                val center = mapView.mapboxMap.cameraState.center
                                if (NativeLocationEvaluator.isValidCoordinate(center.latitude(), center.longitude())) {
                                    onCameraCenterMoved(center.latitude(), center.longitude())
                                }
                            }
                        }
                        launch {
                            mapView.mapboxMap.mapIdleEvents.collect {
                                val center = mapView.mapboxMap.cameraState.center
                                if (NativeLocationEvaluator.isValidCoordinate(center.latitude(), center.longitude())) {
                                    onCameraIdleAtCenter(center.latitude(), center.longitude())
                                }
                            }
                        }
                    }
                    MapEffect(osmVectorTileTemplate) { mapView ->
                        installOsmRoadOverlay(mapView, osmVectorTileTemplate)
                    }
                }
            }

            // Fixed central pickup pin overlay while map moves underneath
            Column(
                modifier = Modifier
                    .align(Alignment.Center)
                    .offset(y = (-22).dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Box(
                    modifier = Modifier
                        .clip(RoundedCornerShape(10.dp))
                        .background(SurfaceDark.copy(alpha = 0.94f))
                        .border(1.dp, EmeraldGreen, RoundedCornerShape(10.dp))
                        .padding(horizontal = 10.dp, vertical = 4.dp)
                ) {
                    Text(
                        text = "PICKUP PIN",
                        color = EmeraldGreen,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.ExtraBold
                    )
                }
                Spacer(modifier = Modifier.height(4.dp))
                Box(
                    modifier = Modifier
                        .size(28.dp)
                        .shadow(10.dp, CircleShape)
                        .clip(CircleShape)
                        .background(EmeraldGreen)
                        .border(3.dp, Color.White, CircleShape),
                    contentAlignment = Alignment.Center
                ) {
                    Box(
                        modifier = Modifier
                            .size(8.dp)
                            .clip(CircleShape)
                            .background(Color.White)
                    )
                }
                Box(
                    modifier = Modifier
                        .width(3.dp)
                        .height(12.dp)
                        .background(Color.White)
                )
            }

            // Recenter to GPS button
            if (onRecenterClicked != null) {
                Box(
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(end = 16.dp, bottom = 16.dp)
                        .size(44.dp)
                        .clip(CircleShape)
                        .background(SurfaceElevated.copy(alpha = 0.92f))
                        .border(1.dp, BorderSubtle, CircleShape)
                        .clickable { onRecenterClicked() },
                    contentAlignment = Alignment.Center
                ) {
                    Icon(
                        imageVector = Icons.Default.GpsFixed,
                        contentDescription = "Use Current GPS",
                        tint = EmeraldGreen,
                        modifier = Modifier.size(20.dp)
                    )
                }
            }
        }
    }
}

@Preview
@Composable
fun MapboxLiveViewPreview() {
    RiderGoTheme {
        MapboxLiveView()
    }
}
