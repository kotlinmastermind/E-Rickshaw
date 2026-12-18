package com.vaisentra.mobility.rider.feature.booking

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.ActivityNotFoundException
import android.speech.RecognizerIntent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.location.Location
import android.location.LocationManager
import android.os.Build
import android.os.CancellationSignal
import android.util.LruCache
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.Image
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import com.mapbox.geojson.Point
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.IntermediateStopInput
import com.vaisentra.mobility.rider.data.MapRoutePreviewRequest
import com.vaisentra.mobility.rider.data.MapSearchResult
import com.vaisentra.mobility.rider.data.NativeLocationEvaluator
import com.vaisentra.mobility.rider.data.NetworkClient
import com.vaisentra.mobility.rider.data.PickupSource
import com.vaisentra.mobility.rider.data.RiderLocationSample
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.data.RoutePointDto
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import java.util.concurrent.TimeUnit

private val categoryImageCache = object : LruCache<String, ImageBitmap>(32) {}
private val categoryImageClient = OkHttpClient.Builder()
    .connectTimeout(8, TimeUnit.SECONDS)
    .readTimeout(10, TimeUnit.SECONDS)
    .build()

internal data class RoadRouteOptionData(
    val routeIndex: Int,
    val label: String,
    val points: List<Point>,
    val distanceKm: Double?,
    val durationMinutes: Double?,
    val provider: String?
)

internal data class RoadRoutePreviewData(
    val routes: List<RoadRouteOptionData>,
    val provider: String? = null,
    val vehicleMode: String? = null,
    val vehicleProfileAccuracy: String? = null
) {
    val points: List<Point> get() = routes.firstOrNull()?.points.orEmpty()
    val distanceKm: Double? get() = routes.firstOrNull()?.distanceKm
    val durationMinutes: Double? get() = routes.firstOrNull()?.durationMinutes
}

internal fun MapSearchResult.stableResultKey(): String =
    mapboxId.ifBlank { id }.ifBlank { "$name|$fullAddress|$latitude|$longitude" }

internal object BookingLocationBridge {

    suspend fun fetchRoadRoutePreview(
        originLat: Double,
        originLng: Double,
        destLat: Double,
        destLng: Double,
        stops: List<IntermediateStopInput> = emptyList(),
        vehicleCategoryCode: String = "E_RICKSHAW_STANDARD"
    ): RoadRoutePreviewData? = withContext(Dispatchers.IO) {
        if (!NativeLocationEvaluator.isValidCoordinate(originLat, originLng) ||
            !NativeLocationEvaluator.isValidCoordinate(destLat, destLng)
        ) {
            return@withContext null
        }

        val validStopPoints = stops
            .filter { NativeLocationEvaluator.isValidCoordinate(it.latitude, it.longitude) }
            .map { RoutePointDto(latitude = it.latitude, longitude = it.longitude) }

        val response = runCatching {
            NetworkClient.apiService.getRoutePreviewMapbox(
                MapRoutePreviewRequest(
                    origin_lat = originLat,
                    origin_lng = originLng,
                    destination_lat = destLat,
                    destination_lng = destLng,
                    intermediate_stops = validStopPoints.takeIf { it.isNotEmpty() },
                    vehicle_category_code = vehicleCategoryCode
                )
            ).let { result -> if (result.isSuccessful) result.body() else null }
        }.getOrNull() ?: return@withContext null

        if (!response.success) return@withContext null
        val routeCandidates = response.routes.ifEmpty {
            listOf(
                com.vaisentra.mobility.rider.data.MapRouteOptionDto(
                    routeIndex = 0,
                    routeLabel = "Fastest road route",
                    distanceKm = response.distanceKm,
                    durationMinutes = response.durationMinutes,
                    points = response.points,
                    provider = response.provider
                )
            )
        }
        val routes = routeCandidates.take(3).mapNotNull { route ->
            val points = route.points.mapNotNull { point ->
                if (NativeLocationEvaluator.isValidCoordinate(point.latitude, point.longitude)) {
                    Point.fromLngLat(point.longitude, point.latitude)
                } else null
            }
            if (points.size < 2) return@mapNotNull null
            RoadRouteOptionData(
                routeIndex = route.routeIndex,
                label = route.routeLabel.ifBlank {
                    if (route.routeIndex == 0) "Fastest road route" else "Alternative ${route.routeIndex}"
                },
                points = points,
                distanceKm = route.distanceKm.takeIf { it > 0.0 },
                durationMinutes = route.durationMinutes.takeIf { it > 0.0 },
                provider = route.provider ?: response.provider
            )
        }
        if (routes.isEmpty()) return@withContext null
        RoadRoutePreviewData(
            routes = routes,
            provider = response.provider,
            vehicleMode = response.vehicleMode,
            vehicleProfileAccuracy = response.vehicleProfileAccuracy
        )
    }


}

private fun decodeSampledImageBitmap(bytes: ByteArray, targetSizePx: Int = 192): ImageBitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    var inSampleSize = 1
    while ((bounds.outWidth / inSampleSize) > targetSizePx * 2 ||
        (bounds.outHeight / inSampleSize) > targetSizePx * 2
    ) {
        inSampleSize *= 2
    }
    val opts = BitmapFactory.Options().apply {
        this.inSampleSize = inSampleSize
    }
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)?.asImageBitmap()
}

@Composable
private fun CategoryVehicleIcon(
    iconUrl: String?,
    fallbackEmoji: String = "🛺",
    size: Dp = 36.dp,
    fontSizeSp: Int = 22
) {
    val cleanUrl = iconUrl?.trim().orEmpty()
    val isRemoteUrl = cleanUrl.startsWith("https://", ignoreCase = true) ||
        cleanUrl.startsWith("http://", ignoreCase = true)

    if (!isRemoteUrl) {
        val emoji = if (cleanUrl.isNotBlank()) cleanUrl else fallbackEmoji
        Text(text = emoji, fontSize = fontSizeSp.sp)
        return
    }

    var bitmap by remember(cleanUrl) { mutableStateOf(categoryImageCache.get(cleanUrl)) }
    LaunchedEffect(cleanUrl) {
        if (bitmap == null) {
            val loaded = withContext(Dispatchers.IO) {
                runCatching {
                    val req = Request.Builder().url(cleanUrl).get().build()
                    categoryImageClient.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) return@use null
                        val bytes = resp.body?.bytes() ?: return@use null
                        decodeSampledImageBitmap(bytes)
                    }
                }.getOrNull()
            }
            if (loaded != null) {
                categoryImageCache.put(cleanUrl, loaded)
                bitmap = loaded
            }
        }
    }

    val loadedBitmap = bitmap
    if (loadedBitmap != null) {
        Image(
            bitmap = loadedBitmap,
            contentDescription = "Vehicle Category",
            contentScale = ContentScale.Crop,
            modifier = Modifier
                .size(size)
                .clip(RoundedCornerShape(10.dp))
        )
    } else {
        Text(text = fallbackEmoji, fontSize = fontSizeSp.sp)
    }
}

private fun paymentMethodDisplayLabel(code: String): String = when (code.trim().uppercase(Locale.US)) {
    "UPI" -> "⚡ Instant UPI"
    "WALLET" -> "👛 RiderGo Wallet"
    "CARD" -> "💳 Card"
    "CASH" -> "💵 Cash"
    "CORPORATE_BILLING" -> "🏢 Corporate Billing"
    else -> "💳 $code"
}

private fun Location.toRiderLocationSample(fallbackProvider: String): RiderLocationSample {
    val mockFix = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) isMock else {
        @Suppress("DEPRECATION")
        isFromMockProvider
    }
    return RiderLocationSample(
        latitude = latitude,
        longitude = longitude,
        provider = provider ?: fallbackProvider,
        accuracyMeters = if (hasAccuracy()) accuracy else 25f,
        timestampMs = if (time > 0L) time else System.currentTimeMillis(),
        isMock = mockFix
    )
}

private enum class GpsFixRequestOutcome {
    PERMISSION_MISSING,
    PROVIDER_UNAVAILABLE,
    REQUESTED
}

private fun requestSingleDeviceGpsSample(
    context: Context,
    activeCancelSignal: MutableState<CancellationSignal?>,
    onPermissionMissing: () -> Unit,
    onProvidersUnavailable: () -> Unit,
    onSampleResolved: (RiderLocationSample) -> Unit
): GpsFixRequestOutcome {
    val hasFine = ContextCompat.checkSelfPermission(
        context, Manifest.permission.ACCESS_FINE_LOCATION
    ) == PackageManager.PERMISSION_GRANTED
    val hasCoarse = ContextCompat.checkSelfPermission(
        context, Manifest.permission.ACCESS_COARSE_LOCATION
    ) == PackageManager.PERMISSION_GRANTED

    if (!hasFine && !hasCoarse) {
        onPermissionMissing()
        return GpsFixRequestOutcome.PERMISSION_MISSING
    }

    val lm = context.getSystemService(Context.LOCATION_SERVICE) as? LocationManager
    if (lm == null) {
        onProvidersUnavailable()
        return GpsFixRequestOutcome.PROVIDER_UNAVAILABLE
    }

    val enabledProviders = listOf(
        LocationManager.GPS_PROVIDER,
        LocationManager.NETWORK_PROVIDER,
        LocationManager.PASSIVE_PROVIDER
    ).filter { p ->
        try {
            lm.allProviders.contains(p) && lm.isProviderEnabled(p)
        } catch (_: Exception) {
            false
        }
    }

    if (enabledProviders.isEmpty()) {
        onProvidersUnavailable()
        return GpsFixRequestOutcome.PROVIDER_UNAVAILABLE
    }

    var lastAccepted = RiderRepository.liveDeviceLocation.value
    try {
        val cachedCandidates = enabledProviders.mapNotNull { prov ->
            try {
                lm.getLastKnownLocation(prov)?.toRiderLocationSample(prov)
            } catch (_: SecurityException) {
                null
            }
        }
        val bestLast = NativeLocationEvaluator.selectBestLastKnown(cachedCandidates)
        if (bestLast != null) {
            lastAccepted = bestLast
            onSampleResolved(bestLast)
        }

        val provider = when {
            enabledProviders.contains(LocationManager.GPS_PROVIDER) -> LocationManager.GPS_PROVIDER
            enabledProviders.contains(LocationManager.NETWORK_PROVIDER) -> LocationManager.NETWORK_PROVIDER
            else -> enabledProviders.first()
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            activeCancelSignal.value?.cancel()
            val signal = CancellationSignal()
            activeCancelSignal.value = signal
            lm.getCurrentLocation(
                provider,
                signal,
                ContextCompat.getMainExecutor(context)
            ) { freshLoc ->
                if (freshLoc != null) {
                    val candidate = freshLoc.toRiderLocationSample(provider)
                    val selected = NativeLocationEvaluator.selectBestLocation(lastAccepted, candidate) ?: candidate
                    onSampleResolved(selected)
                }
            }
        } else {
            @Suppress("DEPRECATION")
            lm.requestSingleUpdate(provider, { freshLoc ->
                val candidate = freshLoc.toRiderLocationSample(provider)
                val selected = NativeLocationEvaluator.selectBestLocation(lastAccepted, candidate) ?: candidate
                onSampleResolved(selected)
            }, android.os.Looper.getMainLooper())
        }
    } catch (_: Exception) {
        onProvidersUnavailable()
        return GpsFixRequestOutcome.PROVIDER_UNAVAILABLE
    }
    return GpsFixRequestOutcome.REQUESTED
}

private fun pickupSourceBadgeLabel(source: PickupSource): String = when (source) {
    PickupSource.CURRENT_LOCATION -> "GPS"
    PickupSource.MAP_PIN -> "MAP PIN"
    PickupSource.SEARCH_RESULT -> "SEARCHED"
    PickupSource.UNSET -> "NOT SET"
}

// =============================================================================
// SCREEN 7: RAPIDO MAP HOME WITH MAPBOX GL BACKDROP
// =============================================================================

@Composable
fun MapHomeScreen(onNavigate: (String) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val nearbyVehicles by RiderRepository.nearbyVehicles.collectAsState()
    val pickupServiceability by RiderRepository.pickupServiceability.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val liveDeviceLocation by RiderRepository.liveDeviceLocation.collectAsState()
    val pickupStatusMessage by RiderRepository.pickupStatusMessage.collectAsState()
    val wallet by RiderRepository.wallet.collectAsState()

    val activeCancelSignal = remember { mutableStateOf<CancellationSignal?>(null) }
    var pendingForceCurrentPickup by remember { mutableStateOf(false) }

    val notifPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        com.vaisentra.mobility.rider.fcm.RiderFcmManager.syncTokenIfAuthenticated(context)
    }

    val fetchDeviceGpsAndSync: (Boolean, Boolean) -> Unit = remember(context) {
        { forceUseAsPickup: Boolean, showToast: Boolean ->
            val outcome = requestSingleDeviceGpsSample(
                context = context,
                activeCancelSignal = activeCancelSignal,
                onPermissionMissing = {
                    RiderRepository.onLocationPermissionDenied()
                    if (showToast) {
                        DialogController.showToast("Location permission denied. Search pickup or choose on map.")
                    }
                },
                onProvidersUnavailable = {
                    RiderRepository.onGpsUnavailable()
                    if (showToast) {
                        DialogController.showToast("Please turn ON device GPS, or search/pick pickup on map.")
                    }
                },
                onSampleResolved = { sample ->
                    scope.launch {
                        RiderRepository.syncLiveLocationAndVehicles(
                            lat = sample.latitude,
                            lng = sample.longitude,
                            forceUseAsPickup = forceUseAsPickup
                        )
                        if (showToast) {
                            DialogController.showToast("Using current GPS location for pickup.")
                        }
                    }
                }
            )
            if (showToast && outcome == GpsFixRequestOutcome.REQUESTED) {
                DialogController.showToast("Fetching live GPS location...")
            }
        }
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        val granted = grants[Manifest.permission.ACCESS_FINE_LOCATION] == true ||
            grants[Manifest.permission.ACCESS_COARSE_LOCATION] == true
        if (granted) {
            fetchDeviceGpsAndSync(pendingForceCurrentPickup, pendingForceCurrentPickup)
        } else {
            RiderRepository.onLocationPermissionDenied()
        }
        pendingForceCurrentPickup = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            try {
                notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } catch (_: Exception) { }
        }
    }

    fun requestCurrentLocationWithPermission(forceUseAsPickup: Boolean, showToast: Boolean) {
        val hasFine = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
        val hasCoarse = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED

        if (hasFine || hasCoarse) {
            fetchDeviceGpsAndSync(forceUseAsPickup, showToast)
        } else {
            pendingForceCurrentPickup = forceUseAsPickup
            RiderRepository.onLocationPermissionDenied()
            try {
                permissionLauncher.launch(
                    arrayOf(
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION
                    )
                )
            } catch (_: Exception) {
            }
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            activeCancelSignal.value?.cancel()
            activeCancelSignal.value = null
        }
    }

    LaunchedEffect(Unit) {
        launch(Dispatchers.IO) {
            launch { RiderRepository.fetchVehicleCategories() }
            launch { RiderRepository.fetchWalletBalance() }
            launch { RiderRepository.fetchSavedPlaces() }
        }
        com.vaisentra.mobility.rider.fcm.RiderFcmManager.syncTokenIfAuthenticated(context)

        // Only auto-suggest GPS when user has NOT already selected a manual pickup (MAP_PIN / SEARCH_RESULT)
        if (!bookingDraft.isPickupManuallyLocked) {
            requestCurrentLocationWithPermission(forceUseAsPickup = false, showToast = false)
        } else {
            RiderRepository.refreshPickupAvailability(bookingDraft.pickupLat, bookingDraft.pickupLng)
        }
    }

    LaunchedEffect(
        bookingDraft.pickupLat,
        bookingDraft.pickupLng,
        bookingDraft.pickupSource
    ) {
        while (true) {
            delay(10_000L)
            val currentDraft = RiderRepository.bookingDraft.value
            if (currentDraft.hasValidPickup) {
                RiderRepository.refreshPickupAvailability(currentDraft.pickupLat, currentDraft.pickupLng)
            } else {
                val gps = RiderRepository.liveDeviceLocation.value
                if (gps != null && NativeLocationEvaluator.isValidCoordinate(gps.latitude, gps.longitude)) {
                    RiderRepository.syncLiveLocationAndVehicles(gps.latitude, gps.longitude, forceUseAsPickup = false)
                }
            }
        }
    }

    val mapDisplayLat = when {
        NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng) -> bookingDraft.pickupLat
        liveDeviceLocation != null && NativeLocationEvaluator.isValidCoordinate(liveDeviceLocation!!.latitude, liveDeviceLocation!!.longitude) ->
            liveDeviceLocation!!.latitude
        else -> 0.0
    }
    val mapDisplayLng = when {
        NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng) -> bookingDraft.pickupLng
        liveDeviceLocation != null && NativeLocationEvaluator.isValidCoordinate(liveDeviceLocation!!.latitude, liveDeviceLocation!!.longitude) ->
            liveDeviceLocation!!.longitude
        else -> 0.0
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
    ) {
        // 1. Live Mapbox Map centered on selected pickup (or GPS suggestion) & nearby pilots
        MapboxLiveView(
            modifier = Modifier.fillMaxSize(),
            pickupLat = mapDisplayLat,
            pickupLng = mapDisplayLng,
            showRoute = false,
            pickupLabel = bookingDraft.pickupAddress.ifBlank { "Select Pickup" },
            nearbyVehicles = nearbyVehicles,
            onRecenterClicked = {
                requestCurrentLocationWithPermission(forceUseAsPickup = true, showToast = true)
            }
        )

        // 2. Top Floating Pill Bar, Pickup Controls & Destination Search
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 12.dp, start = 16.dp, end = 16.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Box(
                    modifier = Modifier
                        .weight(1f, fill = false)
                        .clip(RoundedCornerShape(16.dp))
                        .background(SurfaceElevated.copy(alpha = 0.92f))
                        .border(1.dp, BorderSubtle, RoundedCornerShape(16.dp))
                        .padding(horizontal = 12.dp, vertical = 9.dp)
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        Text(
                            text = "⚡ RiderGo",
                            color = TextWhite,
                            fontWeight = FontWeight.Bold,
                            fontSize = 14.sp,
                            maxLines = 1,
                            softWrap = false,
                            overflow = TextOverflow.Ellipsis
                        )
                        NeoBadge(text = "LIVE EV", backgroundColor = EmeraldGlow, textColor = EmeraldGreen)
                    }
                }

                Spacer(modifier = Modifier.weight(1f))

                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Box(
                        modifier = Modifier
                            .size(40.dp)
                            .clip(CircleShape)
                            .background(SurfaceElevated.copy(alpha = 0.92f))
                            .border(1.dp, CrimsonRed.copy(alpha = 0.4f), CircleShape)
                            .clickable { DialogController.show(RiderPopupType.SOS_112) },
                        contentAlignment = Alignment.Center
                    ) {
                        Text(text = "🚨", fontSize = 18.sp)
                    }

                    Box(
                        modifier = Modifier
                            .clip(RoundedCornerShape(20.dp))
                            .background(SurfaceElevated.copy(alpha = 0.92f))
                            .border(1.dp, BorderSubtle, RoundedCornerShape(20.dp))
                            .clickable { onNavigate("wallet_hub") }
                            .padding(horizontal = 12.dp, vertical = 9.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(
                            text = wallet?.displayBalanceRupees?.let { "👛 ₹${it.toInt()}" } ?: "👛 --",
                            color = EmeraldGreen,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            softWrap = false,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(10.dp))

            // 2B. Dedicated User-Controlled Pickup Card (distinct from Destination)
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(18.dp))
                    .background(SurfaceElevated.copy(alpha = 0.95f))
                    .border(
                        1.dp,
                        if (bookingDraft.hasValidPickup) EmeraldGreen.copy(alpha = 0.5f) else AmberGold.copy(alpha = 0.6f),
                        RoundedCornerShape(18.dp)
                    )
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(if (bookingDraft.hasValidPickup) EmeraldGreen else AmberGold)
                    )
                    Column(modifier = Modifier.weight(1f)) {
                        val pickupSummaryText = when {
                            bookingDraft.hasValidPickup -> bookingDraft.pickupAddress
                            !pickupStatusMessage.isNullOrBlank() -> pickupStatusMessage!!
                            else -> "Select pickup location"
                        }
                        Text(
                            text = "Pickup: $pickupSummaryText",
                            color = TextWhite,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        val nearbyText = when {
                            !bookingDraft.hasValidPickup -> "Choose on map, search, or use GPS"
                            pickupServiceability?.serviceable == false -> "Service not active at selected pickup"
                            pickupServiceability?.serviceable == true && nearbyVehicles.isNotEmpty() ->
                                "${nearbyVehicles.size} eligible EV Pilots nearby"
                            pickupServiceability?.serviceable == true -> "Locality active • checking nearby pilots"
                            else -> "Checking pickup serviceability..."
                        }
                        Text(
                            text = nearbyText,
                            color = when {
                                pickupServiceability?.serviceable == false -> CrimsonRed
                                pickupServiceability?.serviceable == true && nearbyVehicles.isNotEmpty() -> ElectricCyan
                                else -> TextMuted
                            },
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    NeoBadge(
                        text = pickupSourceBadgeLabel(bookingDraft.pickupSource),
                        backgroundColor = if (bookingDraft.hasValidPickup) EmeraldGlow else SurfaceDark,
                        textColor = if (bookingDraft.hasValidPickup) EmeraldGreen else AmberGold
                    )
                }

                PickupActionRow(
                    onSearchPickup = { onNavigate("pickup_picker") },
                    onChooseOnMap = { onNavigate("pickup_map_picker") },
                    onUseCurrentLocation = {
                        requestCurrentLocationWithPermission(forceUseAsPickup = true, showToast = true)
                    }
                )
            }

            Spacer(modifier = Modifier.height(10.dp))

            // 3. Destination Search Bar (strictly distinct from Pickup)
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(20.dp))
                    .background(SurfaceElevated.copy(alpha = 0.95f))
                    .border(1.5.dp, BorderFocus, RoundedCornerShape(20.dp))
                    .clickable { onNavigate("destination_search") }
                    .padding(14.dp)
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp)
                ) {
                    Box(
                        modifier = Modifier
                            .size(36.dp)
                            .clip(CircleShape)
                            .background(SapphireGlow),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(text = "🔍", fontSize = 16.sp)
                    }
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = "Where are you going?",
                            color = TextWhite,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        Spacer(modifier = Modifier.height(2.dp))
                        Text(
                            text = if (bookingDraft.destinationAddress.isNotBlank()) {
                                "Drop: ${bookingDraft.destinationAddress}"
                            } else {
                                "Enter drop destination, landmark or village"
                            },
                            color = ElectricCyan,
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Text(
                        text = "Go →",
                        color = ElectricCyan,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        // 4. Route-first fare entry: never expose a category or base fare before both
        // locations are confirmed. The fare matrix fetches route-specific prices.
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.BottomCenter)
                // Keep the primary trip action above Android's gesture/three-button navigation area.
                .navigationBarsPadding()
                .clip(RoundedCornerShape(topStart = 26.dp, topEnd = 26.dp))
                .background(SurfaceElevated.copy(alpha = 0.96f))
                .border(1.dp, BorderSubtle, RoundedCornerShape(topStart = 26.dp, topEnd = 26.dp))
                .padding(horizontal = 18.dp, vertical = 14.dp)
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Box(
                    modifier = Modifier
                        .width(38.dp)
                        .height(4.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(BorderSubtle)
                        .align(Alignment.CenterHorizontally)
                )
                Text(text = "Trip Fare Preview", color = TextWhite, fontSize = 16.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1)
                Text(
                    text = when {
                        !bookingDraft.hasValidPickup ->
                            "Choose a pickup location first. Vehicle categories and fares stay hidden until the trip route is complete."
                        !bookingDraft.hasValidDestination ->
                            "Search and confirm your destination. We will calculate road kilometres first, then show available vehicle categories, passenger capacity and route fares."
                        else ->
                            "Pickup and destination are confirmed. Open the route summary to view road distance and each available vehicle's backend-calculated fare and capacity."
                    },
                    color = TextMuted,
                    fontSize = 12.sp
                )
                val nextAction = when {
                    !bookingDraft.hasValidPickup -> "Choose Pickup"
                    !bookingDraft.hasValidDestination -> "Search Destination"
                    else -> "View Distance & Fares"
                }
                val nextRoute = when {
                    !bookingDraft.hasValidPickup -> "pickup_picker"
                    !bookingDraft.hasValidDestination -> "destination_search"
                    else -> "fare_matrix"
                }
                NeoButton(
                    text = nextAction,
                    onClick = { onNavigate(nextRoute) },
                    modifier = Modifier.fillMaxWidth(),
                    backgroundColor = SapphirePrimary
                )
                if (bookingDraft.hasCompleteTrip) {
                    Text(
                        text = "Multi-Stop →",
                        color = ElectricCyan,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.align(Alignment.End).clickable { onNavigate("multi_stop") }
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PickupActionRow(
    onSearchPickup: () -> Unit,
    onChooseOnMap: () -> Unit,
    onUseCurrentLocation: () -> Unit
) {
    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        PickupActionChip(label = "Search Pickup", onClick = onSearchPickup)
        PickupActionChip(label = "Choose on Map", onClick = onChooseOnMap)
        PickupActionChip(label = "Use Current GPS", accent = true, onClick = onUseCurrentLocation)
    }
}

@Composable
private fun PickupActionChip(
    label: String,
    accent: Boolean = false,
    onClick: () -> Unit
) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(14.dp))
            .background(if (accent) SapphirePrimary.copy(alpha = 0.25f) else SurfaceCard)
            .border(1.dp, if (accent) ElectricCyan.copy(alpha = 0.7f) else BorderSubtle, RoundedCornerShape(14.dp))
            .clickable { onClick() }
            .padding(horizontal = 10.dp, vertical = 6.dp)
    ) {
        Text(
            text = label,
            color = if (accent) ElectricCyan else TextWhite,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            softWrap = false
        )
    }
}

// =============================================================================
// SCREEN 7B: USER-CONTROLLED PICKUP LOCATION PICKER (CURRENT GPS / MAP PIN / SEARCH)
// =============================================================================
@Composable
fun PickupSelectionScreen(
    initialMode: String = "SEARCH",
    onBack: () -> Unit,
    onNavigate: (String) -> Unit
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val liveDeviceLocation by RiderRepository.liveDeviceLocation.collectAsState()
    val pickupStatusMessage by RiderRepository.pickupStatusMessage.collectAsState()

    var activeMode by remember(initialMode) { mutableStateOf(initialMode.uppercase(Locale.US)) }
    var searchQuery by remember { mutableStateOf("") }
    var selectedPlaceType by remember { mutableStateOf("ALL") }
    var sessionToken by remember { mutableStateOf(UUID.randomUUID().toString()) }
    var searchResults by remember { mutableStateOf<List<MapSearchResult>>(emptyList()) }
    var isSearching by remember { mutableStateOf(false) }
    var isResolving by remember { mutableStateOf(false) }
    var isConfirming by remember { mutableStateOf(false) }
    var reverseGeocodeJob by remember { mutableStateOf<Job?>(null) }

    val startLat = when {
        NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng) -> bookingDraft.pickupLat
        liveDeviceLocation != null && NativeLocationEvaluator.isValidCoordinate(liveDeviceLocation!!.latitude, liveDeviceLocation!!.longitude) ->
            liveDeviceLocation!!.latitude
        else -> 0.0
    }
    val startLng = when {
        NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng) -> bookingDraft.pickupLng
        liveDeviceLocation != null && NativeLocationEvaluator.isValidCoordinate(liveDeviceLocation!!.latitude, liveDeviceLocation!!.longitude) ->
            liveDeviceLocation!!.longitude
        else -> 0.0
    }

    var candidateLat by remember { mutableDoubleStateOf(startLat) }
    var candidateLng by remember { mutableDoubleStateOf(startLng) }
    var candidateAddress by remember {
        mutableStateOf(
            if (bookingDraft.hasValidPickup) bookingDraft.pickupAddress else ""
        )
    }
    var candidateSource by remember {
        mutableStateOf(
            if (activeMode == "MAP") PickupSource.MAP_PIN else PickupSource.SEARCH_RESULT
        )
    }
    var isReverseGeocoding by remember { mutableStateOf(false) }
    var reverseGeocodeError by remember { mutableStateOf<String?>(null) }

    var focusLat by remember { mutableStateOf<Double?>(null) }
    var focusLng by remember { mutableStateOf<Double?>(null) }
    var focusTrigger by remember { mutableIntStateOf(0) }

    val activeCancelSignal = remember { mutableStateOf<CancellationSignal?>(null) }

    fun resolveCenterAddress(lat: Double, lng: Double, source: PickupSource = PickupSource.MAP_PIN) {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) return
        candidateLat = lat
        candidateLng = lng
        candidateSource = source
        isReverseGeocoding = true
        reverseGeocodeError = null
        reverseGeocodeJob?.cancel()
        reverseGeocodeJob = scope.launch {
            if (source == PickupSource.MAP_PIN) {
                delay(250)
            }
            val res = withContext(Dispatchers.IO) {
                RiderRepository.reverseGeocodeCoordinates(lat, lng)
            }
            if (candidateLat == lat && candidateLng == lng) {
                isReverseGeocoding = false
                res.onSuccess { addr ->
                    candidateAddress = addr
                    reverseGeocodeError = null
                }.onFailure { err ->
                    candidateAddress = String.format(Locale.US, "Selected Location (%.4f, %.4f)", lat, lng)
                    reverseGeocodeError = err.message ?: "Address lookup unavailable; exact coordinates preserved."
                }
            }
        }
    }

    val fetchCurrentLocationIntoPicker: () -> Unit = remember(context) {
        {
            val outcome = requestSingleDeviceGpsSample(
                context = context,
                activeCancelSignal = activeCancelSignal,
                onPermissionMissing = {
                    RiderRepository.onLocationPermissionDenied()
                    DialogController.showToast("Location permission denied. Choose on map or search pickup.")
                },
                onProvidersUnavailable = {
                    RiderRepository.onGpsUnavailable()
                    DialogController.showToast("GPS unavailable. Turn ON location, or search/pick on map.")
                },
                onSampleResolved = { sample ->
                    focusLat = sample.latitude
                    focusLng = sample.longitude
                    focusTrigger++
                    resolveCenterAddress(sample.latitude, sample.longitude, PickupSource.CURRENT_LOCATION)
                    activeMode = "MAP"
                }
            )
            if (outcome == GpsFixRequestOutcome.REQUESTED) {
                DialogController.showToast("Fetching current GPS location...")
            }
        }
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        val granted = grants[Manifest.permission.ACCESS_FINE_LOCATION] == true ||
            grants[Manifest.permission.ACCESS_COARSE_LOCATION] == true
        if (granted) {
            fetchCurrentLocationIntoPicker()
        } else {
            RiderRepository.onLocationPermissionDenied()
            DialogController.showToast("Location permission denied. Search pickup or pan map pin.")
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            activeCancelSignal.value?.cancel()
            activeCancelSignal.value = null
        }
    }

    LaunchedEffect(searchQuery, selectedPlaceType, activeMode) {
        if (activeMode != "SEARCH") return@LaunchedEffect
        val trimmed = searchQuery.trim()
        if (trimmed.length >= 2) {
            isSearching = true
            delay(280L)
            val proxLat = candidateLat.takeIf { NativeLocationEvaluator.isValidCoordinate(it, candidateLng) }
            val proxLng = candidateLng.takeIf { proxLat != null }
            searchResults = withContext(Dispatchers.IO) {
                RiderRepository.suggestPlaces(
                    query = trimmed,
                    sessionToken = sessionToken,
                    proximityLat = proxLat,
                    proximityLng = proxLng,
                    placeType = selectedPlaceType.takeIf { it != "ALL" }
                )
            }
            isSearching = false
        } else {
            searchResults = emptyList()
            isSearching = false
        }
    }

    fun selectSearchPlaceForConfirmation(place: MapSearchResult) {
        if (isResolving) return
        scope.launch {
            val resolved = if (place.requiresRetrieve || !place.hasValidCoordinates) {
                if (place.mapboxId.isBlank()) {
                    DialogController.showToast("Coordinates unavailable for this search result.")
                    return@launch
                }
                isResolving = true
                val fetched = withContext(Dispatchers.IO) {
                    RiderRepository.retrievePlaceDetails(place.mapboxId, sessionToken)
                }
                isResolving = false
                if (fetched == null || !fetched.hasValidCoordinates) {
                    DialogController.showToast("Could not resolve coordinates for selected place.")
                    return@launch
                }
                fetched
            } else {
                place
            }
            candidateLat = resolved.latitude
            candidateLng = resolved.longitude
            candidateAddress = resolved.fullAddress.ifBlank { resolved.name }
            candidateSource = PickupSource.SEARCH_RESULT
            reverseGeocodeError = null
            focusLat = resolved.latitude
            focusLng = resolved.longitude
            focusTrigger++
            sessionToken = UUID.randomUUID().toString()
            activeMode = "MAP"
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(SurfaceElevated)
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            NeoHeader(
                title = "Select Pickup Location",
                subtitle = "GPS, Map Pin, or Search any village, road or landmark",
                onBack = onBack
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                val tabs = listOf(
                    "SEARCH" to "Search Pickup",
                    "MAP" to "Choose on Map"
                )
                tabs.forEach { (modeKey, label) ->
                    val selected = activeMode == modeKey
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(12.dp))
                            .background(if (selected) SapphirePrimary else SurfaceCard)
                            .border(1.dp, if (selected) BorderFocus else BorderSubtle, RoundedCornerShape(12.dp))
                            .clickable { activeMode = modeKey }
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(
                            text = label,
                            color = if (selected) TextWhite else TextMuted,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            softWrap = false
                        )
                    }
                }
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(12.dp))
                        .background(EmeraldGlow)
                        .border(1.dp, EmeraldGreen.copy(alpha = 0.6f), RoundedCornerShape(12.dp))
                        .clickable {
                            val hasFine = ContextCompat.checkSelfPermission(
                                context, Manifest.permission.ACCESS_FINE_LOCATION
                            ) == PackageManager.PERMISSION_GRANTED
                            val hasCoarse = ContextCompat.checkSelfPermission(
                                context, Manifest.permission.ACCESS_COARSE_LOCATION
                            ) == PackageManager.PERMISSION_GRANTED
                            if (hasFine || hasCoarse) {
                                fetchCurrentLocationIntoPicker()
                            } else {
                                RiderRepository.onLocationPermissionDenied()
                                try {
                                    permissionLauncher.launch(
                                        arrayOf(
                                            Manifest.permission.ACCESS_FINE_LOCATION,
                                            Manifest.permission.ACCESS_COARSE_LOCATION
                                        )
                                    )
                                } catch (_: Exception) { }
                            }
                        }
                        .padding(vertical = 10.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = "Use GPS",
                        color = EmeraldGreen,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }

            if (!pickupStatusMessage.isNullOrBlank()) {
                Text(
                    text = pickupStatusMessage!!,
                    color = AmberGold,
                    fontSize = 11.sp
                )
            }
        }

        if (activeMode == "MAP") {
            Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                MapboxPinPickerView(
                    modifier = Modifier.fillMaxSize(),
                    initialLat = if (NativeLocationEvaluator.isValidCoordinate(candidateLat, candidateLng)) candidateLat else startLat,
                    initialLng = if (NativeLocationEvaluator.isValidCoordinate(candidateLat, candidateLng)) candidateLng else startLng,
                    focusLat = focusLat,
                    focusLng = focusLng,
                    focusTrigger = focusTrigger,
                    onCameraCenterMoved = { lat, lng ->
                        candidateLat = lat
                        candidateLng = lng
                        candidateSource = PickupSource.MAP_PIN
                    },
                    onCameraIdleAtCenter = { lat, lng ->
                        resolveCenterAddress(lat, lng, candidateSource)
                    },
                    onRecenterClicked = { fetchCurrentLocationIntoPicker() }
                )

                Box(
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = 12.dp)
                        .clip(RoundedCornerShape(16.dp))
                        .background(SurfaceDark.copy(alpha = 0.9f))
                        .border(1.dp, BorderSubtle, RoundedCornerShape(16.dp))
                        .padding(horizontal = 12.dp, vertical = 6.dp)
                ) {
                    Text(
                        text = "Pan & zoom map to position pickup pin",
                        color = TextWhite,
                        fontSize = 11.sp
                    )
                }
            }

            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(SurfaceElevated)
                    .border(1.dp, BorderSubtle)
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                val hasValidCandidate = NativeLocationEvaluator.isValidCoordinate(candidateLat, candidateLng)
                Text(
                    text = if (isReverseGeocoding) "Resolving street & locality..." else "Selected Pickup Pin (${pickupSourceBadgeLabel(candidateSource)})",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold
                )
                Text(
                    text = when {
                        candidateAddress.isNotBlank() -> candidateAddress
                        hasValidCandidate -> String.format(Locale.US, "Coordinates: %.5f, %.5f", candidateLat, candidateLng)
                        else -> "Pan map or search a location to select pickup"
                    },
                    color = TextWhite,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
                reverseGeocodeError?.let {
                    Text(text = it, color = AmberGold, fontSize = 11.sp)
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    NeoButton(
                        text = "Cancel",
                        onClick = onBack,
                        modifier = Modifier.weight(1f),
                        backgroundColor = SurfaceCard
                    )
                    NeoButton(
                        text = if (isConfirming) "Saving..." else "Confirm Pickup",
                        enabled = hasValidCandidate && !isConfirming && !isReverseGeocoding,
                        onClick = {
                            if (!hasValidCandidate || isConfirming) return@NeoButton
                            scope.launch {
                                isConfirming = true
                                val res = withContext(Dispatchers.IO) {
                                    RiderRepository.confirmPickupSelection(
                                        lat = candidateLat,
                                        lng = candidateLng,
                                        address = candidateAddress.ifBlank { null },
                                        source = if (candidateSource == PickupSource.UNSET) PickupSource.MAP_PIN else candidateSource
                                    )
                                }
                                isConfirming = false
                                res.onSuccess {
                                    onBack()
                                }.onFailure { err ->
                                    DialogController.showToast(err.message ?: "Unable to confirm pickup location.")
                                }
                            }
                        },
                        modifier = Modifier.weight(1.4f),
                        backgroundColor = SapphirePrimary
                    )
                }
            }
        } else {
            Column(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                OutlinedTextField(
                    value = searchQuery,
                    onValueChange = { searchQuery = it },
                    placeholder = { Text("Search pickup address, landmark, road, village, city...", color = TextDim, fontSize = 13.sp) },
                    singleLine = true,
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedContainerColor = SurfaceElevated,
                        unfocusedContainerColor = SurfaceElevated,
                        focusedBorderColor = BorderFocus,
                        unfocusedBorderColor = BorderSubtle,
                        focusedTextColor = TextWhite,
                        unfocusedTextColor = TextWhite
                    ),
                    modifier = Modifier.fillMaxWidth()
                )

                val filters = listOf(
                    "ALL" to "All",
                    "HOSPITAL" to "Hospital",
                    "VILLAGE" to "Village",
                    "PINCODE" to "Pincode",
                    "SHOP" to "Shop",
                    "LANDMARK" to "Landmark"
                )
                LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    items(filters, key = { it.first }) { (typeKey, label) ->
                        val isSel = selectedPlaceType == typeKey
                        Box(
                            modifier = Modifier
                                .clip(RoundedCornerShape(14.dp))
                                .background(if (isSel) SapphirePrimary else SurfaceElevated)
                                .border(1.dp, if (isSel) BorderFocus else BorderSubtle, RoundedCornerShape(14.dp))
                                .clickable { selectedPlaceType = typeKey }
                                .padding(horizontal = 12.dp, vertical = 6.dp)
                        ) {
                            Text(
                                text = label,
                                color = if (isSel) TextWhite else TextMuted,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold
                            )
                        }
                    }
                }

                if (isSearching || isResolving) {
                    Text(
                        text = if (isResolving) "Resolving coordinates for map preview..." else "Searching locations...",
                        color = ElectricCyan,
                        fontSize = 11.sp
                    )
                }

                LazyColumn(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    if (searchResults.isNotEmpty()) {
                        items(searchResults, key = { it.stableResultKey() }) { place ->
                            NeoCard(
                                modifier = Modifier.clickable(enabled = !isResolving) {
                                    selectSearchPlaceForConfirmation(place)
                                },
                                cornerRadius = 14.dp
                            ) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                                ) {
                                    Text(text = "🟢", fontSize = 16.sp)
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text(
                                            text = place.name,
                                            color = TextWhite,
                                            fontSize = 13.sp,
                                            fontWeight = FontWeight.Bold,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis
                                        )
                                        Text(
                                            text = place.fullAddress,
                                            color = ElectricCyan,
                                            fontSize = 11.sp,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis
                                        )
                                    }
                                    Text(
                                        text = "Preview →",
                                        color = EmeraldGreen,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold
                                    )
                                }
                            }
                        }
                    } else if (searchQuery.trim().length >= 2 && !isSearching) {
                        item(key = "strict_pickup_lookup") {
                            NeoCard(
                                modifier = Modifier.clickable(enabled = !isResolving) {
                                    scope.launch {
                                        isResolving = true
                                        val strictRes = withContext(Dispatchers.IO) {
                                            RiderRepository.resolveDestinationCoordinatesStrict(
                                                address = searchQuery.trim(),
                                                proximityLat = startLat.takeIf { NativeLocationEvaluator.isValidCoordinate(it, startLng) },
                                                proximityLng = startLng.takeIf { NativeLocationEvaluator.isValidCoordinate(startLat, it) }
                                            )
                                        }
                                        isResolving = false
                                        strictRes.onSuccess { place ->
                                            selectSearchPlaceForConfirmation(place)
                                        }.onFailure { err ->
                                            DialogController.showToast(err.message ?: "Location not found.")
                                        }
                                    }
                                },
                                cornerRadius = 14.dp
                            ) {
                                Text(
                                    text = "Locate \"${searchQuery.trim()}\" on Map →",
                                    color = ElectricCyan,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.Bold
                                )
                            }
                        }
                    } else {
                        item(key = "search_pickup_hint") {
                            Text(
                                text = "Type at least 2 characters to search any pickup address, village, landmark, or pincode — or switch to Choose on Map.",
                                color = TextMuted,
                                fontSize = 12.sp
                            )
                        }
                    }
                }
            }
        }
    }
}

// =============================================================================
// SCREEN 8: DESTINATION SEARCH WITH MAPBOX SEARCH BOX AUTOCOMPLETE + RETRIEVE
// =============================================================================
@Composable
fun DestinationSearchScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val focusManager = LocalFocusManager.current
    val keyboardController = LocalSoftwareKeyboardController.current
    var query by remember { mutableStateOf("") }
    var selectedPlaceType by remember { mutableStateOf("ALL") }
    var sessionToken by remember { mutableStateOf(UUID.randomUUID().toString()) }
    val savedPlaces by RiderRepository.savedPlaces.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var searchResults by remember { mutableStateOf<List<MapSearchResult>>(emptyList()) }
    var isSearching by remember { mutableStateOf(false) }
    var isRetrieving by remember { mutableStateOf(false) }
    var voiceSearchError by remember { mutableStateOf<String?>(null) }
    var voiceLanguage by remember { mutableStateOf("hi-IN") }

    val voiceSearchLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { activityResult ->
        val spokenText = if (activityResult.resultCode == android.app.Activity.RESULT_OK) {
            activityResult.data
                ?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
                ?.firstOrNull()
                ?.trim()
        } else {
            null
        }
        if (!spokenText.isNullOrBlank()) {
            query = spokenText
            voiceSearchError = null
            sessionToken = UUID.randomUUID().toString()
        } else if (activityResult.resultCode == android.app.Activity.RESULT_OK) {
            voiceSearchError = "Voice could not be understood. Please try again."
        }
    }

    fun startVoiceDestinationSearch() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, voiceLanguage)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, voiceLanguage)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5)
            putExtra(
                RecognizerIntent.EXTRA_PROMPT,
                if (voiceLanguage == "hi-IN") "बोलकर गंतव्य खोजें" else "Speak your destination"
            )
        }
        try {
            voiceSearchLauncher.launch(intent)
        } catch (_: ActivityNotFoundException) {
            voiceSearchError = "Voice search is unavailable on this device."
        } catch (_: Exception) {
            voiceSearchError = "Could not start voice search. Please type the destination."
        }
    }

    val placeTypeFilters = listOf(
        "ALL" to "All",
        "HOSPITAL" to "Hospital",
        "VILLAGE" to "Village",
        "PINCODE" to "Pincode",
        "SHOP" to "Shop",
        "LANDMARK" to "Landmark"
    )

    LaunchedEffect(query, selectedPlaceType) {
        val trimmed = query.trim()
        if (trimmed.length >= 2) {
            isSearching = true
            delay(280L)
            val hasProx = NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng)
            searchResults = withContext(Dispatchers.IO) {
                RiderRepository.suggestPlaces(
                    query = trimmed,
                    sessionToken = sessionToken,
                    proximityLat = if (hasProx) bookingDraft.pickupLat else null,
                    proximityLng = if (hasProx) bookingDraft.pickupLng else null,
                    placeType = selectedPlaceType.takeIf { it != "ALL" }
                )
            }
            isSearching = false
        } else {
            searchResults = emptyList()
            isSearching = false
        }
    }

    fun commitPlaceSelection(place: MapSearchResult) {
        if (isRetrieving) return
        scope.launch {
            val resolved = if (place.requiresRetrieve || !place.hasValidCoordinates) {
                if (place.mapboxId.isBlank()) {
                    DialogController.showToast("Coordinates unavailable for selected place.")
                    return@launch
                }
                isRetrieving = true
                val retrieved = withContext(Dispatchers.IO) {
                    RiderRepository.retrievePlaceDetails(place.mapboxId, sessionToken)
                }
                isRetrieving = false
                if (retrieved == null || !retrieved.hasValidCoordinates) {
                    DialogController.showToast("Could not retrieve verified coordinates for this place.")
                    return@launch
                }
                retrieved
            } else {
                place
            }

            if (!resolved.hasValidCoordinates) {
                DialogController.showToast("Invalid destination coordinates. Please choose another place.")
                return@launch
            }
            if (!bookingDraft.hasValidPickup) {
                DialogController.showToast("Please select a pickup location first.")
                onNavigate("pickup_picker")
                return@launch
            }
            RiderRepository.updateDestination(resolved.fullAddress.ifBlank { resolved.name }, resolved.latitude, resolved.longitude)
            sessionToken = UUID.randomUUID().toString()
            onNavigate("fare_matrix")
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Where To?",
            subtitle = "OpenStreetMap + Verified Local Places",
            onBack = { onNavigate("map_home") }
        )
        Spacer(modifier = Modifier.height(10.dp))

        Box(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(18.dp))
                .background(SurfaceElevated)
                .border(1.dp, BorderSubtle, RoundedCornerShape(18.dp))
                .padding(14.dp)
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(modifier = Modifier.size(10.dp).clip(CircleShape).background(if (bookingDraft.hasValidPickup) EmeraldGreen else AmberGold))
                    Spacer(modifier = Modifier.width(12.dp))
                    Text(
                        text = "Pickup: ${bookingDraft.pickupAddress.ifBlank { "Not set — tap Change" }}",
                        color = if (bookingDraft.hasValidPickup) TextWhite else AmberGold,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    Spacer(modifier = Modifier.width(8.dp))
                    Text(
                        text = "Change",
                        color = ElectricCyan,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.clickable { onNavigate("pickup_picker") }
                    )
                }

                HorizontalDivider(color = BorderSubtle, thickness = 1.dp)

                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(modifier = Modifier.size(10.dp).clip(CircleShape).background(CrimsonRed))
                    Spacer(modifier = Modifier.width(12.dp))
                    OutlinedTextField(
                        value = query,
                        onValueChange = { query = it },
                        placeholder = {
                            Text(
                                text = "Enter drop landmark, village, hospital, pincode...",
                                color = TextDim,
                                fontSize = 13.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                        },
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedContainerColor = Color.Transparent,
                            unfocusedContainerColor = Color.Transparent,
                            focusedBorderColor = Color.Transparent,
                            unfocusedBorderColor = Color.Transparent,
                            focusedTextColor = TextWhite,
                            unfocusedTextColor = TextWhite
                        ),
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(
                            onSearch = {
                                focusManager.clearFocus()
                                keyboardController?.hide()
                            }
                        ),
                        modifier = Modifier.weight(1f)
                    )
                    Box(
                        modifier = Modifier
                            .clip(RoundedCornerShape(10.dp))
                            .background(SurfaceElevated)
                            .clickable {
                                voiceLanguage = if (voiceLanguage == "hi-IN") "en-IN" else "hi-IN"
                                voiceSearchError = null
                            }
                            .padding(horizontal = 8.dp, vertical = 10.dp)
                    ) {
                        Text(
                            text = if (voiceLanguage == "hi-IN") "हि" else "EN",
                            color = ElectricCyan,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold
                        )
                    }
                    Box(
                        modifier = Modifier
                            .size(40.dp)
                            .clip(CircleShape)
                            .background(SapphireGlow)
                            .clickable { startVoiceDestinationSearch() }
                            .semantics { contentDescription = "Search destination by voice" },
                        contentAlignment = Alignment.Center
                    ) {
                        Text(text = "🎙️", fontSize = 18.sp)
                    }
                    if (query.isNotEmpty()) {
                        Text(
                            text = "✕",
                            color = TextMuted,
                            fontSize = 14.sp,
                            modifier = Modifier
                                .clickable {
                                    query = ""
                                    sessionToken = UUID.randomUUID().toString()
                                }
                                .padding(horizontal = 8.dp)
                        )
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(10.dp))

        // Place-type filter chips
        LazyRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            items(placeTypeFilters, key = { it.first }) { (typeKey, label) ->
                val isSelected = selectedPlaceType == typeKey
                Box(
                    modifier = Modifier
                        .clip(RoundedCornerShape(16.dp))
                        .background(if (isSelected) SapphirePrimary else SurfaceElevated)
                        .border(1.dp, if (isSelected) BorderFocus else BorderSubtle, RoundedCornerShape(16.dp))
                        .clickable { selectedPlaceType = typeKey }
                        .padding(horizontal = 12.dp, vertical = 6.dp)
                ) {
                    Text(
                        text = label,
                        color = if (isSelected) TextWhite else TextMuted,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        Text(
            text = voiceSearchError ?: "Map data © OpenStreetMap contributors • Geoapify",
            color = if (voiceSearchError != null) AmberGold else TextMuted,
            fontSize = 10.sp,
            modifier = Modifier.fillMaxWidth()
        )
        Spacer(modifier = Modifier.height(10.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = if (query.trim().length < 2) "Saved Places" else "Matching local places",
                color = TextMuted,
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            if (isSearching || isRetrieving) {
                Text(
                    text = if (isRetrieving) "Resolving pin..." else "Searching...",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    maxLines = 1,
                    softWrap = false
                )
            }
        }
        Spacer(modifier = Modifier.height(10.dp))

        LazyColumn(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            if (query.trim().length >= 2) {
                if (searchResults.isNotEmpty()) {
                    items(searchResults, key = { it.stableResultKey() }) { place ->
                        NeoCard(
                            modifier = Modifier.clickable(enabled = !isRetrieving) {
                                commitPlaceSelection(place)
                            },
                            cornerRadius = 14.dp
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp)
                            ) {
                                Text(text = "📍", fontSize = 18.sp)
                                Column(modifier = Modifier.weight(1f)) {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                                    ) {
                                        Text(
                                            text = place.name,
                                            color = TextWhite,
                                            fontSize = 13.sp,
                                            fontWeight = FontWeight.Bold,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            modifier = Modifier.weight(1f, fill = false)
                                        )
                                        if (place.isVerified) {
                                            NeoBadge(
                                                text = "VERIFIED",
                                                backgroundColor = EmeraldGlow,
                                                textColor = EmeraldGreen
                                            )
                                        }
                                    }
                                    Spacer(modifier = Modifier.height(2.dp))
                                    Text(
                                        text = place.fullAddress.ifBlank {
                                            listOfNotNull(place.city, place.district, place.state, place.pincode)
                                                .joinToString(", ")
                                        },
                                        color = ElectricCyan,
                                        fontSize = 11.sp,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Spacer(modifier = Modifier.height(4.dp))
                                    Row(
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        NeoBadge(
                                            text = place.placeType?.ifBlank { "LANDMARK" }?.uppercase(Locale.US) ?: "LANDMARK",
                                            backgroundColor = SapphireGlow,
                                            textColor = ElectricCyan
                                        )
                                        place.distanceKm?.let { km ->
                                            Text(
                                                text = "${String.format(Locale.US, "%.1f", km)} km",
                                                color = TextMuted,
                                                fontSize = 10.sp,
                                                maxLines = 1,
                                                softWrap = false
                                            )
                                        }
                                    }
                                }
                                Text(
                                    text = "Select →",
                                    color = EmeraldGreen,
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                        }
                    }
                } else if (!isSearching) {
                    item(key = "manual_strict_lookup") {
                        NeoCard(
                            modifier = Modifier.clickable(enabled = !isRetrieving) {
                                scope.launch {
                                    isRetrieving = true
                                    val resolved = withContext(Dispatchers.IO) {
                                        RiderRepository.resolveDestinationCoordinatesStrict(
                                            address = query.trim(),
                                            proximityLat = bookingDraft.pickupLat,
                                            proximityLng = bookingDraft.pickupLng
                                        )
                                    }
                                    isRetrieving = false
                                    resolved.onSuccess { place ->
                                        commitPlaceSelection(place)
                                    }.onFailure { err ->
                                        DialogController.showToast(err.message ?: "Unable to verify destination coordinates.")
                                    }
                                }
                            },
                            cornerRadius = 14.dp
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp)
                            ) {
                                Text(text = "🧭", fontSize = 18.sp)
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = "Search landmark: \"${query.trim()}\"",
                                        color = TextWhite,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Text(
                                        text = "Verify exact GPS coordinates & calculate fare",
                                        color = ElectricCyan,
                                        fontSize = 11.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                                Text(
                                    text = "Go →",
                                    color = EmeraldGreen,
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                        }
                    }
                }
            } else {
                if (savedPlaces.isEmpty()) {
                    item(key = "empty_saved_places") {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = "No saved places found.\nSearch destination above to plan your ride.",
                                color = TextMuted,
                                fontSize = 12.sp,
                                textAlign = TextAlign.Center
                            )
                        }
                    }
                } else {
                    items(savedPlaces, key = { it.id }) { place ->
                        NeoCard(
                            modifier = Modifier.clickable {
                                if (!NativeLocationEvaluator.isValidCoordinate(place.latitude, place.longitude)) {
                                    DialogController.showToast("Saved place coordinates are invalid.")
                                    return@clickable
                                }
                                if (!bookingDraft.hasValidPickup) {
                                    DialogController.showToast("Please select a pickup location first.")
                                    onNavigate("pickup_picker")
                                    return@clickable
                                }
                                RiderRepository.updateDestination(place.address, place.latitude, place.longitude)
                                onNavigate("fare_matrix")
                            },
                            cornerRadius = 14.dp
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(12.dp)
                            ) {
                                Box(
                                    modifier = Modifier
                                        .size(38.dp)
                                        .clip(CircleShape)
                                        .background(SapphireGlow),
                                    contentAlignment = Alignment.Center
                                ) {
                                    Text(
                                        text = when (place.tag.uppercase(Locale.US)) {
                                            "HOME" -> "🏠"
                                            "WORK" -> "💼"
                                            "AIRPORT" -> "✈️"
                                            else -> "📍"
                                        },
                                        fontSize = 16.sp
                                    )
                                }
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = place.name,
                                        color = TextWhite,
                                        fontSize = 14.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Text(
                                        text = place.address,
                                        color = TextMuted,
                                        fontSize = 12.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                                Text(
                                    text = "Select →",
                                    color = ElectricCyan,
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    softWrap = false
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

// =============================================================================
// SCREEN 9: MULTI-STOP ROUTE ENGINE WITH DYNAMIC REORDERING & STRICT RESOLUTION
// =============================================================================
@Composable
fun MultiStopRouteScreen(
    onBack: (() -> Unit)? = null,
    onNavigate: (String) -> Unit
) {
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var destinationAddress by remember { mutableStateOf(bookingDraft.destinationAddress) }
    val waypoints = remember {
        mutableStateListOf<String>().apply {
            addAll(bookingDraft.stops.map { it.address }.filter { it.isNotBlank() })
        }
    }
    var isResolving by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Multi-Stop Planner",
            subtitle = "Up to 4 intermediate waypoints with waiting billing",
            onBack = { onBack?.invoke() ?: onNavigate("destination_search") }
        )
        Spacer(modifier = Modifier.height(14.dp))

        NeoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Text(
                    text = "Point A (Pickup) • ${pickupSourceBadgeLabel(bookingDraft.pickupSource)}",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = "Change Pickup",
                    color = EmeraldGreen,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onNavigate("pickup_picker") }
                )
            }
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = if (bookingDraft.hasValidPickup) {
                    "🟢 ${bookingDraft.pickupAddress}"
                } else {
                    "⚠️ Pickup not selected — tap Change Pickup"
                },
                color = if (bookingDraft.hasValidPickup) TextWhite else AmberGold,
                fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(SurfaceElevated)
                    .border(1.dp, BorderSubtle, RoundedCornerShape(12.dp))
                    .clickable { onNavigate("pickup_picker") }
                    .padding(12.dp)
            )
            Spacer(modifier = Modifier.height(10.dp))

            Text(
                text = "INTERMEDIATE WAYPOINTS (${waypoints.size}/4)",
                color = ElectricCyan,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold
            )
            Spacer(modifier = Modifier.height(6.dp))

            if (waypoints.isEmpty()) {
                Text(
                    text = "No intermediate stops added yet. Tap below to add a waypoint.",
                    color = TextMuted,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(vertical = 6.dp)
                )
            }

            waypoints.forEachIndexed { index, stopText ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Box(modifier = Modifier.weight(1f)) {
                        NeoTextField(
                            value = stopText,
                            onValueChange = { waypoints[index] = it },
                            placeholder = "Enter Stop ${index + 1} landmark or address",
                            label = "Stop ${index + 1}",
                            leadingIcon = "🟡"
                        )
                    }
                    Spacer(modifier = Modifier.width(6.dp))

                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        if (index > 0) {
                            Box(
                                modifier = Modifier
                                    .size(24.dp)
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(SurfaceDark)
                                    .clickable {
                                        val temp = waypoints[index]
                                        waypoints[index] = waypoints[index - 1]
                                        waypoints[index - 1] = temp
                                    },
                                contentAlignment = Alignment.Center
                            ) { Text(text = "▲", color = ElectricCyan, fontSize = 10.sp) }
                        }
                        if (index < waypoints.size - 1) {
                            Box(
                                modifier = Modifier
                                    .size(24.dp)
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(SurfaceDark)
                                    .clickable {
                                        val temp = waypoints[index]
                                        waypoints[index] = waypoints[index + 1]
                                        waypoints[index + 1] = temp
                                    },
                                contentAlignment = Alignment.Center
                            ) { Text(text = "▼", color = ElectricCyan, fontSize = 10.sp) }
                        }
                    }

                    Spacer(modifier = Modifier.width(4.dp))
                    Box(
                        modifier = Modifier
                            .size(28.dp)
                            .clip(CircleShape)
                            .background(Color(0xFF3B151E))
                            .clickable { waypoints.removeAt(index) },
                        contentAlignment = Alignment.Center
                    ) { Text(text = "✕", color = CrimsonRed, fontSize = 12.sp, fontWeight = FontWeight.Bold) }
                }
            }

            if (waypoints.size < 4) {
                Spacer(modifier = Modifier.height(8.dp))
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(SurfaceElevated)
                        .border(1.dp, BorderSubtle, RoundedCornerShape(10.dp))
                        .clickable { waypoints.add("") }
                        .padding(vertical = 10.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = "+ Add Intermediate Stop (${4 - waypoints.size} remaining)",
                        color = ElectricCyan,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            }

            Spacer(modifier = Modifier.height(10.dp))
            NeoTextField(
                value = destinationAddress,
                onValueChange = { destinationAddress = it },
                placeholder = "Enter final destination address",
                label = "Point ${('A'.code + waypoints.size + 1).toChar()} (Final Drop)",
                leadingIcon = "🔴"
            )
        }

        Spacer(modifier = Modifier.height(14.dp))

        NeoCard(borderColor = SapphireGlow) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "WAITING TIME POLICY",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                NeoBadge(text = "3 MINS FREE DWELL", backgroundColor = EmeraldGlow, textColor = EmeraldGreen)
            }
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = "Each intermediate stop includes 3 mins complimentary dwell. Live road fare and distance are computed by the tariff engine on confirmation.",
                color = TextMuted,
                fontSize = 11.sp
            )
        }

        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isResolving) "Verifying Waypoints..." else "Confirm Route & Compare Fares →",
            enabled = !isResolving,
            onClick = {
                val cleanDest = destinationAddress.trim()
                val draftState = RiderRepository.bookingDraft.value
                if (!draftState.hasValidPickup) {
                    DialogController.showToast("Please select a valid pickup location first.")
                    onNavigate("pickup_picker")
                    return@NeoButton
                }
                if (cleanDest.length < 2) {
                    DialogController.showToast("Please enter a valid final destination address.")
                    return@NeoButton
                }
                scope.launch {
                    isResolving = true
                    val destRes = withContext(Dispatchers.IO) {
                        RiderRepository.resolveDestinationCoordinatesStrict(
                            cleanDest,
                            draftState.pickupLat,
                            draftState.pickupLng
                        )
                    }
                    if (destRes.isFailure) {
                        isResolving = false
                        DialogController.showToast(destRes.exceptionOrNull()?.message ?: "Final destination could not be geocoded.")
                        return@launch
                    }
                    val resolvedDest = destRes.getOrThrow()

                    val resolvedStops = mutableListOf<IntermediateStopInput>()
                    for (wp in waypoints) {
                        val cleanWp = wp.trim()
                        if (cleanWp.isBlank()) continue
                        val wpRes = withContext(Dispatchers.IO) {
                            RiderRepository.resolveDestinationCoordinatesStrict(
                                cleanWp,
                                draftState.pickupLat,
                                draftState.pickupLng
                            )
                        }
                        if (wpRes.isFailure) {
                            isResolving = false
                            DialogController.showToast("Could not resolve stop \"$cleanWp\". Please refine the address.")
                            return@launch
                        }
                        val stopItem = wpRes.getOrThrow()
                        resolvedStops.add(
                            IntermediateStopInput(
                                address = stopItem.fullAddress,
                                latitude = stopItem.latitude,
                                longitude = stopItem.longitude
                            )
                        )
                    }
                    isResolving = false
                    RiderRepository.updateStops(resolvedStops)
                    RiderRepository.updateDestination(
                        resolvedDest.fullAddress,
                        resolvedDest.latitude,
                        resolvedDest.longitude
                    )
                    onNavigate("fare_matrix")
                }
            },
            icon = "🗺️",
            backgroundColor = SapphirePrimary
        )
    }
}

// =============================================================================
// SCREEN 10: RAPIDO VEHICLE TIER WITH BOTTOM-UP SHEET OVER LIVE ROAD ROUTE MAP
// =============================================================================
@Composable
fun VehicleFareMatrixScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val corpAccount by RiderRepository.corporateAccount.collectAsState()
    val screenHeightDp = LocalConfiguration.current.screenHeightDp.dp

    var isCorporateBilling by remember { mutableStateOf(false) }
    var selectedCategory by remember(bookingDraft.selectedCategoryCode) {
        mutableStateOf(bookingDraft.selectedCategoryCode)
    }
    var routedCategory by remember { mutableStateOf<String?>(null) }
    var fareComparisons by remember { mutableStateOf<List<com.vaisentra.mobility.rider.data.VehicleFareComparisonDto>>(emptyList()) }
    var routePreview by remember { mutableStateOf<RoadRoutePreviewData?>(null) }
    var selectedRouteIndex by remember { mutableIntStateOf(bookingDraft.selectedRouteIndex) }
    var comparedRouteIndex by remember { mutableStateOf<Int?>(null) }
    var roadRouteError by remember { mutableStateOf<String?>(null) }
    var isLoading by remember { mutableStateOf(true) }
    var errorMessage by remember { mutableStateOf<String?>(null) }
    var isNetworkError by remember { mutableStateOf(false) }
    var sheetVisible by remember { mutableStateOf(true) }
    var isSheetExpanded by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        RiderRepository.fetchCorporateAccount()
    }

    var retryTrigger by remember { mutableIntStateOf(0) }

    fun applyFareResult(fareResult: Result<List<com.vaisentra.mobility.rider.data.VehicleFareComparisonDto>>) {
        fareResult.onSuccess { serverComparisons ->
            // Only genuine, route-based estimates with a capacity and fare are selectable.
            val pricedComparisons = serverComparisons.filter { tier ->
                val estimate = tier.estimate
                tier.code.isNotBlank() &&
                    tier.capacity > 0 &&
                    estimate != null &&
                    estimate.estimateId.isNotBlank() &&
                    estimate.distanceKm.isFinite() &&
                    estimate.distanceKm > 0.0 &&
                    estimate.estimatedFareCents > 0 &&
                    estimate.estimatedFareRupees.isFinite() &&
                    estimate.estimatedFareRupees > 0.0
            }
            fareComparisons = pricedComparisons
            errorMessage = if (serverComparisons.isNotEmpty() && pricedComparisons.isEmpty()) {
                "The server did not return a valid distance-based fare for any vehicle category."
            } else {
                null
            }
            if (pricedComparisons.isNotEmpty()) {
                if (pricedComparisons.none { it.code == selectedCategory }) {
                    val firstAvailable = pricedComparisons.first()
                    selectedCategory = firstAvailable.code
                    RiderRepository.selectVehicleCategory(firstAvailable.code, firstAvailable.estimate?.estimatedFareRupees)
                } else {
                    val selectedTier = pricedComparisons.firstOrNull { it.code == selectedCategory }
                    RiderRepository.updateQuotedFare(selectedTier?.estimate?.estimatedFareRupees)
                }
            } else {
                RiderRepository.updateQuotedFare(null)
            }
        }.onFailure { err ->
            fareComparisons = emptyList()
            RiderRepository.updateQuotedFare(null)
            errorMessage = err.message ?: "Failed to calculate live fare"
            isNetworkError = err is RiderRepository.FareCompareException.NetworkError ||
                (err.message?.contains("Network", ignoreCase = true) == true)
        }
    }

    // Re-run only when the confirmed route, stops, or explicit retry changes.
    // LaunchedEffect cancellation prevents an older route response overwriting a newer trip.
    LaunchedEffect(
        bookingDraft.pickupLat,
        bookingDraft.pickupLng,
        bookingDraft.pickupAddress,
        bookingDraft.destinationLat,
        bookingDraft.destinationLng,
        bookingDraft.destinationAddress,
        bookingDraft.stops,
        selectedCategory,
        retryTrigger
    ) {
        fareComparisons = emptyList()
        routePreview = null
        val categoryChanged = routedCategory != null && routedCategory != selectedCategory
        routedCategory = selectedCategory
        val initialRouteIdx = if (categoryChanged) 0 else bookingDraft.selectedRouteIndex.coerceIn(0, 2)
        if (categoryChanged) {
            RiderRepository.selectRouteOption(routeIndex = 0)
        }
        selectedRouteIndex = initialRouteIdx
        comparedRouteIndex = initialRouteIdx
        roadRouteError = null
        RiderRepository.updateQuotedFare(null)
        if (!bookingDraft.hasCompleteTrip) {
            isLoading = false
            errorMessage = null
            isNetworkError = false
            return@LaunchedEffect
        }

        isLoading = true
        errorMessage = null
        isNetworkError = false
        val (resolvedRoute, fareResult) = coroutineScope {
            val routeRequest = async(Dispatchers.IO) {
                BookingLocationBridge.fetchRoadRoutePreview(
                    originLat = bookingDraft.pickupLat,
                    originLng = bookingDraft.pickupLng,
                    destLat = bookingDraft.destinationLat,
                    destLng = bookingDraft.destinationLng,
                    stops = bookingDraft.stops,
                    vehicleCategoryCode = selectedCategory.ifBlank { "E_RICKSHAW_STANDARD" }
                )
            }
            val fareRequest = async(Dispatchers.IO) {
                RiderRepository.compareFares(
                    bookingDraft.pickupLat,
                    bookingDraft.pickupLng,
                    bookingDraft.destinationLat,
                    bookingDraft.destinationLng,
                    routeIndex = initialRouteIdx
                )
            }
            routeRequest.await() to fareRequest.await()
        }
        routePreview = resolvedRoute
        val chosenRoute = resolvedRoute?.routes?.firstOrNull { it.routeIndex == initialRouteIdx }
            ?: resolvedRoute?.routes?.firstOrNull()
        val resolvedIdx = chosenRoute?.routeIndex ?: 0
        selectedRouteIndex = resolvedIdx
        comparedRouteIndex = resolvedIdx
        if (chosenRoute != null) {
            RiderRepository.selectRouteOption(
                routeIndex = chosenRoute.routeIndex,
                label = chosenRoute.label,
                distanceKm = chosenRoute.distanceKm,
                durationMinutes = chosenRoute.durationMinutes,
                points = chosenRoute.points.map {
                    com.vaisentra.mobility.rider.data.RoutePointDto(
                        latitude = it.latitude(),
                        longitude = it.longitude()
                    )
                }
            )
        }
        roadRouteError = if (resolvedRoute == null) {
            "Road route unavailable right now. A direct shortcut line will not be shown."
        } else {
            null
        }
        isLoading = false
        applyFareResult(fareResult)
    }

    LaunchedEffect(selectedRouteIndex) {
        if (!bookingDraft.hasCompleteTrip || routePreview == null || comparedRouteIndex == selectedRouteIndex) {
            return@LaunchedEffect
        }
        comparedRouteIndex = selectedRouteIndex
        isLoading = true
        errorMessage = null
        isNetworkError = false
        RiderRepository.updateQuotedFare(null)
        val fareResult = withContext(Dispatchers.IO) {
            RiderRepository.compareFares(
                bookingDraft.pickupLat,
                bookingDraft.pickupLng,
                bookingDraft.destinationLat,
                bookingDraft.destinationLng,
                routeIndex = selectedRouteIndex
            )
        }
        isLoading = false
        applyFareResult(fareResult)
    }

    val destTitle = bookingDraft.destinationAddress.ifBlank { "Selected Destination" }
    val mapStops = remember(bookingDraft.stops) {
        bookingDraft.stops.map {
            MapRouteStop(latitude = it.latitude, longitude = it.longitude, label = it.address)
        }
    }
    val routeOptions = routePreview?.routes.orEmpty()
    val selectedRoadRoute = routeOptions.firstOrNull { it.routeIndex == selectedRouteIndex }
        ?: routeOptions.firstOrNull()
    val alternativeRoadRoutePoints = routeOptions
        .filterNot { it.routeIndex == selectedRoadRoute?.routeIndex }
        .map { it.points }
    val sheetMaxHeight = remember(screenHeightDp, isSheetExpanded) {
        val ratio = if (isSheetExpanded) 0.82f else 0.58f
        (screenHeightDp * ratio).coerceAtLeast(280.dp)
    }
    val sheetDragThresholdPx = with(LocalDensity.current) { 24.dp.toPx() }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
    ) {
        // 1. Persistent Live Mapbox View with real road route points and stops
        MapboxLiveView(
            modifier = Modifier.fillMaxSize(),
            pickupLat = bookingDraft.pickupLat,
            pickupLng = bookingDraft.pickupLng,
            dropLat = bookingDraft.destinationLat,
            dropLng = bookingDraft.destinationLng,
            showRoute = true,
            pickupLabel = bookingDraft.pickupAddress,
            dropLabel = destTitle,
            routePoints = selectedRoadRoute?.points.orEmpty(),
            alternativeRoutePoints = alternativeRoadRoutePoints,
            intermediateStops = mapStops
        )

        // 2. Top Route Summary Card (kept clear above the bounded bottom sheet)
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.TopCenter)
                .padding(top = 12.dp, start = 16.dp, end = 16.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(SurfaceElevated.copy(alpha = 0.94f))
                .border(1.dp, BorderSubtle, RoundedCornerShape(18.dp))
                .padding(14.dp)
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = "Route to $destTitle",
                            color = TextWhite,
                            fontSize = 14.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        val displayDistance = selectedRoadRoute?.distanceKm
                        val displayDuration = selectedRoadRoute?.durationMinutes
                        Text(
                            text = when {
                                !bookingDraft.hasValidPickup -> "Select pickup to calculate route distance and fares"
                                !bookingDraft.hasValidDestination -> "Search destination to calculate road distance and fares"
                                isLoading -> "Finding road routes & calculating fare..."
                                roadRouteError != null -> "Road route unavailable • No straight shortcut shown"
                                selectedRoadRoute != null && displayDistance != null && displayDuration != null ->
                                    "Road distance: ${String.format(Locale.US, "%.1f", displayDistance)} km • Est. ${displayDuration.toInt()} mins"
                                errorMessage != null -> "Fare unavailable: $errorMessage"
                                fareComparisons.isEmpty() -> "No active tariffs configured for route"
                                else -> "Road route ready"
                            },
                            color = when {
                                !bookingDraft.hasCompleteTrip -> AmberGold
                                roadRouteError != null || errorMessage != null -> CrimsonRed
                                fareComparisons.isEmpty() -> AmberGold
                                else -> ElectricCyan
                            },
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    if (!bookingDraft.hasCompleteTrip) {
                        NeoBadge(text = "ROUTE REQUIRED", backgroundColor = AmberGold.copy(alpha = 0.2f), textColor = AmberGold)
                    } else if (!isLoading && errorMessage == null && fareComparisons.isNotEmpty()) {
                        NeoBadge(text = "LIVE FARE", backgroundColor = SapphireGlow, textColor = ElectricCyan)
                    } else if (errorMessage != null) {
                        NeoBadge(
                            text = if (isNetworkError) "OFFLINE" else "ERROR",
                            backgroundColor = CrimsonGlow,
                            textColor = CrimsonRed
                        )
                    } else if (!isLoading && fareComparisons.isEmpty()) {
                        NeoBadge(
                            text = "UNCONFIGURED",
                            backgroundColor = AmberGold.copy(alpha = 0.2f),
                            textColor = AmberGold
                        )
                    }
                }
                if (routePreview?.provider == "GEOAPIFY_OSM_ROUTING") {
                    Text(
                        text = buildString {
                            append("Road data © OpenStreetMap contributors • Geoapify")
                            if (routePreview?.vehicleProfileAccuracy == "APPROXIMATION_E_RICKSHAW") {
                                append(" • E-Rickshaw uses scooter-profile approximation")
                            }
                        },
                        color = TextMuted,
                        fontSize = 9.sp,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                if (!isLoading && routeOptions.size > 1) {
                    Text(
                        text = "CHOOSE ROAD ROUTE",
                        color = TextMuted,
                        fontSize = 9.sp,
                        fontWeight = FontWeight.Bold
                    )
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(routeOptions, key = { it.routeIndex }) { route ->
                            val isSelected = route.routeIndex == selectedRoadRoute?.routeIndex
                            Column(
                                modifier = Modifier
                                    .widthIn(min = 116.dp, max = 156.dp)
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(if (isSelected) SapphireGlow else SurfaceDark)
                                    .border(
                                        width = if (isSelected) 1.5.dp else 1.dp,
                                        color = if (isSelected) ElectricCyan else BorderSubtle,
                                        shape = RoundedCornerShape(12.dp)
                                    )
                                    .clickable {
                                        if (selectedRouteIndex != route.routeIndex) {
                                            selectedRouteIndex = route.routeIndex
                                            RiderRepository.selectRouteOption(
                                                routeIndex = route.routeIndex,
                                                label = route.label,
                                                distanceKm = route.distanceKm,
                                                durationMinutes = route.durationMinutes,
                                                points = route.points.map {
                                                    com.vaisentra.mobility.rider.data.RoutePointDto(
                                                        latitude = it.latitude(),
                                                        longitude = it.longitude()
                                                    )
                                                }
                                            )
                                        }
                                    }
                                    .padding(horizontal = 10.dp, vertical = 8.dp),
                                verticalArrangement = Arrangement.spacedBy(3.dp)
                            ) {
                                Text(
                                    text = route.label,
                                    color = if (isSelected) ElectricCyan else TextWhite,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                                Text(
                                    text = buildString {
                                        route.distanceKm?.let { append("${String.format(Locale.US, "%.1f", it)} km") }
                                        if (route.distanceKm != null && route.durationMinutes != null) append(" • ")
                                        route.durationMinutes?.let { append("${it.toInt()} min") }
                                    },
                                    color = TextMuted,
                                    fontSize = 9.sp,
                                    maxLines = 1
                                )
                            }
                        }
                    }
                } else if (!isLoading && roadRouteError != null) {
                    Text(
                        text = roadRouteError.orEmpty(),
                        color = CrimsonRed,
                        fontSize = 10.sp,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            }

        }

        // 3. Smooth Bottom-Up Vehicle Selection Sheet (responsive height, scrollable list, pinned CTA footer)
        AnimatedVisibility(
            visible = sheetVisible,
            enter = slideInVertically(animationSpec = tween(durationMillis = 300)) { it } + fadeIn(),
            exit = slideOutVertically { it } + fadeOut(),
            modifier = Modifier.align(Alignment.BottomCenter)
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 260.dp, max = sheetMaxHeight)
                    .fillMaxHeight()
                    .clip(RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp))
                    .background(SurfaceElevated.copy(alpha = 0.98f))
                    .border(1.dp, BorderSubtle, RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp))
                    .padding(horizontal = 16.dp, vertical = 12.dp)
            ) {
                // Accessible drag handle: swipe up to expand, swipe down to
                // compact, then swipe down again to hide the sheet completely.
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(40.dp)
                        .semantics {
                            contentDescription = if (isSheetExpanded) "Collapse fare sheet" else "Expand fare sheet"
                        }
                        .pointerInput(sheetVisible, isSheetExpanded, sheetDragThresholdPx) {
                            var totalDrag = 0f
                            detectVerticalDragGestures(
                                onVerticalDrag = { change, dragAmount ->
                                    change.consume()
                                    totalDrag += dragAmount
                                },
                                onDragEnd = {
                                    val dragDistance = totalDrag
                                    totalDrag = 0f
                                    when {
                                        dragDistance <= -sheetDragThresholdPx -> {
                                            sheetVisible = true
                                            isSheetExpanded = true
                                        }
                                        dragDistance >= sheetDragThresholdPx -> {
                                            if (isSheetExpanded) {
                                                // First downward swipe: expanded -> compact.
                                                isSheetExpanded = false
                                            } else {
                                                // Second downward swipe: compact -> hidden.
                                                sheetVisible = false
                                            }
                                        }
                                    }
                                },
                                onDragCancel = { totalDrag = 0f }
                            )
                        }
                        .clickable { isSheetExpanded = !isSheetExpanded },
                    contentAlignment = Alignment.Center
                ) {
                    Box(
                        modifier = Modifier
                            .width(44.dp)
                            .height(5.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(BorderSubtle)
                    )
                }

                Spacer(modifier = Modifier.height(6.dp))

                // Scrollable middle section
                Box(modifier = Modifier.weight(1f, fill = false)) {
                    if (!bookingDraft.hasCompleteTrip) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(16.dp))
                                .background(SurfaceDark)
                                .border(1.dp, AmberGold.copy(alpha = 0.4f), RoundedCornerShape(16.dp))
                                .padding(14.dp)
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
                                Text(
                                    text = "Complete Pickup & Destination",
                                    color = AmberGold,
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.Bold
                                )
                                Spacer(modifier = Modifier.height(6.dp))
                                Text(
                                    text = "Confirm both locations before route kilometres, vehicle categories and fares can be calculated.",
                                    color = TextMuted,
                                    fontSize = 11.sp,
                                    textAlign = TextAlign.Center
                                )
                                Spacer(modifier = Modifier.height(12.dp))
                                NeoButton(
                                    text = if (!bookingDraft.hasValidPickup) "Choose Pickup" else "Search Destination",
                                    onClick = {
                                        onNavigate(if (!bookingDraft.hasValidPickup) "pickup_picker" else "destination_search")
                                    },
                                    backgroundColor = SapphirePrimary
                                )
                            }
                        }
                    } else if (isLoading) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(32.dp),
                                    color = ElectricCyan,
                                    strokeWidth = 3.dp
                                )
                                Spacer(modifier = Modifier.height(10.dp))
                                Text(
                                    text = "Calculating live vehicle tariffs...",
                                    color = TextWhite,
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.SemiBold
                                )
                                Text(
                                    text = "Contacting routing engine & active tariff ledger",
                                    color = TextMuted,
                                    fontSize = 11.sp
                                )
                            }
                        }
                    } else if (errorMessage != null) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(16.dp))
                                .background(SurfaceDark)
                                .border(1.dp, CrimsonRed.copy(alpha = 0.4f), RoundedCornerShape(16.dp))
                                .padding(14.dp)
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
                                Text(
                                    text = if (isNetworkError) "📡 Network Connection Error" else "⚠️ Fare Calculation Error",
                                    color = CrimsonRed,
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.Bold
                                )
                                Spacer(modifier = Modifier.height(6.dp))
                                Text(
                                    text = errorMessage ?: "Unable to fetch live fare rates.",
                                    color = TextMuted,
                                    fontSize = 11.sp,
                                    textAlign = TextAlign.Center
                                )
                                Spacer(modifier = Modifier.height(12.dp))
                                NeoButton(
                                    text = "Retry Fare Calculation",
                                    onClick = { retryTrigger++ },
                                    backgroundColor = SapphirePrimary
                                )
                            }
                        }
                    } else if (fareComparisons.isEmpty()) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(16.dp))
                                .background(SurfaceDark)
                            .border(1.dp, AmberGold.copy(alpha = 0.4f), RoundedCornerShape(16.dp))
                                .padding(14.dp)
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
                                Text(
                                    text = "🚫 No Active Tariffs Configured",
                                    color = AmberGold,
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.Bold
                                )
                                Spacer(modifier = Modifier.height(6.dp))
                                Text(
                                    text = "No active fare rules were found for this route. Please try another destination.",
                                    color = TextMuted,
                                    fontSize = 11.sp,
                                    textAlign = TextAlign.Center
                                )
                                Spacer(modifier = Modifier.height(12.dp))
                                NeoButton(
                                    text = "Refresh Fares",
                                    onClick = { retryTrigger++ },
                                    backgroundColor = SapphirePrimary
                                )
                            }
                        }
                    } else {
                        LazyColumn(
                            verticalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            items(fareComparisons, key = { it.code }) { tier ->
                                val isSelected = selectedCategory == tier.code
                                val fareRupees = tier.estimate?.estimatedFareRupees ?: 0.0
                                val etaMins = tier.estimate?.estimatedDurationMinutes?.toInt()
                                val tripScope = tier.estimate?.tripScope?.uppercase()
                                val surcharge = tier.estimate?.interAreaSurchargeRupees ?: 0.0
                                val subtitleText = buildString {
                                    append("Capacity: ${tier.capacity} ${if (tier.capacity == 1) "passenger" else "passengers"}")
                                    if (etaMins != null && etaMins > 0) append(" • $etaMins min")
                                    when (tripScope) {
                                        "CROSS_AREA" -> append(" • Cross-Area")
                                        "INTER_CITY" -> append(" • Inter-City")
                                        "INTER_STATE" -> append(" • Inter-State")
                                        "DROP_OUTSIDE_COVERAGE" -> append(" • Drop Outside Coverage")
                                    }
                                    if (surcharge > 0.0) append(" (+₹${surcharge.toInt()} corridor fee)")
                                    if (!tier.description.isNullOrBlank()) append(" • ${tier.description}")
                                }

                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clip(RoundedCornerShape(16.dp))
                                        .background(if (isSelected) SurfaceCard else SurfaceDark)
                                        .border(
                                            1.5.dp,
                                            if (isSelected) BorderFocus else Color.Transparent,
                                            RoundedCornerShape(16.dp)
                                        )
                                        .clickable {
                                            selectedCategory = tier.code
                                            RiderRepository.selectVehicleCategory(tier.code, tier.estimate?.estimatedFareRupees)
                                        }
                                        .padding(horizontal = 12.dp, vertical = 10.dp)
                                ) {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                                    ) {
                                        CategoryVehicleIcon(iconUrl = tier.iconUrl, size = 38.dp, fontSizeSp = 24)
                                        Column(modifier = Modifier.weight(1f)) {
                                            Text(
                                                text = tier.name,
                                                color = TextWhite,
                                                fontSize = 14.sp,
                                                fontWeight = FontWeight.Bold,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis
                                            )
                                            Text(
                                                text = subtitleText,
                                                color = if (isSelected) ElectricCyan else TextMuted,
                                                fontSize = 11.sp,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis
                                            )
                                        }
                                        Column(horizontalAlignment = Alignment.End) {
                                            Text(
                                                text = "₹${String.format(Locale.US, "%.0f", fareRupees)}",
                                                color = if (isSelected) ElectricCyan else TextWhite,
                                                fontSize = 15.sp,
                                                fontWeight = FontWeight.ExtraBold,
                                                maxLines = 1,
                                                softWrap = false
                                            )
                                            if (isSelected) {
                                                Spacer(modifier = Modifier.height(2.dp))
                                                NeoBadge(
                                                    text = "SELECTED",
                                                    backgroundColor = SapphireGlow,
                                                    textColor = ElectricCyan
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                Spacer(modifier = Modifier.height(10.dp))

                // Pinned Footer: Payment Picker, Promo & Book CTA
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier
                            .weight(1f)
                            .clickable { onNavigate("payment_methods") }
                    ) {
                        Text(
                            text = paymentMethodDisplayLabel(bookingDraft.paymentMethod),
                            color = TextWhite,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false)
                        )
                        Text(text = " ▾", color = TextMuted, fontSize = 12.sp, maxLines = 1, softWrap = false)
                    }
                    val appliedPromoCode = bookingDraft.promoCode?.trim().orEmpty()
                    Text(
                        text = if (appliedPromoCode.isNotEmpty()) "Promo: $appliedPromoCode ✓" else "Apply Promo →",
                        color = EmeraldGreen,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false,
                        modifier = Modifier.clickable { onNavigate("promo_vouchers") }
                    )
                }

                if (corpAccount?.status in listOf("APPROVED", "ACTIVE")) {
                    Spacer(modifier = Modifier.height(8.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(SurfaceDark)
                            .padding(4.dp),
                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .clip(RoundedCornerShape(8.dp))
                                .background(if (!isCorporateBilling) SapphirePrimary else Color.Transparent)
                                .clickable { isCorporateBilling = false }
                                .padding(vertical = 8.dp, horizontal = 4.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = "👤 Personal",
                                color = if (!isCorporateBilling) TextWhite else TextMuted,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .clip(RoundedCornerShape(8.dp))
                                .background(if (isCorporateBilling) ElectricCyan else Color.Transparent)
                                .clickable { isCorporateBilling = true }
                                .padding(vertical = 8.dp, horizontal = 4.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = "🏢 Corporate",
                                color = if (isCorporateBilling) CanvasBlack else TextMuted,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                softWrap = false,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                    }
                }

                Spacer(modifier = Modifier.height(10.dp))

                var isBooking by remember { mutableStateOf(false) }

                val selectedTier = fareComparisons.firstOrNull { it.code == selectedCategory }
                val selectedTierName = selectedTier?.name ?: "Ride"
                val canBook = !isLoading && errorMessage == null && selectedTier != null &&
                    (selectedTier.estimate?.estimatedFareRupees ?: 0.0) > 0.0

                val buttonText = when {
                    isBooking -> "Requesting Live Pilot..."
                    isLoading -> "Calculating Live Fare..."
                    errorMessage != null -> "Fare Unavailable — Retry Above"
                    fareComparisons.isEmpty() -> "Tariffs Not Configured"
                    isCorporateBilling -> "Book Corporate $selectedTierName"
                    else -> "Book $selectedTierName"
                }

                NeoButton(
                    text = buttonText,
                    enabled = canBook && !isBooking,
                    backgroundColor = if (canBook) (if (isCorporateBilling) ElectricCyan else SapphirePrimary) else SurfaceCard,
                    textColor = if (canBook) (if (isCorporateBilling) CanvasBlack else TextWhite) else TextDim,
                    onClick = {
                        if (!canBook || isBooking) return@NeoButton
                        scope.launch {
                            isBooking = true
                            val result = RiderRepository.createRideBooking(
                                pickupAddress = bookingDraft.pickupAddress,
                                destinationAddress = destTitle,
                                categoryId = selectedTier?.categoryId ?: selectedCategory,
                                estimateId = selectedTier?.estimate?.estimateId,
                                paymentMethod = if (isCorporateBilling) "CORPORATE_BILLING" else bookingDraft.paymentMethod,
                                bookingMode = if (isCorporateBilling) "CORPORATE_BILLING" else "STANDARD",
                                businessCostCenter = if (isCorporateBilling) {
                                    corpAccount?.membership?.costCenter ?: corpAccount?.defaultCostCenter
                                } else null,
                                pickupLat = bookingDraft.pickupLat,
                                pickupLng = bookingDraft.pickupLng,
                                destLat = bookingDraft.destinationLat,
                                destLng = bookingDraft.destinationLng,
                                selectedRouteIndex = selectedRoadRoute?.routeIndex ?: selectedRouteIndex
                            )
                            isBooking = false
                            result.onSuccess {
                                onNavigate("dispatch_matching")
                            }.onFailure { err ->
                                DialogController.showToast("Booking Error: ${err.message}")
                            }
                        }
                    },
                    icon = if (canBook) "⚡" else null
                )
            }
        }

        // Restore affordance remains visible on the map after the fare sheet is hidden.
        AnimatedVisibility(
            visible = !sheetVisible,
            enter = slideInVertically(animationSpec = tween(durationMillis = 220)) { it } + fadeIn(),
            exit = slideOutVertically(animationSpec = tween(durationMillis = 180)) { it } + fadeOut(),
            modifier = Modifier.align(Alignment.BottomCenter)
        ) {
            Row(
                modifier = Modifier
                    .padding(horizontal = 16.dp, vertical = 12.dp)
                    .clip(RoundedCornerShape(24.dp))
                    .background(SurfaceElevated.copy(alpha = 0.98f))
                    .border(1.dp, BorderSubtle, RoundedCornerShape(24.dp))
                    .semantics { contentDescription = "Show vehicle and fares" }
                    .pointerInput(sheetDragThresholdPx) {
                        var totalDrag = 0f
                        detectVerticalDragGestures(
                            onVerticalDrag = { change, dragAmount ->
                                change.consume()
                                totalDrag += dragAmount
                            },
                            onDragEnd = {
                                val dragDistance = totalDrag
                                totalDrag = 0f
                                if (dragDistance <= -sheetDragThresholdPx) {
                                    sheetVisible = true
                                    isSheetExpanded = true
                                }
                            },
                            onDragCancel = { totalDrag = 0f }
                        )
                    }
                    .clickable {
                        sheetVisible = true
                        isSheetExpanded = false
                    }
                    .padding(horizontal = 22.dp, vertical = 13.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Text(text = "⌃", color = ElectricCyan, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Text(
                    text = "Show vehicle & fares",
                    color = TextWhite,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Bold
                )
            }
        }
    }
}

// =============================================================================
// SCREEN 18: SCHEDULE RIDE LATER
// =============================================================================
@Composable
fun ScheduleRideScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var flightNo by remember { mutableStateOf("") }
    var pickupDate by remember { mutableStateOf("Tomorrow, 07:30 AM") }
    var isScheduling by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Schedule Later & Airport",
            subtitle = "Reserve rides with automatic flight sync",
            onBack = { onNavigate("map_home") }
        )
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "Route for Scheduled Ride",
                    color = ElectricCyan,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold
                )
                Text(
                    text = "Change Pickup",
                    color = EmeraldGreen,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onNavigate("pickup_picker") }
                )
            }
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = "🟢 Pickup: ${bookingDraft.pickupAddress.ifBlank { "Not selected" }}",
                color = if (bookingDraft.hasValidPickup) TextWhite else AmberGold,
                fontSize = 12.sp
            )
            Spacer(modifier = Modifier.height(4.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "🔴 Drop: ${bookingDraft.destinationAddress.ifBlank { "Not selected" }}",
                    color = if (NativeLocationEvaluator.isValidCoordinate(bookingDraft.destinationLat, bookingDraft.destinationLng)) TextWhite else AmberGold,
                    fontSize = 12.sp,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = "Select Drop",
                    color = ElectricCyan,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onNavigate("destination_search") }
                )
            }
            Spacer(modifier = Modifier.height(14.dp))
            NeoTextField(
                value = pickupDate,
                onValueChange = { pickupDate = it },
                placeholder = "YYYY-MM-DD HH:mm",
                label = "Scheduled Pickup"
            )
            Spacer(modifier = Modifier.height(14.dp))
            NeoTextField(
                value = flightNo,
                onValueChange = { flightNo = it },
                placeholder = "Flight Number (Optional)",
                label = "Airport Flight Number",
                trailingText = "AUTO-SYNC ✈️"
            )
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isScheduling) "Scheduling Ride..." else "Confirm Scheduled Ride",
                enabled = !isScheduling,
                onClick = {
                    val cleanInput = pickupDate.trim()
                    val scheduledIso = runCatching {
                        SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).apply {
                            isLenient = false
                            timeZone = TimeZone.getDefault()
                        }.parse(cleanInput)?.let { parsedDate ->
                            SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
                                timeZone = TimeZone.getTimeZone("UTC")
                            }.format(parsedDate)
                        }
                    }.getOrNull() ?: SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
                        timeZone = TimeZone.getTimeZone("UTC")
                    }.format(Date(System.currentTimeMillis() + 86_400_000L))

                    scope.launch {
                        isScheduling = true
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.scheduleRideBooking(
                                pickup = bookingDraft.pickupAddress,
                                dest = bookingDraft.destinationAddress,
                                pickupTimeIso = scheduledIso
                            )
                        }
                        isScheduling = false
                        if (res.isSuccess) {
                            DialogController.showToast("Ride scheduled for $cleanInput!")
                            onNavigate("map_home")
                        } else {
                            DialogController.showToast(
                                res.exceptionOrNull()?.message
                                    ?: "Select valid pickup & destination before scheduling."
                            )
                        }
                    }
                }
            )
        }
    }
}

// =============================================================================
// SCREEN 19: BOOK FOR FAMILY / GUEST
// =============================================================================
@Composable
fun BookForGuestScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val categories by RiderRepository.categories.collectAsState()
    var guestName by remember { mutableStateOf("") }
    var guestPhone by remember { mutableStateOf("") }
    var isDispatching by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Book for Guest / Family",
            subtitle = "SMS tracking link sent to passenger",
            onBack = { onNavigate("map_home") }
        )
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "Guest Ride Pickup & Destination",
                    color = ElectricCyan,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold
                )
                Text(
                    text = "Change Pickup",
                    color = EmeraldGreen,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onNavigate("pickup_picker") }
                )
            }
            Spacer(modifier = Modifier.height(6.dp))
            Text(
                text = "🟢 Pickup: ${bookingDraft.pickupAddress.ifBlank { "Not selected" }}",
                color = if (bookingDraft.hasValidPickup) TextWhite else AmberGold,
                fontSize = 12.sp
            )
            Spacer(modifier = Modifier.height(4.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "🔴 Drop: ${bookingDraft.destinationAddress.ifBlank { "Not selected" }}",
                    color = if (NativeLocationEvaluator.isValidCoordinate(bookingDraft.destinationLat, bookingDraft.destinationLng)) TextWhite else AmberGold,
                    fontSize = 12.sp,
                    modifier = Modifier.weight(1f)
                )
                Text(
                    text = "Select Drop",
                    color = ElectricCyan,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onNavigate("destination_search") }
                )
            }
            Spacer(modifier = Modifier.height(14.dp))
            NeoTextField(value = guestName, onValueChange = { guestName = it }, placeholder = "Guest Full Name", label = "Guest Name")
            Spacer(modifier = Modifier.height(14.dp))
            NeoTextField(value = guestPhone, onValueChange = { guestPhone = it }, placeholder = "Guest Mobile Number", label = "Guest Phone")
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isDispatching) "Dispatching Guest Ride..." else "Dispatch for Guest",
                enabled = !isDispatching,
                onClick = {
                    val cleanName = guestName.trim()
                    val cleanPhone = guestPhone.trim()
                    if (cleanName.length < 2 || cleanPhone.length < 10) {
                        DialogController.showToast("Enter valid guest name and 10-digit phone number.")
                        return@NeoButton
                    }
                    if (!NativeLocationEvaluator.isValidCoordinate(bookingDraft.pickupLat, bookingDraft.pickupLng) ||
                        !NativeLocationEvaluator.isValidCoordinate(bookingDraft.destinationLat, bookingDraft.destinationLng)
                    ) {
                        DialogController.showToast("Select pickup and destination before booking for a guest.")
                        return@NeoButton
                    }
                    scope.launch {
                        isDispatching = true
                        val catId = categories.firstOrNull {
                            it.id == bookingDraft.selectedCategoryCode || it.code == bookingDraft.selectedCategoryCode
                        }?.id ?: categories.firstOrNull()?.id ?: bookingDraft.selectedCategoryCode
                        val result = withContext(Dispatchers.IO) {
                            RiderRepository.createRideBooking(
                                pickupAddress = bookingDraft.pickupAddress,
                                destinationAddress = bookingDraft.destinationAddress,
                                categoryId = catId,
                                paymentMethod = bookingDraft.paymentMethod,
                                pickupLat = bookingDraft.pickupLat,
                                pickupLng = bookingDraft.pickupLng,
                                destLat = bookingDraft.destinationLat,
                                destLng = bookingDraft.destinationLng,
                                bookingForSelf = false,
                                passengerName = cleanName,
                                passengerPhone = cleanPhone
                            )
                        }
                        isDispatching = false
                        result.onSuccess {
                            DialogController.showToast("Guest booking created for $cleanName!")
                            onNavigate("dispatch_matching")
                        }.onFailure { err ->
                            DialogController.showToast("Booking Error: ${err.message}")
                        }
                    }
                }
            )
        }
    }
}

@Preview
@Composable
fun MapHomeScreenPreview() {
    RiderGoTheme {
        MapHomeScreen(onNavigate = {})
    }
}

@Preview
@Composable
fun DestinationSearchScreenPreview() {
    RiderGoTheme {
        DestinationSearchScreen(onNavigate = {})
    }
}

@Preview
@Composable
fun MultiStopRouteScreenPreview() {
    RiderGoTheme {
        MultiStopRouteScreen(onNavigate = {})
    }
}

@Preview
@Composable
fun VehicleFareMatrixScreenPreview() {
    RiderGoTheme {
        VehicleFareMatrixScreen(onNavigate = {})
    }
}

@Preview
@Composable
fun ScheduleRideScreenPreview() {
    RiderGoTheme {
        ScheduleRideScreen(onNavigate = {})
    }
}

@Preview
@Composable
fun BookForGuestScreenPreview() {
    RiderGoTheme {
        BookForGuestScreen(onNavigate = {})
    }
}
