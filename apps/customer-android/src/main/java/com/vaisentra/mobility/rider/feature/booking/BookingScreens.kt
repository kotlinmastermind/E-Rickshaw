package com.vaisentra.mobility.rider.feature.booking

import android.Manifest
import android.content.Context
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
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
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
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.data.RoutePointDto
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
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

internal data class RoadRoutePreviewData(
    val points: List<Point>,
    val distanceKm: Double? = null,
    val durationMinutes: Double? = null
)

internal fun MapSearchResult.stableResultKey(): String =
    mapboxId.ifBlank { id }.ifBlank { "$name|$fullAddress|$latitude|$longitude" }

internal object BookingLocationBridge {

    suspend fun fetchRoadRoutePreview(
        originLat: Double,
        originLng: Double,
        destLat: Double,
        destLng: Double,
        stops: List<IntermediateStopInput> = emptyList()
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
            if (validStopPoints.isNotEmpty()) {
                val res = NetworkClient.apiService.getRoutePreviewMapbox(
                    MapRoutePreviewRequest(
                        origin_lat = originLat,
                        origin_lng = originLng,
                        destination_lat = destLat,
                        destination_lng = destLng,
                        intermediate_stops = validStopPoints
                    )
                )
                if (res.isSuccessful) res.body() else null
            } else {
                RiderRepository.getMapboxRoutePreview(originLat, originLng, destLat, destLng)
            }
        }.getOrNull() ?: return@withContext null

        val pts = buildList {
            response.points.forEach { pt ->
                if (NativeLocationEvaluator.isValidCoordinate(pt.latitude, pt.longitude)) {
                    add(Point.fromLngLat(pt.longitude, pt.latitude))
                }
            }
            if (size < 2) {
                clear()
                response.coordinates?.forEach { pair ->
                    if (pair.size >= 2) {
                        val lng = pair[0]
                        val lat = pair[1]
                        if (NativeLocationEvaluator.isValidCoordinate(lat, lng)) {
                            add(Point.fromLngLat(lng, lat))
                        }
                    }
                }
            }
            if (size < 2) {
                clear()
                response.polyline?.takeIf { it.isNotBlank() }?.let { addAll(decodePolyline(it)) }
            }
        }

        RoadRoutePreviewData(
            points = pts,
            distanceKm = response.distanceKm.takeIf { it > 0.0 },
            durationMinutes = response.durationMinutes.takeIf { it > 0.0 }
        )
    }

    private fun decodePolyline(encoded: String): List<Point> {
        val poly = ArrayList<Point>()
        var index = 0
        val len = encoded.length
        var lat = 0
        var lng = 0
        while (index < len) {
            var b: Int
            var shift = 0
            var result = 0
            do {
                if (index >= len) return poly
                b = encoded[index++].code - 63
                result = result or ((b and 0x1f) shl shift)
                shift += 5
            } while (b >= 0x20)
            val dlat = if ((result and 1) != 0) (result shr 1).inv() else (result shr 1)
            lat += dlat

            shift = 0
            result = 0
            do {
                if (index >= len) return poly
                b = encoded[index++].code - 63
                result = result or ((b and 0x1f) shl shift)
                shift += 5
            } while (b >= 0x20)
            val dlng = if ((result and 1) != 0) (result shr 1).inv() else (result shr 1)
            lng += dlng

            val latDeg = lat / 1E5
            val lngDeg = lng / 1E5
            if (NativeLocationEvaluator.isValidCoordinate(latDeg, lngDeg)) {
                poly.add(Point.fromLngLat(lngDeg, latDeg))
            }
        }
        return poly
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

// =============================================================================
// SCREEN 7: RAPIDO MAP HOME WITH MAPBOX GL BACKDROP
// =============================================================================

@Composable
fun MapHomeScreen(onNavigate: (String) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val categories by RiderRepository.categories.collectAsState()
    val fareRules by RiderRepository.fareRules.collectAsState()
    val nearbyVehicles by RiderRepository.nearbyVehicles.collectAsState()
    val pickupServiceability by RiderRepository.pickupServiceability.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    val wallet by RiderRepository.wallet.collectAsState()

    var currentLat by remember { mutableDoubleStateOf(bookingDraft.pickupLat) }
    var currentLng by remember { mutableDoubleStateOf(bookingDraft.pickupLng) }
    var lastAcceptedSample by remember { mutableStateOf<com.vaisentra.mobility.rider.data.RiderLocationSample?>(null) }
    val activeCancelSignal = remember { mutableStateOf<CancellationSignal?>(null) }

    var fetchDeviceGpsAndSyncRef by remember { mutableStateOf<((Boolean) -> Unit)?>(null) }

    val notifPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        com.vaisentra.mobility.rider.fcm.RiderFcmManager.syncTokenIfAuthenticated(context)
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        fetchDeviceGpsAndSyncRef?.invoke(false)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            try {
                notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } catch (_: Exception) { }
        }
    }

    fun Location.toRiderSample(fallbackProvider: String): com.vaisentra.mobility.rider.data.RiderLocationSample {
        val mockFix = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) isMock else {
            @Suppress("DEPRECATION")
            isFromMockProvider
        }
        return com.vaisentra.mobility.rider.data.RiderLocationSample(
            latitude = latitude,
            longitude = longitude,
            provider = provider ?: fallbackProvider,
            accuracyMeters = if (hasAccuracy()) accuracy else 25f,
            timestampMs = if (time > 0L) time else System.currentTimeMillis(),
            isMock = mockFix
        )
    }

    fun fetchDeviceGpsAndSync(showToast: Boolean = false) {
        val hasFine = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
        val hasCoarse = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED

        if (!hasFine && !hasCoarse) {
            if (!NativeLocationEvaluator.isValidCoordinate(currentLat, currentLng)) {
                RiderRepository.updatePickupLocation(0.0, 0.0, "Allow Location permission for GPS pickup")
            }
            try {
                permissionLauncher.launch(
                    arrayOf(
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION
                    )
                )
            } catch (_: Exception) {
            }
            return
        }

        val lm = context.getSystemService(Context.LOCATION_SERVICE) as? LocationManager
        if (lm == null) {
            if (!NativeLocationEvaluator.isValidCoordinate(currentLat, currentLng)) {
                RiderRepository.updatePickupLocation(0.0, 0.0, "Location service unavailable")
            }
            if (showToast) DialogController.showToast("Location service unavailable")
            return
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
            if (!NativeLocationEvaluator.isValidCoordinate(currentLat, currentLng)) {
                RiderRepository.updatePickupLocation(0.0, 0.0, "Turn ON GPS Location & tap recenter")
            }
            if (showToast) {
                DialogController.showToast("Please turn ON device Location (GPS)")
            }
            return
        }

        if (showToast) {
            DialogController.showToast("Fetching live GPS location...")
        }

        try {
            val cachedCandidates = enabledProviders.mapNotNull { prov ->
                try {
                    lm.getLastKnownLocation(prov)?.toRiderSample(prov)
                } catch (_: SecurityException) {
                    null
                }
            }
            val bestLast = NativeLocationEvaluator.selectBestLastKnown(cachedCandidates)

            if (bestLast != null) {
                lastAcceptedSample = bestLast
                currentLat = bestLast.latitude
                currentLng = bestLast.longitude
                scope.launch {
                    RiderRepository.syncLiveLocationAndVehicles(currentLat, currentLng)
                }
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
                        val candidate = freshLoc.toRiderSample(provider)
                        val selected = NativeLocationEvaluator.selectBestLocation(
                            lastAcceptedSample, candidate
                        ) ?: candidate
                        lastAcceptedSample = selected
                        currentLat = selected.latitude
                        currentLng = selected.longitude
                        scope.launch {
                            RiderRepository.syncLiveLocationAndVehicles(currentLat, currentLng)
                            if (showToast) {
                                DialogController.showToast("Live location updated!")
                            }
                        }
                    }
                }
            } else {
                @Suppress("DEPRECATION")
                lm.requestSingleUpdate(provider, { freshLoc ->
                    val candidate = freshLoc.toRiderSample(provider)
                    val selected = NativeLocationEvaluator.selectBestLocation(
                        lastAcceptedSample, candidate
                    ) ?: candidate
                    lastAcceptedSample = selected
                    currentLat = selected.latitude
                    currentLng = selected.longitude
                    scope.launch {
                        RiderRepository.syncLiveLocationAndVehicles(currentLat, currentLng)
                        if (showToast) {
                            DialogController.showToast("Live location updated!")
                        }
                    }
                }, android.os.Looper.getMainLooper())
            }
        } catch (e: Exception) {
            if (showToast) {
                DialogController.showToast("GPS Error: ${e.message}")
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
        fetchDeviceGpsAndSyncRef = { fetchDeviceGpsAndSync(it) }
        launch(Dispatchers.IO) {
            launch { RiderRepository.fetchVehicleCategories() }
            launch { RiderRepository.fetchFareRules() }
            launch { RiderRepository.fetchWalletBalance() }
            launch { RiderRepository.fetchSavedPlaces() }
        }
        com.vaisentra.mobility.rider.fcm.RiderFcmManager.syncTokenIfAuthenticated(context)

        val hasFine = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
        val hasCoarse = ContextCompat.checkSelfPermission(
            context, Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED

        if (hasFine || hasCoarse) {
            fetchDeviceGpsAndSync(showToast = false)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
            ) {
                try {
                    notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                } catch (_: Exception) { }
            }
        } else {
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

    LaunchedEffect(Unit) {
        while (true) {
            delay(10_000L)
            if (NativeLocationEvaluator.isValidCoordinate(currentLat, currentLng)) {
                RiderRepository.syncLiveLocationAndVehicles(currentLat, currentLng)
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
    ) {
        // 1. Live Mapbox Map with Real GPS & Backend Nearby Drivers
        MapboxLiveView(
            modifier = Modifier.fillMaxSize(),
            pickupLat = currentLat,
            pickupLng = currentLng,
            showRoute = false,
            pickupLabel = bookingDraft.pickupAddress,
            nearbyVehicles = nearbyVehicles,
            onRecenterClicked = {
                fetchDeviceGpsAndSync(showToast = true)
            }
        )

        // 2. Top Floating Pill Bar (Branding, Live SOS, Live Wallet Balance)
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

            Spacer(modifier = Modifier.height(12.dp))

            // 3. Live Pickup & Destination Search Bar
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
                        val nearbyText = when {
                            pickupServiceability?.serviceable == false -> "Service not active in this locality"
                            pickupServiceability?.serviceable == true && nearbyVehicles.isNotEmpty() -> "${nearbyVehicles.size} eligible EV Pilots nearby"
                            pickupServiceability?.serviceable == true -> "Locality active • no nearby pilot currently visible"
                            else -> "Checking locality availability..."
                        }
                        Text(
                            text = "Pickup: ${bookingDraft.pickupAddress} • $nearbyText",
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

        // 4. Bottom Sheet Connected to Live Vehicle Categories & Fare Rules
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .align(Alignment.BottomCenter)
                .clip(RoundedCornerShape(topStart = 26.dp, topEnd = 26.dp))
                .background(SurfaceElevated.copy(alpha = 0.96f))
                .border(1.dp, BorderSubtle, RoundedCornerShape(topStart = 26.dp, topEnd = 26.dp))
                .padding(horizontal = 18.dp, vertical = 14.dp)
        ) {
            Column {
                Box(
                    modifier = Modifier
                        .width(38.dp)
                        .height(4.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(BorderSubtle)
                        .align(Alignment.CenterHorizontally)
                )

                Spacer(modifier = Modifier.height(10.dp))

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = "Choose Your Ride",
                        color = TextWhite,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.ExtraBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = "Multi-Stop →",
                        color = ElectricCyan,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false,
                        modifier = Modifier.clickable { onNavigate("multi_stop") }
                    )
                }

                Spacer(modifier = Modifier.height(12.dp))

                if (categories.isEmpty()) {
                    Text(
                        text = "Loading fleet from server...",
                        color = TextMuted,
                        fontSize = 12.sp,
                        modifier = Modifier.padding(vertical = 12.dp)
                    )
                } else {
                    LazyRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        items(categories, key = { it.id }) { cat ->
                            val rule = fareRules.firstOrNull { it.categoryId == cat.id }
                            val subLabel = if (rule != null) "₹${rule.baseFareRupees} Base" else "${cat.capacity} Seats"

                            Box(
                                modifier = Modifier
                                    .widthIn(min = 90.dp, max = 124.dp)
                                    .clip(RoundedCornerShape(16.dp))
                                    .background(SurfaceCard)
                                    .border(1.dp, BorderSubtle, RoundedCornerShape(16.dp))
                                    .clickable {
                                        RiderRepository.selectVehicleCategory(cat.code)
                                        onNavigate("destination_search")
                                    }
                                    .padding(vertical = 12.dp, horizontal = 8.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                    CategoryVehicleIcon(iconUrl = cat.iconUrl, size = 34.dp, fontSizeSp = 22)
                                    Spacer(modifier = Modifier.height(5.dp))
                                    Text(
                                        text = cat.name,
                                        color = TextWhite,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Text(
                                        text = subLabel,
                                        color = EmeraldGreen,
                                        fontSize = 10.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        softWrap = false,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                            }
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
    var query by remember { mutableStateOf("") }
    var selectedPlaceType by remember { mutableStateOf("ALL") }
    var sessionToken by remember { mutableStateOf(UUID.randomUUID().toString()) }
    val savedPlaces by RiderRepository.savedPlaces.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var searchResults by remember { mutableStateOf<List<MapSearchResult>>(emptyList()) }
    var isSearching by remember { mutableStateOf(false) }
    var isRetrieving by remember { mutableStateOf(false) }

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
            subtitle = "Mapbox Search Box & Verified Indian Places",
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
                    Box(modifier = Modifier.size(10.dp).clip(CircleShape).background(EmeraldGreen))
                    Spacer(modifier = Modifier.width(12.dp))
                    Text(
                        text = "Pickup: ${bookingDraft.pickupAddress}",
                        color = TextWhite,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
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
                        modifier = Modifier.weight(1f)
                    )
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

        Spacer(modifier = Modifier.height(14.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = if (query.trim().length < 2) "Saved Places" else "Suggested Places",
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
                                        text = place.fullAddress,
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
    var pickupAddress by remember { mutableStateOf(bookingDraft.pickupAddress.ifBlank { "Current Pickup Location" }) }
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
            NeoTextField(
                value = pickupAddress,
                onValueChange = { pickupAddress = it },
                placeholder = "Pickup Location",
                label = "Point A (Pickup)",
                leadingIcon = "🟢"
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
                if (cleanDest.length < 2) {
                    DialogController.showToast("Please enter a valid final destination address.")
                    return@NeoButton
                }
                val draftState = RiderRepository.bookingDraft.value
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
    var fareComparisons by remember { mutableStateOf<List<com.vaisentra.mobility.rider.data.VehicleFareComparisonDto>>(emptyList()) }
    var routePreview by remember { mutableStateOf<RoadRoutePreviewData?>(null) }
    var isLoading by remember { mutableStateOf(true) }
    var errorMessage by remember { mutableStateOf<String?>(null) }
    var isNetworkError by remember { mutableStateOf(false) }
    var sheetVisible by remember { mutableStateOf(false) }
    var isSheetExpanded by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        sheetVisible = true
        RiderRepository.fetchCorporateAccount()
    }

    val loadFaresAndRoute: () -> Unit = {
        scope.launch {
            isLoading = true
            errorMessage = null
            isNetworkError = false

            val routeDeferred = scope.launch {
                routePreview = BookingLocationBridge.fetchRoadRoutePreview(
                    originLat = bookingDraft.pickupLat,
                    originLng = bookingDraft.pickupLng,
                    destLat = bookingDraft.destinationLat,
                    destLng = bookingDraft.destinationLng,
                    stops = bookingDraft.stops
                )
            }

            val res = RiderRepository.compareFares(
                bookingDraft.pickupLat,
                bookingDraft.pickupLng,
                bookingDraft.destinationLat,
                bookingDraft.destinationLng
            )
            routeDeferred.join()
            isLoading = false
            res.onSuccess { list ->
                fareComparisons = list
                errorMessage = null
                if (list.isNotEmpty() && list.none { it.code == selectedCategory }) {
                    val fallbackCode = list.first().code
                    selectedCategory = fallbackCode
                    RiderRepository.selectVehicleCategory(fallbackCode)
                }
            }.onFailure { err ->
                fareComparisons = emptyList()
                errorMessage = err.message ?: "Failed to calculate live fare"
                isNetworkError = err is RiderRepository.FareCompareException.NetworkError ||
                    (err.message?.contains("Network", ignoreCase = true) == true)
            }
        }
    }

    // Keyed only on route coordinates and stops so selecting a vehicle/payment never re-fetches fares
    LaunchedEffect(
        bookingDraft.pickupLat,
        bookingDraft.pickupLng,
        bookingDraft.destinationLat,
        bookingDraft.destinationLng,
        bookingDraft.stops
    ) {
        loadFaresAndRoute()
    }

    val firstEstimate = fareComparisons.firstOrNull()?.estimate
    val destTitle = bookingDraft.destinationAddress.ifBlank { "Selected Destination" }
    val mapStops = remember(bookingDraft.stops) {
        bookingDraft.stops.map {
            MapRouteStop(latitude = it.latitude, longitude = it.longitude, label = it.address)
        }
    }
    val sheetMaxHeight = remember(screenHeightDp, isSheetExpanded) {
        val ratio = if (isSheetExpanded) 0.68f else 0.58f
        (screenHeightDp * ratio).coerceAtLeast(280.dp)
    }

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
            routePoints = routePreview?.points.orEmpty(),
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
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(36.dp)
                        .clip(CircleShape)
                        .background(SurfaceDark)
                        .clickable { onNavigate("destination_search") },
                    contentAlignment = Alignment.Center
                ) {
                    Text(text = "←", color = TextWhite, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                }
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Route to $destTitle",
                        color = TextWhite,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                    val displayDistance = routePreview?.distanceKm ?: firstEstimate?.distanceKm
                    val displayDuration = routePreview?.durationMinutes ?: firstEstimate?.estimatedDurationMinutes
                    Text(
                        text = when {
                            isLoading -> "Calculating live route & fare..."
                            errorMessage != null -> "Fare unavailable: $errorMessage"
                            fareComparisons.isEmpty() -> "No active tariffs configured for route"
                            displayDistance != null && displayDuration != null ->
                                "${String.format(Locale.US, "%.1f", displayDistance)} km • Est. ${displayDuration.toInt()} mins"
                            else -> "Route ready"
                        },
                        color = when {
                            errorMessage != null -> CrimsonRed
                            fareComparisons.isEmpty() -> AmberGold
                            else -> ElectricCyan
                        },
                        fontSize = 11.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
                if (!isLoading && errorMessage == null && fareComparisons.isNotEmpty()) {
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
                    .clip(RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp))
                    .background(SurfaceElevated.copy(alpha = 0.98f))
                    .border(1.dp, BorderSubtle, RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp))
                    .padding(horizontal = 16.dp, vertical = 12.dp)
            ) {
                // Drag handle (tap to expand/compact sheet)
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { isSheetExpanded = !isSheetExpanded }
                        .padding(vertical = 4.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Box(
                        modifier = Modifier
                            .width(40.dp)
                            .height(4.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(BorderSubtle)
                    )
                }

                Spacer(modifier = Modifier.height(6.dp))

                // Scrollable middle section
                Box(modifier = Modifier.weight(1f, fill = false)) {
                    if (isLoading) {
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
                                    onClick = { loadFaresAndRoute() },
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
                                    onClick = { loadFaresAndRoute() },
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
                                val subtitleText = buildString {
                                    append("${tier.capacity} Seats")
                                    if (etaMins != null && etaMins > 0) append(" • $etaMins min")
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
                                            RiderRepository.selectVehicleCategory(tier.code)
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
                    Text(
                        text = "Apply Promo →",
                        color = EmeraldGreen,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false,
                        modifier = Modifier.clickable { DialogController.show(RiderPopupType.PROMO_APPLIED) }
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
                                destLng = bookingDraft.destinationLng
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
