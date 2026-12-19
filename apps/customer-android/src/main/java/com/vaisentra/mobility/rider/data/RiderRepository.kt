package com.vaisentra.mobility.rider.data

import android.content.Context
import android.graphics.Bitmap
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Log
import com.google.gson.JsonParser
import retrofit2.Response
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.ByteArrayOutputStream
import java.security.MessageDigest
import java.util.UUID
import java.text.Normalizer
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

private val destinationSearchSynonyms = mapOf(
    // Hindi transliterations for frequently used Indian locality/place names.
    "gandhi" to listOf("गांधी"),
    "गांधी" to listOf("gandhi"),
    "maidan" to listOf("मैदान"),
    "मैदान" to listOf("maidan"),
    "chowk" to listOf("chauk", "chok", "चौक"),
    "chauk" to listOf("chowk", "chok", "चौक"),
    "chok" to listOf("chowk", "chauk", "चौक"),
    "चौक" to listOf("chowk", "chauk", "chok"),
    "bazaar" to listOf("bazar", "bajar", "बाजार", "बाज़ार"),
    "bazar" to listOf("bazaar", "bajar", "बाजार", "बाज़ार"),
    "bajar" to listOf("bazaar", "bazar", "बाजार", "बाज़ार"),
    "बाजार" to listOf("bazaar", "bazar", "bajar", "बाज़ार"),
    "बाज़ार" to listOf("bazaar", "bazar", "bajar", "बाजार"),
    "gali" to listOf("gully", "lane", "गली"),
    "gully" to listOf("gali", "lane", "गली"),
    "lane" to listOf("gali", "gully", "लेन", "गली"),
    "गली" to listOf("gali", "gully", "lane"),
    "mohalla" to listOf("मोहल्ला", "मुहल्ला"),
    "मोहल्ला" to listOf("mohalla", "मुहल्ला"),
    "मुहल्ला" to listOf("mohalla", "मोहल्ला"),
    "mandir" to listOf("temple", "मंदिर"),
    "temple" to listOf("mandir", "मंदिर"),
    "मंदिर" to listOf("mandir", "temple"),
    "masjid" to listOf("mosque", "मस्जिद"),
    "mosque" to listOf("masjid", "मस्जिद"),
    "मस्जिद" to listOf("masjid", "mosque"),
    "dukan" to listOf("shop", "दुकान"),
    "shop" to listOf("dukan", "दुकान"),
    "दुकान" to listOf("dukan", "shop")
)

internal fun expandDestinationSearchVariants(value: String, maxVariants: Int = 32): Set<String> {
    val normalized = normalizeDestinationSearchText(value)
    if (normalized.isBlank()) return emptySet()

    val tokens = normalized.split(" ")
    // Explore combinations of word variants, not just one word at a time. This
    // allows a Romanized query such as "Gandhi Maidan Chok" to match the fully
    // Hindi place name "गांधी मैदान चौक" while keeping requests bounded.
    val tokenOptions = tokens.map { token ->
        (destinationSearchSynonyms[token].orEmpty()
            .map(::normalizeDestinationSearchText) + token)
            .filter { it.isNotBlank() }
            .distinct()
    }
    val limit = maxVariants.coerceAtLeast(1)
    val variants = linkedSetOf(normalized)

    fun appendCombinations(index: Int, candidate: MutableList<String>) {
        if (variants.size >= limit) return
        if (index == tokenOptions.size) {
            variants.add(candidate.joinToString(" "))
            return
        }
        tokenOptions[index].forEach { option ->
            if (variants.size >= limit) return
            candidate.add(option)
            appendCombinations(index + 1, candidate)
            candidate.removeAt(candidate.lastIndex)
        }
    }

    appendCombinations(index = 0, candidate = mutableListOf())
    return variants
}

internal fun normalizeDestinationSearchText(value: String): String {
    val normalized = Normalizer.normalize(value, Normalizer.Form.NFKC).lowercase(Locale.ROOT)
    return normalized
        .map { char ->
            val category = Character.getType(char)
            val isCombiningMark = category == Character.NON_SPACING_MARK.toInt() ||
                category == Character.COMBINING_SPACING_MARK.toInt() ||
                category == Character.ENCLOSING_MARK.toInt()
            if (char.isLetterOrDigit() || isCombiningMark) char else ' '
        }
        .joinToString("")
        .trim()
        .replace(Regex("\\s+"), " ")
}

object RiderRepository {

    private const val TAG = "RiderRepository"
    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private var activeRideSyncJob: kotlinx.coroutines.Job? = null
    private val _activePoolTripId = MutableStateFlow<String?>(null)
    val activePoolTripId: StateFlow<String?> = _activePoolTripId.asStateFlow()

    internal var monotonicClockMs: () -> Long = {
        try {
            android.os.SystemClock.elapsedRealtime()
        } catch (_: Throwable) {
            System.nanoTime() / 1_000_000L
        }
    }

    private val otpCooldownEndElapsedMs = ConcurrentHashMap<String, Long>()
    private val otpIdempotencyKeys = ConcurrentHashMap<String, String>()

    var pendingOtpPhone: String
        get() = NetworkClient.getPendingOtpPhone().orEmpty()
        set(value) { NetworkClient.savePendingOtpPhone(value) }

    @Volatile
    var lastOtpIdempotencyKey: String? = null
        private set

    @Volatile
    private var lastGeocodedLat: Double = Double.NaN

    @Volatile
    private var lastGeocodedLng: Double = Double.NaN

    private val _mapboxPublicToken = MutableStateFlow("")
    val mapboxPublicToken: StateFlow<String> = _mapboxPublicToken.asStateFlow()

    private val _osmVectorTileTemplate = MutableStateFlow("")
    val osmVectorTileTemplate: StateFlow<String> = _osmVectorTileTemplate.asStateFlow()

    suspend fun refreshOsmVectorTileTemplate() {
        try {
            val response = NetworkClient.apiService.getMapboxConfig()
            val template = (response.body()?.get("osm_vector_tile_template") as? String)
                ?.trim().orEmpty()
            _osmVectorTileTemplate.value = template.takeIf {
                it.startsWith("https://") && it.contains("{z}") &&
                    it.contains("{x}") && it.contains("{y}")
            }.orEmpty()
        } catch (_: Exception) {
            _osmVectorTileTemplate.value = ""
        }
    }

    private val _mapboxAccessState = MutableStateFlow<MapboxAccessCheckResult?>(null)
    val mapboxAccessState: StateFlow<MapboxAccessCheckResult?> = _mapboxAccessState.asStateFlow()

    private val _mapboxTilesRenderedCount = MutableStateFlow(0)
    val mapboxTilesRenderedCount: StateFlow<Int> = _mapboxTilesRenderedCount.asStateFlow()

    internal fun recordMapboxTilesRendered() {
        _mapboxTilesRenderedCount.value = _mapboxTilesRenderedCount.value + 1
    }

    private val _liveDeviceLocation = MutableStateFlow<RiderLocationSample?>(null)
    val liveDeviceLocation: StateFlow<RiderLocationSample?> = _liveDeviceLocation.asStateFlow()

    private val _pickupStatusMessage = MutableStateFlow<String?>(null)
    val pickupStatusMessage: StateFlow<String?> = _pickupStatusMessage.asStateFlow()

    fun normalizeIndianPhone(raw: String): String =
        com.vaisentra.mobility.rider.data.normalizeIndianPhone(raw)

    fun getOtpCooldownRemainingSeconds(phone: String): Int {
        val normalized = normalizeIndianPhone(phone)
        if (normalized.isBlank()) return 0
        val deadline = otpCooldownEndElapsedMs[normalized]
        if (deadline != null) {
            val remainingMs = deadline - monotonicClockMs()
            if (remainingMs > 0L) {
                return ((remainingMs + 999L) / 1000L).toInt().coerceAtLeast(1)
            }
            otpCooldownEndElapsedMs.remove(normalized)
            NetworkClient.savePendingOtpCooldownSeconds(normalized, 0)
            return 0
        }
        // No in-memory deadline means this is a restored process; use the persisted
        // server cooldown deadline until the next OTP request establishes a new timer.
        return NetworkClient.getPendingOtpCooldownRemainingSeconds(normalized)
    }

    fun isOtpCooldownActive(phone: String): Boolean = getOtpCooldownRemainingSeconds(phone) > 0

    internal fun clearOtpCooldownStateForTesting() {
        otpCooldownEndElapsedMs.clear()
        otpIdempotencyKeys.clear()
        pendingOtpPhone = ""
        lastOtpIdempotencyKey = null
    }

    fun parseApiErrorMessage(raw: String?, defaultMessage: String = "An error occurred"): String {
        if (raw.isNullOrBlank()) return defaultMessage
        return try {
            val root = JsonParser.parseString(raw)
            if (!root.isJsonObject) {
                return if (raw.length < 120 && !raw.trim().startsWith("{")) raw else defaultMessage
            }
            val obj = root.asJsonObject
            val extracted = when {
                obj.has("error") -> {
                    val errEl = obj.get("error")
                    if (errEl != null && errEl.isJsonObject) {
                        val errObj = errEl.asJsonObject
                        when {
                            errObj.has("message") && errObj.get("message").isJsonPrimitive -> errObj.get("message").asString
                            errObj.has("detail") && errObj.get("detail").isJsonPrimitive -> errObj.get("detail").asString
                            else -> null
                        }
                    } else if (errEl != null && errEl.isJsonPrimitive) {
                        errEl.asString
                    } else null
                }
                obj.has("detail") -> {
                    val detailEl = obj.get("detail")
                    if (detailEl != null && detailEl.isJsonPrimitive) {
                        detailEl.asString
                    } else if (detailEl != null && detailEl.isJsonArray && detailEl.asJsonArray.size() > 0) {
                        val first = detailEl.asJsonArray.get(0)
                        if (first.isJsonObject && first.asJsonObject.has("msg")) {
                            first.asJsonObject.get("msg").asString
                        } else null
                    } else null
                }
                obj.has("message") && obj.get("message").isJsonPrimitive -> obj.get("message").asString
                else -> null
            }
            extracted?.takeIf { it.isNotBlank() } ?: defaultMessage
        } catch (_: Throwable) {
            if (raw.length < 120 && !raw.trim().startsWith("{")) raw else defaultMessage
        }
    }

    private val _categories = MutableStateFlow<List<VehicleCategoryDto>>(emptyList())
    val categories: StateFlow<List<VehicleCategoryDto>> = _categories.asStateFlow()

    private val _activeRide = MutableStateFlow<ActiveRideDto?>(null)
    val activeRide: StateFlow<ActiveRideDto?> = _activeRide.asStateFlow()

    private val _lastCompletedRide = MutableStateFlow<ActiveRideDto?>(null)
    val lastCompletedRide: StateFlow<ActiveRideDto?> = _lastCompletedRide.asStateFlow()

    private val _rideHistory = MutableStateFlow<List<ActiveRideDto>>(emptyList())
    val rideHistory: StateFlow<List<ActiveRideDto>> = _rideHistory.asStateFlow()

    // No local/demo balance is authoritative. Null means the server balance has not loaded.
    private val _wallet = MutableStateFlow<WalletBalanceDto?>(null)
    val wallet: StateFlow<WalletBalanceDto?> = _wallet.asStateFlow()

    private val _loyalty = MutableStateFlow(LoyaltySummaryDto())
    val loyalty: StateFlow<LoyaltySummaryDto> = _loyalty.asStateFlow()

    // 1. Dummy list hata kar emptyList() rakhein taaki asli Supabase data hi dikhe
    private val _emergencyContacts = MutableStateFlow<List<EmergencyContactDto>>(emptyList())
    val emergencyContacts: StateFlow<List<EmergencyContactDto>> = _emergencyContacts.asStateFlow()
    private val _savedPlaces = MutableStateFlow<List<SavedPlaceDto>>(emptyList())
    val savedPlaces: StateFlow<List<SavedPlaceDto>> = _savedPlaces.asStateFlow()

    private val _notifications = MutableStateFlow<List<NotificationItemDto>>(emptyList())
    val notifications: StateFlow<List<NotificationItemDto>> = _notifications.asStateFlow()

    private val _supportTickets = MutableStateFlow<List<SupportTicketDto>>(emptyList())
    val supportTickets: StateFlow<List<SupportTicketDto>> = _supportTickets.asStateFlow()

    private val _rideReceipt = MutableStateFlow<RideReceiptDto?>(null)
    val rideReceipt: StateFlow<RideReceiptDto?> = _rideReceipt.asStateFlow()

    private val _nearbyVehicles = MutableStateFlow<List<NearbyVehicleDto>>(emptyList())
    val nearbyVehicles: StateFlow<List<NearbyVehicleDto>> = _nearbyVehicles.asStateFlow()
    private val _pickupServiceability = MutableStateFlow<NearbyVehiclesResponse?>(null)
    val pickupServiceability: StateFlow<NearbyVehiclesResponse?> = _pickupServiceability.asStateFlow()

    private val _bookingDraft = MutableStateFlow(BookingDraftState())
    val bookingDraft: StateFlow<BookingDraftState> = _bookingDraft.asStateFlow()

    private val _fareRules = MutableStateFlow<List<FareRuleDto>>(emptyList())
    val fareRules: StateFlow<List<FareRuleDto>> = _fareRules.asStateFlow()

    private val _customerPreferences = MutableStateFlow<Map<String, Any>>(emptyMap())
    val customerPreferences: StateFlow<Map<String, Any>> = _customerPreferences.asStateFlow()

    private val _corporateAccount = MutableStateFlow<CorporateAccountDto?>(null)
    val corporateAccount: StateFlow<CorporateAccountDto?> = _corporateAccount.asStateFlow()

    private val _audioRecordingStatus = MutableStateFlow<AudioRecordingStatusResponse?>(null)
    val audioRecordingStatus: StateFlow<AudioRecordingStatusResponse?> = _audioRecordingStatus.asStateFlow()

    private val _isAudioRecordingActive = MutableStateFlow(false)
    val isAudioRecordingActive: StateFlow<Boolean> = _isAudioRecordingActive.asStateFlow()

    private val _giftCardConfig = MutableStateFlow<GiftCardConfigDto?>(null)
    val giftCardConfig: StateFlow<GiftCardConfigDto?> = _giftCardConfig.asStateFlow()

    private val _myGiftCards = MutableStateFlow<List<GiftCardSummaryDto>>(emptyList())
    val myGiftCards: StateFlow<List<GiftCardSummaryDto>> = _myGiftCards.asStateFlow()

    fun clearCompletedRide() {
        _lastCompletedRide.value = null
        _rideReceipt.value = null
    }

    fun clearSessionState() {
        activeRideSyncJob?.cancel()
        RiderWebSocketClient.disconnect()
        _activeRide.value = null
        _lastCompletedRide.value = null
        _rideReceipt.value = null
        _activePoolTripId.value = null
        _bookingDraft.value = BookingDraftState()
        _nearbyVehicles.value = emptyList()
        _pickupServiceability.value = null
        _liveDeviceLocation.value = null
        _pickupStatusMessage.value = null
        lastGeocodedLat = Double.NaN
        lastGeocodedLng = Double.NaN
    }

    suspend fun fetchFareRules() {
        try {
            val res = NetworkClient.apiService.getFareRules()
            if (res.isSuccessful && res.body() != null) {
                _fareRules.value = res.body()!!.filter { it.isActive }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
        }
    }

    fun reportPickupUnavailable(reason: String) {
        val clean = reason.trim().takeIf { it.isNotBlank() }
        _pickupStatusMessage.value = clean
    }

    fun onLocationPermissionDenied() {
        if (!_bookingDraft.value.hasValidPickup) {
            _pickupStatusMessage.value = "Location permission denied. Search pickup or choose on map."
        }
    }

    fun onGpsUnavailable() {
        if (!_bookingDraft.value.hasValidPickup) {
            _pickupStatusMessage.value = "GPS unavailable. Turn ON location, search pickup, or choose on map."
        }
    }

    fun updatePickupLocation(
        lat: Double,
        lng: Double,
        address: String? = null,
        source: PickupSource? = null
    ): Boolean {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) {
            if (!address.isNullOrBlank() && !_bookingDraft.value.hasValidPickup) {
                _pickupStatusMessage.value = address.trim()
            }
            return false
        }
        val prev = _bookingDraft.value
        val resolvedSource = when {
            source != null && source != PickupSource.UNSET -> source
            prev.pickupSource != PickupSource.UNSET -> prev.pickupSource
            else -> PickupSource.CURRENT_LOCATION
        }
        val cleanAddress = address?.trim()?.takeIf { it.isNotBlank() }
            ?: prev.pickupAddress.takeIf { it.isNotBlank() && prev.pickupLat == lat && prev.pickupLng == lng }
            ?: formatCoordinateLabel(lat, lng)

        val coordsChanged = prev.pickupLat != lat || prev.pickupLng != lng
        _bookingDraft.value = prev.copy(
            pickupLat = lat,
            pickupLng = lng,
            pickupAddress = cleanAddress,
            pickupSource = resolvedSource
        )
        _pickupStatusMessage.value = null
        if (coordsChanged) {
            scope.launch {
                refreshPickupAvailability(lat, lng)
            }
        }
        return true
    }

    internal fun resetBookingDraftForTesting() {
        _bookingDraft.value = BookingDraftState()
        _nearbyVehicles.value = emptyList()
        _pickupServiceability.value = null
        _liveDeviceLocation.value = null
        _pickupStatusMessage.value = null
        lastGeocodedLat = Double.NaN
        lastGeocodedLng = Double.NaN
    }

    private fun formatCoordinateLabel(lat: Double, lng: Double): String =
        String.format(java.util.Locale.US, "Selected Location (%.4f, %.4f)", lat, lng)

    suspend fun refreshPickupAvailability(lat: Double = _bookingDraft.value.pickupLat, lng: Double = _bookingDraft.value.pickupLng) {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) {
            _pickupServiceability.value = null
            _nearbyVehicles.value = emptyList()
            return
        }
        refreshPickupAvailabilityInternal(lat, lng) { targetLat, targetLng ->
            NetworkClient.apiService.getNearbyVehicles(targetLat, targetLng)
        }
    }

    internal suspend fun refreshPickupAvailabilityInternal(
        lat: Double,
        lng: Double,
        nearbyFetcher: suspend (Double, Double) -> retrofit2.Response<NearbyVehiclesResponse>
    ) {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) {
            _pickupServiceability.value = null
            _nearbyVehicles.value = emptyList()
            return
        }
        try {
            val vehRes = nearbyFetcher(lat, lng)
            if (vehRes.isSuccessful && vehRes.body() != null) {
                val availability = vehRes.body()!!
                _pickupServiceability.value = availability
                _nearbyVehicles.value = availability.vehicles
            } else {
                _pickupServiceability.value = null
                _nearbyVehicles.value = emptyList()
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
        }
    }

    suspend fun reverseGeocodeCoordinates(lat: Double, lng: Double): Result<String> {
        return reverseGeocodeCoordinatesInternal(
            lat = lat,
            lng = lng,
            backendReverse = { rLat, rLng ->
                NetworkClient.apiService.reverseGeocode(ReverseGeocodeRequest(rLat, rLng))
            },
            mapboxReverseFallback = { rLat, rLng ->
                reverseGeocodeViaMapboxFallback(rLat, rLng)
            }
        )
    }

    private suspend fun reverseGeocodeViaMapboxFallback(lat: Double, lng: Double): String? {
        val token = ensureMapboxTokenReady().trim()
        if (!MapboxTokenAndErrorEvaluator.isValidPublicToken(token)) return null
        return try {
            val url = "https://api.mapbox.com/geocoding/v5/mapbox.places/$lng,$lat.json?access_token=$token&limit=1"
            val req = Request.Builder().url(url).build()
            val bodyText = NetworkClient.newDirectClient(6, 6, false).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use ""
                resp.body?.string().orEmpty()
            }
            if (bodyText.isBlank()) return null
            val root = JsonParser.parseString(bodyText).asJsonObject
            val features = root.getAsJsonArray("features") ?: return null
            if (features.size() == 0) return null
            features.get(0).asJsonObject.get("place_name")?.asString?.trim()?.takeIf { it.isNotBlank() }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    internal suspend fun reverseGeocodeCoordinatesInternal(
        lat: Double,
        lng: Double,
        backendReverse: suspend (Double, Double) -> retrofit2.Response<ReverseGeocodeResponse>,
        mapboxReverseFallback: (suspend (Double, Double) -> String?)? = null
    ): Result<String> {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) {
            return Result.failure(IllegalArgumentException("Invalid coordinates for reverse geocoding."))
        }
        try {
            val geoRes = backendReverse(lat, lng)
            val formatted = geoRes.body()?.formattedAddress?.trim()
            if (geoRes.isSuccessful && !formatted.isNullOrBlank()) {
                lastGeocodedLat = lat
                lastGeocodedLng = lng
                return Result.success(formatted)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
        }

        if (mapboxReverseFallback != null) {
            try {
                val fallbackAddr = mapboxReverseFallback(lat, lng)?.trim()
                if (!fallbackAddr.isNullOrBlank()) {
                    lastGeocodedLat = lat
                    lastGeocodedLng = lng
                    return Result.success(fallbackAddr)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
            }
        }

        return Result.failure(IllegalStateException("Unable to resolve address for selected coordinates."))
    }

    suspend fun confirmPickupSelection(
        lat: Double,
        lng: Double,
        address: String?,
        source: PickupSource,
        resolveAddressIfBlank: Boolean = true
    ): Result<BookingDraftState> {
        return confirmPickupSelectionInternal(
            lat = lat,
            lng = lng,
            address = address,
            source = source,
            resolveAddressIfBlank = resolveAddressIfBlank,
            reverseGeocoder = { rLat, rLng -> reverseGeocodeCoordinates(rLat, rLng) },
            nearbyFetcher = { nLat, nLng -> NetworkClient.apiService.getNearbyVehicles(nLat, nLng) }
        )
    }

    internal suspend fun confirmPickupSelectionInternal(
        lat: Double,
        lng: Double,
        address: String?,
        source: PickupSource,
        resolveAddressIfBlank: Boolean = true,
        reverseGeocoder: suspend (Double, Double) -> Result<String>,
        nearbyFetcher: suspend (Double, Double) -> retrofit2.Response<NearbyVehiclesResponse>
    ): Result<BookingDraftState> {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng) || source == PickupSource.UNSET) {
            return Result.failure(IllegalArgumentException("Please select a valid pickup location."))
        }

        var resolvedAddress = address?.trim().orEmpty()
        if (resolvedAddress.isBlank() && resolveAddressIfBlank) {
            resolvedAddress = reverseGeocoder(lat, lng).getOrNull()?.trim().orEmpty()
        }
        if (resolvedAddress.isBlank()) {
            resolvedAddress = formatCoordinateLabel(lat, lng)
        }

        _bookingDraft.value = _bookingDraft.value.copy(
            pickupLat = lat,
            pickupLng = lng,
            pickupAddress = resolvedAddress,
            pickupSource = source,
            quotedFareRupees = null,
            selectedRouteIndex = 0,
            selectedRouteLabel = null,
            selectedRouteDistanceKm = null,
            selectedRouteDurationMinutes = null,
            selectedRoutePoints = emptyList()
        )
        _pickupStatusMessage.value = null
        refreshPickupAvailabilityInternal(lat, lng, nearbyFetcher)
        return Result.success(_bookingDraft.value)
    }

    fun updateDestination(address: String, lat: Double, lng: Double) {
        _bookingDraft.value = _bookingDraft.value.copy(
            destinationAddress = address,
            destinationLat = lat,
            destinationLng = lng,
            quotedFareRupees = null,
            selectedRouteIndex = 0,
            selectedRouteLabel = null,
            selectedRouteDistanceKm = null,
            selectedRouteDurationMinutes = null,
            selectedRoutePoints = emptyList()
        )
    }

    fun updateStops(stops: List<IntermediateStopInput>) {
        _bookingDraft.value = _bookingDraft.value.copy(
            stops = stops,
            quotedFareRupees = null,
            selectedRouteIndex = 0,
            selectedRouteLabel = null,
            selectedRouteDistanceKm = null,
            selectedRouteDurationMinutes = null,
            selectedRoutePoints = emptyList()
        )
    }

    fun selectRouteOption(
        routeIndex: Int,
        label: String? = null,
        distanceKm: Double? = null,
        durationMinutes: Double? = null,
        points: List<RoutePointDto> = emptyList()
    ) {
        _bookingDraft.value = _bookingDraft.value.copy(
            selectedRouteIndex = routeIndex.coerceIn(0, 2),
            selectedRouteLabel = label,
            selectedRouteDistanceKm = distanceKm?.takeIf { it > 0.0 },
            selectedRouteDurationMinutes = durationMinutes?.takeIf { it > 0.0 },
            selectedRoutePoints = points
        )
    }

    fun selectVehicleCategory(code: String, quotedFareRupees: Double? = null) {
        _bookingDraft.value = _bookingDraft.value.copy(
            selectedCategoryCode = code,
            quotedFareRupees = quotedFareRupees ?: _bookingDraft.value.quotedFareRupees
        )
    }

    fun updateQuotedFare(fareRupees: Double?) {
        _bookingDraft.value = _bookingDraft.value.copy(
            quotedFareRupees = fareRupees?.takeIf { it > 0.0 }
        )
    }

    fun applyValidatedPromo(code: String, discountRupees: Double) {
        val cleanCode = code.trim().uppercase()
        if (cleanCode.isBlank()) return
        _bookingDraft.value = _bookingDraft.value.copy(
            promoCode = cleanCode,
            promoDiscountRupees = discountRupees.coerceAtLeast(0.0)
        )
    }

    fun clearPromo() {
        _bookingDraft.value = _bookingDraft.value.copy(
            promoCode = null,
            promoDiscountRupees = null
        )
    }

    private fun haversineMeters(lat1: Double, lng1: Double, lat2: Double, lng2: Double): Double {
        val earthRadiusM = 6_371_000.0
        val dLat = Math.toRadians(lat2 - lat1)
        val dLng = Math.toRadians(lng2 - lng1)
        val a = sin(dLat / 2) * sin(dLat / 2) +
            cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) *
            sin(dLng / 2) * sin(dLng / 2)
        val c = 2 * atan2(sqrt(a), sqrt((1.0 - a).coerceAtLeast(0.0)))
        return earthRadiusM * c
    }

    suspend fun syncLiveLocationAndVehicles(
        lat: Double,
        lng: Double,
        forceUseAsPickup: Boolean = false
    ) {
        syncLiveLocationAndVehiclesInternal(
            lat = lat,
            lng = lng,
            forceUseAsPickup = forceUseAsPickup,
            reverseGeocoder = { rLat, rLng -> reverseGeocodeCoordinates(rLat, rLng) },
            nearbyFetcher = { nLat, nLng -> NetworkClient.apiService.getNearbyVehicles(nLat, nLng) }
        )
    }

    internal suspend fun syncLiveLocationAndVehiclesInternal(
        lat: Double,
        lng: Double,
        forceUseAsPickup: Boolean = false,
        reverseGeocoder: suspend (Double, Double) -> Result<String>,
        nearbyFetcher: suspend (Double, Double) -> retrofit2.Response<NearbyVehiclesResponse>
    ) {
        if (!NativeLocationEvaluator.isValidCoordinate(lat, lng)) return

        _liveDeviceLocation.value = RiderLocationSample(
            latitude = lat,
            longitude = lng,
            provider = "gps",
            accuracyMeters = 15f,
            timestampMs = System.currentTimeMillis()
        )

        val currentDraft = _bookingDraft.value
        // Once the rider confirms a manual pickup (MAP_PIN or SEARCH_RESULT), background GPS
        // ticks must never overwrite it; refresh serviceability using the selected pickup instead.
        if (!forceUseAsPickup && currentDraft.isPickupManuallyLocked) {
            refreshPickupAvailabilityInternal(currentDraft.pickupLat, currentDraft.pickupLng, nearbyFetcher)
            return
        }

        val movedFarEnough = !NativeLocationEvaluator.isValidCoordinate(currentDraft.pickupLat, currentDraft.pickupLng) ||
            haversineMeters(currentDraft.pickupLat, currentDraft.pickupLng, lat, lng) >= 20.0
        val shouldApplyPickup = forceUseAsPickup ||
            currentDraft.pickupSource == PickupSource.UNSET ||
            (currentDraft.pickupSource == PickupSource.CURRENT_LOCATION && movedFarEnough)

        if (!shouldApplyPickup) {
            val targetLat = if (currentDraft.hasValidPickup) currentDraft.pickupLat else lat
            val targetLng = if (currentDraft.hasValidPickup) currentDraft.pickupLng else lng
            refreshPickupAvailabilityInternal(targetLat, targetLng, nearbyFetcher)
            return
        }

        val initialAddr = if (
            !forceUseAsPickup &&
            currentDraft.pickupSource == PickupSource.CURRENT_LOCATION &&
            currentDraft.pickupAddress.isNotBlank() &&
            !movedFarEnough
        ) {
            currentDraft.pickupAddress
        } else {
            formatCoordinateLabel(lat, lng)
        }

        _bookingDraft.value = currentDraft.copy(
            pickupLat = lat,
            pickupLng = lng,
            pickupAddress = initialAddr,
            pickupSource = PickupSource.CURRENT_LOCATION,
            quotedFareRupees = if (movedFarEnough || forceUseAsPickup) null else currentDraft.quotedFareRupees,
            selectedRouteIndex = if (movedFarEnough || forceUseAsPickup) 0 else currentDraft.selectedRouteIndex,
            selectedRouteLabel = if (movedFarEnough || forceUseAsPickup) null else currentDraft.selectedRouteLabel,
            selectedRouteDistanceKm = if (movedFarEnough || forceUseAsPickup) null else currentDraft.selectedRouteDistanceKm,
            selectedRouteDurationMinutes = if (movedFarEnough || forceUseAsPickup) null else currentDraft.selectedRouteDurationMinutes,
            selectedRoutePoints = if (movedFarEnough || forceUseAsPickup) emptyList() else currentDraft.selectedRoutePoints
        )
        _pickupStatusMessage.value = null

        val shouldReverseGeocode = forceUseAsPickup ||
            !lastGeocodedLat.isFinite() ||
            !lastGeocodedLng.isFinite() ||
            initialAddr.startsWith("Selected Location") ||
            haversineMeters(lastGeocodedLat, lastGeocodedLng, lat, lng) >= 50.0

        coroutineScope {
            val geocodeJob = if (shouldReverseGeocode) {
                async {
                    val resolved = reverseGeocoder(lat, lng).getOrNull()?.trim()
                    if (!resolved.isNullOrBlank()) {
                        val latest = _bookingDraft.value
                        if (latest.pickupSource == PickupSource.CURRENT_LOCATION &&
                            latest.pickupLat == lat &&
                            latest.pickupLng == lng
                        ) {
                            _bookingDraft.value = latest.copy(pickupAddress = resolved)
                        }
                    }
                }
            } else {
                null
            }

            val vehiclesJob = async {
                refreshPickupAvailabilityInternal(lat, lng, nearbyFetcher)
            }

            geocodeJob?.await()
            vehiclesJob.await()
        }
    }

    suspend fun requestOtp(phone: String, appHash: String? = null): Result<OtpResponse> {
        return requestOtpInternal(phone, appHash) { request, idempotencyKey ->
            NetworkClient.apiService.sendOtp(request, idempotencyKey)
        }
    }

    internal suspend fun requestOtpInternal(
        phone: String,
        appHash: String? = null,
        sender: suspend (OtpSendRequest, String) -> retrofit2.Response<OtpResponse>
    ): Result<OtpResponse> {
        val normalized = normalizeIndianPhone(phone)
        if (normalized.filter { it.isDigit() }.length < 10) {
            return Result.failure(IllegalArgumentException("Please enter a valid mobile number."))
        }
        pendingOtpPhone = normalized

        val activeRemaining = getOtpCooldownRemainingSeconds(normalized)
        if (activeRemaining > 0) {
            return Result.success(
                OtpResponse(
                    message = "Verification code already sent. Please wait ${activeRemaining}s.",
                    resendCooldownSeconds = activeRemaining,
                    retryAfterSeconds = activeRemaining,
                    cooldownActive = true
                )
            )
        }

        val idempotencyKey = otpIdempotencyKeys.getOrPut(normalized) { UUID.randomUUID().toString() }
        lastOtpIdempotencyKey = idempotencyKey

        return try {
            val res = sender(OtpSendRequest(normalized, appHash), idempotencyKey)
            if (res.isSuccessful) {
                otpIdempotencyKeys.remove(normalized)
                val body = res.body() ?: OtpResponse()
                val cooldownSeconds = (body.resendCooldownSeconds ?: 60).coerceAtLeast(1)
                otpCooldownEndElapsedMs[normalized] = monotonicClockMs() + cooldownSeconds * 1000L
                NetworkClient.savePendingOtpCooldownSeconds(normalized, cooldownSeconds)
                Result.success(
                    body.copy(
                        resendCooldownSeconds = cooldownSeconds,
                        retryAfterSeconds = cooldownSeconds,
                        cooldownActive = false
                    )
                )
            } else if (res.code() == 429) {
                otpIdempotencyKeys.remove(normalized)
                val rawErr = res.errorBody()?.string()
                val headerRetry = res.headers()["Retry-After"]?.trim()?.toIntOrNull()
                val bodyRetry = rawErr?.let {
                    Regex("(\\d+)\\s*second").find(it)?.groupValues?.getOrNull(1)?.toIntOrNull()
                }
                val waitSeconds = (headerRetry ?: bodyRetry ?: 60).coerceAtLeast(1)
                otpCooldownEndElapsedMs[normalized] = monotonicClockMs() + waitSeconds * 1000L
                NetworkClient.savePendingOtpCooldownSeconds(normalized, waitSeconds)
                val msg = parseApiErrorMessage(
                    rawErr,
                    "Please wait ${waitSeconds}s before requesting another verification code."
                )
                Result.success(
                    OtpResponse(
                        message = msg,
                        resendCooldownSeconds = waitSeconds,
                        retryAfterSeconds = waitSeconds,
                        cooldownActive = true
                    )
                )
            } else {
                if (res.code() in 400..499) {
                    otpIdempotencyKeys.remove(normalized)
                    if (res.code() != 429) {
                        pendingOtpPhone = ""
                        NetworkClient.savePendingOtpCooldownSeconds(normalized, 0)
                    }
                }
                val fallbackMsg = if (res.code() == 503) {
                    "Verification service is temporarily unavailable. Please try again shortly."
                } else {
                    "Unable to send verification code (HTTP ${res.code()}). Please try again."
                }
                val error = parseApiErrorMessage(res.errorBody()?.string(), fallbackMsg)
                Result.failure(IllegalStateException(error))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun verifyOtp(
        phone: String,
        otp: String,
        role: String = "customer"
    ): Result<TokenResponse?> {
        return try {
            val normalized = normalizeIndianPhone(phone).ifBlank { phone.trim() }
            val request = OtpVerifyRequest(
                phoneNumber = normalized,
                otpCode = otp.trim(),
                role = role
            )

            val response = NetworkClient.apiService.verifyOtp(request)

            if (!response.isSuccessful) {
                val errorMessage = parseApiErrorMessage(
                    response.errorBody()?.string(),
                    "OTP verification failed (HTTP ${response.code()}). Please try again."
                )
                return Result.failure(Exception(errorMessage))
            }

            val authResponse = response.body()
                ?: return Result.failure(
                    Exception("Authentication response is empty")
                )

            val token = authResponse.accessToken.trim()

            if (token.isBlank()) {
                return Result.failure(
                    Exception("Backend returned an empty access token")
                )
            }

            // Persist the verified session before clearing the pending OTP marker. If the
            // process stops between these operations, startup sees the authenticated session.
            NetworkClient.setAuthToken(token, authResponse.refreshToken?.trim())
            clearCompletedRide()
            otpCooldownEndElapsedMs.remove(normalized)
            otpIdempotencyKeys.remove(normalized)
            pendingOtpPhone = ""
            NetworkClient.savePendingOtpCooldownSeconds(normalized, 0)
            com.vaisentra.mobility.rider.fcm.RiderFcmManager.syncTokenIfAuthenticated(force = true)

            Result.success(authResponse)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    sealed class UserMeFetchResult {
        data class Success(val user: UserMeResponse) : UserMeFetchResult()
        data class Unauthorized(val message: String) : UserMeFetchResult()
        data class TransientError(val message: String, val httpCode: Int? = null) : UserMeFetchResult()
    }

    suspend fun fetchCurrentUserMeResult(): UserMeFetchResult {
        return fetchCurrentUserMeResultInternal {
            NetworkClient.apiService.getCurrentUserMe()
        }
    }

    internal suspend fun fetchCurrentUserMeResultInternal(
        fetcher: suspend () -> retrofit2.Response<UserMeResponse>
    ): UserMeFetchResult {
        return try {
            val res = fetcher()
            val body = res.body()
            when {
                res.isSuccessful && body != null -> UserMeFetchResult.Success(body)
                res.code() == 401 -> UserMeFetchResult.Unauthorized(
                    parseApiErrorMessage(res.errorBody()?.string(), "Session expired. Please sign in again.")
                )
                else -> UserMeFetchResult.TransientError(
                    parseApiErrorMessage(res.errorBody()?.string(), "Unable to verify session (HTTP ${res.code()})."),
                    res.code()
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            UserMeFetchResult.TransientError(e.message ?: "Network error while checking session.")
        }
    }

    suspend fun fetchCurrentUserMe(): UserMeResponse? {
        return (fetchCurrentUserMeResult() as? UserMeFetchResult.Success)?.user
    }
    suspend fun cancelActiveRide(rideId: String, reason: String = "USER_CANCELLED"): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.cancelRide(rideId, mapOf("reason" to reason))
            if (res.isSuccessful) {
                updateActiveRideStatus(rideId, "CANCELLED")
                _activeRide.value = null
                Result.success(true)
            } else Result.failure(Exception("Failed to cancel"))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchRideReceipt(rideId: String): Result<RideReceiptDto?> {
        return try {
            val res = NetworkClient.apiService.getRideReceipt(rideId)
            if (res.isSuccessful && res.body() != null) {
                val receipt = res.body()!!
                _rideReceipt.value = receipt
                val completed = _lastCompletedRide.value
                if (completed != null && completed.id == rideId) {
                    _lastCompletedRide.value = buildCompletedRideSnapshot(completed, receipt)
                }
                Result.success(receipt)
            } else Result.success(_rideReceipt.value)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.success(_rideReceipt.value)
        }
    }

    suspend fun triggerSos(lat: Double, lng: Double, rideId: String? = null): Result<Boolean> {
        return try {
            val targetRide = rideId ?: _activeRide.value?.id
            val res = NetworkClient.apiService.triggerSos(SosTriggerRequest(targetRide, lat, lng))
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun initiateSplitFare(rideId: String, coPassengerPhones: List<String>): Result<Map<String, Any>> {
        return try {
            val req = SplitFareRequest(
                rideId = rideId,
                coPassengerPhones = coPassengerPhones
            )
            val res = NetworkClient.apiService.splitFare(req)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(IllegalStateException("Split fare failed: ${res.code()} ${res.message()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchSupportTickets(): Result<List<SupportTicketDto>> {
        return try {
            val response = NetworkClient.apiService.getSupportTickets()
            val body = response.body()
            if (response.isSuccessful && body != null) {
                _supportTickets.value = body
                Result.success(body)
            } else {
                Result.failure(Exception("Support inbox unavailable (HTTP " + response.code() + ")."))
            }
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            Result.failure(e)
        }
    }

    suspend fun createSupportTicket(
        subject: String,
        category: String,
        description: String,
        rideId: String? = null
    ): Result<Map<String, Any>> {
        return try {
            val payload = mutableMapOf<String, Any>(
                "subject" to subject.trim(),
                "category" to category.trim().uppercase(),
                "description" to description.trim(),
                "priority" to "MEDIUM"
            )
            if (!rideId.isNullOrBlank()) payload["ride_id"] = rideId
            val response = NetworkClient.apiService.createSupportTicket(payload)
            val body = response.body()
            if (response.isSuccessful && body != null) {
                val duplicate = body["status"]?.toString() == "DUPLICATE_WARNING"
                val existingId = body["existing_ticket_id"]?.toString().orEmpty()
                val ticketId = if (duplicate) existingId else body["ticket_id"]?.toString().orEmpty()
                if (ticketId.isBlank()) {
                    Result.failure(Exception(body["message"]?.toString() ?: "Support ticket creation returned no ticket ID."))
                } else {
                    fetchSupportTickets()
                    Result.success(
                        if (duplicate) mapOf("ticket_id" to ticketId, "duplicate_warning" to true)
                        else body
                    )
                }
            } else {
                Result.failure(Exception(body?.get("message")?.toString() ?: "Support ticket creation failed (HTTP " + response.code() + ")."))
            }
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            Result.failure(e)
        }
    }

    suspend fun getSupportTicketMessages(ticketId: String): Result<List<Map<String, Any>>> {
        return try {
            val response = NetworkClient.apiService.getTicketMessages(ticketId)
            val body = response.body()
            if (response.isSuccessful && body != null) Result.success(body)
            else Result.failure(Exception("Could not load support conversation (HTTP " + response.code() + ")."))
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            Result.failure(e)
        }
    }

    suspend fun fetchLoyaltySummary(): Result<LoyaltySummaryDto> {
        return try {
            val res = NetworkClient.apiService.getLoyaltySummary()
            if (res.isSuccessful && res.body() != null) {
                _loyalty.value = res.body()!!
                Result.success(res.body()!!)
            } else Result.success(_loyalty.value)
        } catch (e: Exception) {
            Result.success(_loyalty.value)
        }
    }

    suspend fun fetchNotifications(): Result<List<NotificationItemDto>> {
        return try {
            val res = NetworkClient.apiService.getNotifications()
            val inbox = res.body()
            if (res.isSuccessful && inbox != null) {
                _notifications.value = inbox.items
                Result.success(inbox.items)
            } else {
                Result.failure(
                    IllegalStateException("Notifications unavailable: HTTP ${res.code()}")
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun markNotificationRead(notificationId: String): Result<Boolean> {
        val cleanId = notificationId.trim()
        if (cleanId.isBlank()) {
            return Result.failure(IllegalArgumentException("Notification id is required."))
        }
        return try {
            val response = NetworkClient.apiService.markNotificationRead(cleanId)
            if (response.isSuccessful) {
                _notifications.value = _notifications.value.map { item ->
                    if (item.id == cleanId) item.copy(isRead = true) else item
                }
                Result.success(true)
            } else {
                Result.failure(
                    IllegalStateException("Could not mark notification as read: HTTP ${response.code()}")
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    /** Runs independently of a screen lifecycle so navigation cannot cancel the read request. */
    fun markNotificationReadAsync(notificationId: String) {
        scope.launch {
            markNotificationRead(notificationId).onFailure { error ->
                Log.w(TAG, "Could not mark notification as read: ${error.message}")
            }
        }
    }


    suspend fun fetchSavedPlaces(): Result<List<SavedPlaceDto>> {
        return try {
            val res = NetworkClient.apiService.getSavedPlaces()
            if (res.isSuccessful && res.body() != null) {
                _savedPlaces.value = res.body()!!
                Result.success(res.body()!!)
            } else {
                _savedPlaces.value = emptyList()
                Result.success(emptyList())
            }
        } catch (e: Exception) {
            _savedPlaces.value = emptyList()
            Result.failure(e)
        }
    }

    suspend fun addSavedPlace(name: String, address: String, lat: Double, lng: Double, tag: String = "FAVORITE"): Result<SavedPlaceDto> {
        return try {
            val payload = mapOf(
                "label" to name.trim(),
                "address" to address.trim(),
                "latitude" to lat,
                "longitude" to lng
            )
            val res = NetworkClient.apiService.addSavedPlace(payload)
            if (res.isSuccessful && res.body() != null) {
                fetchSavedPlaces()
                val created = SavedPlaceDto(
                    id = res.body()?.get("id")?.toString() ?: "",
                    name = name,
                    address = address,
                    latitude = lat,
                    longitude = lng,
                    tag = tag
                )
                Result.success(created)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Failed to save place")
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun deleteSavedPlace(placeId: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.deleteSavedPlace(placeId)
            if (res.isSuccessful) {
                _savedPlaces.value = _savedPlaces.value.filterNot { it.id == placeId }
                Result.success(true)
            } else {
                Result.failure(Exception("Failed to delete place: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun resolveDestinationCoordinatesStrict(
        address: String,
        proximityLat: Double? = null,
        proximityLng: Double? = null
    ): Result<MapSearchResult> {
        val cleanQuery = address.trim()
        val queryVariants = expandDestinationSearchVariants(cleanQuery)
        if (queryVariants.isEmpty()) {
            return Result.failure(IllegalArgumentException("Please enter a valid destination address."))
        }
        val hasValidProx = proximityLat != null && proximityLng != null &&
            NativeLocationEvaluator.isValidCoordinate(proximityLat, proximityLng)
        val sessionToken = UUID.randomUUID().toString()

        val candidates = searchPlaces(
            query = cleanQuery,
            sessionToken = sessionToken,
            proximityLat = if (hasValidProx) proximityLat else null,
            proximityLng = if (hasValidProx) proximityLng else null
        )
        val resolved = candidates.mapNotNull { candidate ->
            when {
                candidate.hasValidCoordinates -> candidate
                candidate.mapboxId.isNotBlank() -> retrievePlaceDetails(candidate.mapboxId, sessionToken)
                    ?.takeIf { it.hasValidCoordinates }
                else -> null
            }
        }
        val exactMatches = resolved.filter { candidate ->
            val nameKey = normalizeDestinationSearchText(candidate.name)
            val addressKey = normalizeDestinationSearchText(candidate.fullAddress)
            nameKey in queryVariants || addressKey in queryVariants
        }.distinctBy { "${it.latitude},${it.longitude}" }

        if (exactMatches.size == 1) {
            return Result.success(exactMatches.single())
        }
        if (exactMatches.size > 1) {
            return Result.failure(
                IllegalStateException(
                    "More than one place has this exact name. Select the correct locality from the suggestions."
                )
            )
        }

        return Result.failure(
            IllegalStateException(
                "We could not verify a matching place for \"$cleanQuery\". Choose the correct result from suggestions or refine the name with its area."
            )
        )
    }

    suspend fun resolveDestinationCoordinates(query: String, fallbackLat: Double, fallbackLng: Double): MapSearchResult {
        val cleanQuery = query.trim()
        val hasValidFallback = NativeLocationEvaluator.isValidCoordinate(fallbackLat, fallbackLng)
        return resolveDestinationCoordinatesStrict(
            address = cleanQuery,
            proximityLat = if (hasValidFallback) fallbackLat else null,
            proximityLng = if (hasValidFallback) fallbackLng else null
        ).getOrElse {
            // Never fabricate pickup coordinates on geocoding failure (MAP-004)
            MapSearchResult(
                name = cleanQuery,
                fullAddress = cleanQuery,
                latitude = 0.0,
                longitude = 0.0
            )
        }
    }

    suspend fun fetchSharedPoolEstimate(categoryId: String, seats: Int = 1): Result<SharedEstimateResponseDto> {
        return try {
            val draft = _bookingDraft.value
            val req = SharedEstimateRequestDto(
                categoryId = categoryId,
                pickupLatitude = draft.pickupLat,
                pickupLongitude = draft.pickupLng,
                destinationLatitude = draft.destinationLat,
                destinationLongitude = draft.destinationLng,
                seatsRequested = seats
            )
            val res = NetworkClient.apiService.getSharedPoolEstimate(req)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(Exception("Pool estimation failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }





    suspend fun bookSharedPool(req: PoolBookingRequest): Result<PoolTripDto?> {
        return try {
            clearCompletedRide()
            val res = NetworkClient.apiService.bookPool(req)
            if (res.isSuccessful) {
                val body = res.body()
                body?.id?.takeIf { it.isNotBlank() }?.let { _activePoolTripId.value = it }
                val rideId = body?.rideId?.takeIf { it.isNotBlank() }
                if (rideId != null) {
                    fetchActiveRide()
                    RiderWebSocketClient.connectRideTracking(rideId)
                }
                Result.success(body)
            } else {
                Result.failure(Exception(parseApiErrorMessage(res.errorBody()?.string(), "Failed to book pool")))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchVehicleCategories(): Result<List<VehicleCategoryDto>> {
        return try {
            val response = NetworkClient.apiService.getVehicleCategories()
            if (response.isSuccessful && response.body() != null) {
                val list = response.body()!!
                _categories.value = list
                Result.success(list)
            } else {
                val raw = response.errorBody()?.string()
                val err = parseApiErrorMessage(raw, "Failed to load vehicle categories: HTTP ${response.code()}")
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            Result.failure(e)
        }
    }

    sealed class FareCompareException(message: String, cause: Throwable? = null) : Exception(message, cause) {
        class NetworkError(message: String, cause: Throwable? = null) : FareCompareException(message, cause)
        class MissingFareConfiguration(message: String) : FareCompareException(message)
        class HttpError(val code: Int, message: String) : FareCompareException(message)
    }

    /**
     * Compute bounded retry delay (ms) for HTTP 429 responses.
     * Honors numeric Retry-After headers up to 10s; refuses long cooldown waits so callers fail fast cleanly.
     */
    internal fun computeRateLimitRetryDelayMs(
        retryAfterHeader: String?,
        retryAttempt: Int,
        maxRetryWaitMs: Long = 8_000L
    ): Long? {
        val headerSeconds = retryAfterHeader?.trim()?.toLongOrNull()
        if (headerSeconds != null) {
            if (headerSeconds > 10L) return null
            return (headerSeconds.coerceAtLeast(1L) * 1000L).coerceAtMost(maxRetryWaitMs)
        }
        val defaultWaitMs = (1000L shl retryAttempt.coerceIn(0, 3)).coerceAtMost(4_000L)
        return defaultWaitMs.coerceAtMost(maxRetryWaitMs)
    }

    internal suspend fun compareFaresWithExecutor(
        pickupLat: Double,
        pickupLng: Double,
        destLat: Double,
        destLng: Double,
        routeIndex: Int = _bookingDraft.value.selectedRouteIndex,
        maxRateLimitRetries: Int = 2,
        waitFn: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) },
        executor: suspend (FareCompareRequest) -> Response<List<VehicleFareComparisonDto>> = {
            NetworkClient.apiService.compareVehicleFares(it)
        }
    ): Result<List<VehicleFareComparisonDto>> {
        val request = FareCompareRequest(
            pickupLatitude = pickupLat,
            pickupLongitude = pickupLng,
            destinationLatitude = destLat,
            destinationLongitude = destLng,
            routeIndex = routeIndex.coerceIn(0, 2)
        )
        var attempt = 0
        while (true) {
            try {
                val response = executor(request)
                if (response.isSuccessful && response.body() != null) {
                    return Result.success(response.body()!!)
                }
                val code = response.code()
                val raw = response.errorBody()?.string()
                val retryAfterHeader = response.headers()["Retry-After"]
                if (code == 429 && attempt < maxRateLimitRetries) {
                    val waitMs = computeRateLimitRetryDelayMs(retryAfterHeader, attempt)
                    if (waitMs != null) {
                        try {
                            Log.w(TAG, "Fare calculation rate-limited (HTTP 429), retrying attempt=${attempt + 1} waitMs=$waitMs")
                        } catch (_: Throwable) {
                        }
                        attempt += 1
                        waitFn(waitMs)
                        continue
                    }
                }
                val fallback = if (code == 429) {
                    val waitSec = retryAfterHeader?.trim()?.toLongOrNull()
                    if (waitSec != null && waitSec > 0) {
                        "Too many fare requests right now. Please wait ${waitSec}s and retry."
                    } else {
                        "Fare calculation temporarily rate-limited (HTTP 429). Please try again shortly."
                    }
                } else {
                    "Fare calculation unavailable: HTTP $code"
                }
                val err = parseApiErrorMessage(raw, fallback)
                return if (code == 404) {
                    Result.failure(FareCompareException.MissingFareConfiguration(err))
                } else {
                    Result.failure(FareCompareException.HttpError(code, err))
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                return if (e is java.io.IOException) {
                    Result.failure(FareCompareException.NetworkError("Network connection error. Please check your internet connection.", e))
                } else {
                    Result.failure(e)
                }
            }
        }
    }

    suspend fun compareFares(
        pickupLat: Double, pickupLng: Double,
        destLat: Double, destLng: Double,
        routeIndex: Int = _bookingDraft.value.selectedRouteIndex
    ): Result<List<VehicleFareComparisonDto>> = compareFaresWithExecutor(
        pickupLat = pickupLat,
        pickupLng = pickupLng,
        destLat = destLat,
        destLng = destLng,
        routeIndex = routeIndex
    )

    suspend fun fetchRidePersistedRoute(rideId: String): RidePersistedRouteResponse? {
        if (rideId.isBlank()) return null
        return try {
            val response = NetworkClient.apiService.getRidePersistedRoute(rideId)
            if (response.isSuccessful) response.body() else null
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    suspend fun createRideBooking(
        pickupAddress: String,
        destinationAddress: String,
        categoryId: String,
        estimateId: String? = null,
        paymentMethod: String = "UPI",
        bookingMode: String = "STANDARD",
        businessCostCenter: String? = null,
        pickupLat: Double,
        pickupLng: Double,
        destLat: Double,
        destLng: Double,
        bookingForSelf: Boolean = true,
        passengerName: String? = null,
        passengerPhone: String? = null,
        stops: List<IntermediateStopInput>? = _bookingDraft.value.stops.takeIf { it.isNotEmpty() },
        selectedRouteIndex: Int = _bookingDraft.value.selectedRouteIndex
    ): Result<ActiveRideDto> {
        return createRideBookingInternal(
            pickupAddress = pickupAddress,
            destinationAddress = destinationAddress,
            categoryId = categoryId,
            estimateId = estimateId,
            paymentMethod = paymentMethod,
            bookingMode = bookingMode,
            businessCostCenter = businessCostCenter,
            pickupLat = pickupLat,
            pickupLng = pickupLng,
            destLat = destLat,
            destLng = destLng,
            bookingForSelf = bookingForSelf,
            passengerName = passengerName,
            passengerPhone = passengerPhone,
            stops = stops,
            selectedRouteIndex = selectedRouteIndex
        ) { req, idemKey ->
            NetworkClient.apiService.requestRide(req, idemKey)
        }
    }

    internal suspend fun createRideBookingInternal(
        pickupAddress: String,
        destinationAddress: String,
        categoryId: String,
        estimateId: String? = null,
        paymentMethod: String = "UPI",
        bookingMode: String = "STANDARD",
        businessCostCenter: String? = null,
        pickupLat: Double,
        pickupLng: Double,
        destLat: Double,
        destLng: Double,
        bookingForSelf: Boolean = true,
        passengerName: String? = null,
        passengerPhone: String? = null,
        stops: List<IntermediateStopInput>? = _bookingDraft.value.stops.takeIf { it.isNotEmpty() },
        selectedRouteIndex: Int = _bookingDraft.value.selectedRouteIndex,
        userIdProvider: () -> String? = { NetworkClient.currentUserId() },
        sessionStore: CheckoutSessionStore = NetworkClient.checkoutSessionStore,
        onRideCreated: ((ActiveRideDto) -> Unit)? = { ride ->
            _activeRide.value = ride
            RiderWebSocketClient.connectRideTracking(ride.id)
            startActiveRideSyncLoop(ride.id)
        },
        sender: suspend (RideBookingRequest, String) -> retrofit2.Response<ActiveRideDto>
    ): Result<ActiveRideDto> {
        val cleanPickup = pickupAddress.trim()
        val cleanDest = destinationAddress.trim()
        if (!NativeLocationEvaluator.isValidCoordinate(pickupLat, pickupLng) || cleanPickup.isBlank()) {
            return Result.failure(IllegalStateException("Valid pickup location and coordinates are required before booking."))
        }
        if (!NativeLocationEvaluator.isValidCoordinate(destLat, destLng) || cleanDest.isBlank()) {
            return Result.failure(IllegalStateException("Valid destination location and coordinates are required before booking."))
        }
        return try {
            clearCompletedRide()
            val request = RideBookingRequest(
                estimateId = estimateId,
                categoryId = categoryId,
                pickupAddress = cleanPickup,
                destinationAddress = cleanDest,
                pickupLatitude = pickupLat,
                pickupLongitude = pickupLng,
                destinationLatitude = destLat,
                destinationLongitude = destLng,
                paymentMethod = paymentMethod,
                bookingMode = bookingMode,
                businessCostCenter = businessCostCenter,
                promoCode = _bookingDraft.value.promoCode,
                bookingForSelf = bookingForSelf,
                passengerName = passengerName,
                passengerPhone = passengerPhone,
                stops = stops,
                selectedRouteIndex = selectedRouteIndex.coerceIn(0, 2)
            )
            val bookingFingerprint = MessageDigest.getInstance("SHA-256")
                .digest(request.copy(estimateId = null).toString().toByteArray(Charsets.UTF_8))
                .joinToString("") { "%02x".format(it.toInt() and 0xff) }
            val bookingIntentKey = "RIDE_BOOKING_${userIdProvider() ?: "unknown"}_$bookingFingerprint"
            val idempotencyKey = sessionStore
                .getOrCreateScopedIdempotencyKey(bookingIntentKey, "ride_booking")
            val response = sender(request, idempotencyKey)
            if (response.isSuccessful && response.body() != null) {
                val ride = resolveActiveRideFields(response.body()!!)
                sessionStore.clearScopedIdempotencyKey(bookingIntentKey)
                onRideCreated?.invoke(ride)
                Result.success(ride)
            } else {
                val raw = response.errorBody()?.string()
                val errBody = parseApiErrorMessage(raw, "Booking failed: HTTP ${response.code()}")
                Result.failure(Exception(errBody))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    private fun resolveActiveRideFields(
        ride: ActiveRideDto,
        previous: ActiveRideDto? = null
    ): ActiveRideDto {
        val sameRidePrev = previous?.takeIf { it.id == ride.id }
        return ride.copy(
            driverName = ride.driver?.name?.takeIf { it.isNotBlank() } ?: ride.driverName,
            driverPhone = ride.driver?.phone?.takeIf { it.isNotBlank() } ?: ride.driverPhone,
            driverRating = ride.driver?.rating ?: ride.driverRating,
            vehiclePlate = ride.driver?.vehiclePlate?.takeIf { it.isNotBlank() } ?: ride.vehiclePlate,
            vehicleModel = ride.driver?.vehicleModel?.takeIf { it.isNotBlank() } ?: ride.vehicleModel,
            driverLat = ride.driverLat ?: sameRidePrev?.driverLat,
            driverLng = ride.driverLng ?: sameRidePrev?.driverLng,
            speedKmh = ride.speedKmh ?: sameRidePrev?.speedKmh
        )
    }

    private fun buildCompletedRideSnapshot(
        ride: ActiveRideDto,
        receipt: RideReceiptDto?
    ): ActiveRideDto {
        val totalCents = if (receipt != null && receipt.totalAmountRupees > 0.0) {
            kotlin.math.round(receipt.totalAmountRupees * 100.0).toInt()
        } else {
            ride.totalFareCents
        }
        return resolveActiveRideFields(ride).copy(
            status = "COMPLETED",
            totalFareCents = totalCents,
            paymentMethod = receipt?.paymentMethod ?: ride.paymentMethod,
            paymentStatus = receipt?.paymentStatus ?: ride.paymentStatus
        )
    }

    private suspend fun tryFetchReceipt(rideId: String): RideReceiptDto? {
        return try {
            val receiptRes = NetworkClient.apiService.getRideReceipt(rideId)
            if (receiptRes.isSuccessful) receiptRes.body() else null
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    private suspend fun fetchRideDetailsById(rideId: String): ActiveRideDto? {
        if (rideId.isBlank()) return null
        return try {
            val response = NetworkClient.apiService.getRideDetails(rideId)
            response.body()?.takeIf { response.isSuccessful && it.id == rideId }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    private fun startActiveRideSyncLoop(rideId: String) {
        activeRideSyncJob?.cancel()
        activeRideSyncJob = scope.launch {
            while (_activeRide.value != null &&
                _activeRide.value?.status?.trim()?.uppercase() !in listOf("COMPLETED", "CANCELLED", "EXPIRED")
            ) {
                // Wait on socket state instead of waking every 4 seconds while the
                // live stream is healthy. Keep a short REST recovery cadence offline.
                val socketConnected = RiderWebSocketClient.connectedRideId.value == rideId
                val waitMs = if (socketConnected) 45_000L else 4_000L
                val connectionChanged = withTimeoutOrNull(waitMs) {
                    RiderWebSocketClient.connectedRideId.first {
                        (it == rideId) != socketConnected
                    }
                    true
                } ?: false
                if (connectionChanged) continue

                try {
                    val prev = _activeRide.value
                    val res = NetworkClient.apiService.getActiveRide()
                    val updated = res.body()?.activeRide
                    val updatedStatus = updated?.status?.trim()?.uppercase().orEmpty()
                    if (res.isSuccessful && updated != null && updated.id == rideId &&
                        updatedStatus !in listOf("COMPLETED", "CANCELLED", "EXPIRED")
                    ) {
                        _activeRide.value = resolveActiveRideFields(updated, prev)
                    } else if (res.isSuccessful && updated != null && updated.id == rideId &&
                        updatedStatus == "COMPLETED"
                    ) {
                        val receipt = tryFetchReceipt(rideId)
                        if (receipt != null) {
                            _rideReceipt.value = receipt
                        }
                        _lastCompletedRide.value = buildCompletedRideSnapshot(updated, receipt)
                        _activeRide.value = null
                        RiderWebSocketClient.disconnect()
                    } else if (res.isSuccessful && updated != null && updated.id == rideId &&
                        updatedStatus in listOf("CANCELLED", "EXPIRED")
                    ) {
                        _activeRide.value = resolveActiveRideFields(updated, prev).copy(status = updatedStatus)
                        RiderWebSocketClient.disconnect()
                    } else if (res.isSuccessful && updated == null) {
                        val rideDetails = fetchRideDetailsById(rideId)
                        val detailStatus = rideDetails?.status?.trim()?.uppercase().orEmpty()
                        when {
                            rideDetails != null && detailStatus == "COMPLETED" -> {
                                val receipt = tryFetchReceipt(rideId)
                                if (receipt != null) {
                                    _rideReceipt.value = receipt
                                }
                                _lastCompletedRide.value = buildCompletedRideSnapshot(rideDetails, receipt)
                                _activeRide.value = null
                                RiderWebSocketClient.disconnect()
                            }
                            rideDetails != null && detailStatus in listOf("CANCELLED", "EXPIRED") -> {
                                _activeRide.value = resolveActiveRideFields(rideDetails, prev)
                                    .copy(status = detailStatus)
                                RiderWebSocketClient.disconnect()
                            }
                            rideDetails != null -> {
                                _activeRide.value = resolveActiveRideFields(rideDetails, prev)
                            }
                            prev != null && prev.id == rideId &&
                                prev.status.trim().uppercase() in listOf("CANCELLED", "EXPIRED") -> {
                                // Preserve a terminal WebSocket result if the detail fetch is temporarily unavailable.
                                _activeRide.value = prev
                                RiderWebSocketClient.disconnect()
                            }
                            else -> {
                                if (prev != null && prev.id == rideId) {
                                    val receipt = tryFetchReceipt(prev.id)
                                    if (receipt != null) {
                                        _rideReceipt.value = receipt
                                        _lastCompletedRide.value = buildCompletedRideSnapshot(prev, receipt)
                                    }
                                }
                                _activeRide.value = null
                                RiderWebSocketClient.disconnect()
                            }
                        }
                    } else if (res.code() == 404) {
                        _activeRide.value = null
                        RiderWebSocketClient.disconnect()
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                }
            }
        }
    }

    suspend fun fetchActiveRide(): Result<ActiveRideDto?> {
        return try {
            val prev = _activeRide.value
            val res = NetworkClient.apiService.getActiveRide()
            if (res.isSuccessful) {
                val ride = res.body()?.activeRide
                val normalizedStatus = ride?.status?.trim()?.uppercase().orEmpty()
                if (ride != null && normalizedStatus !in listOf("COMPLETED", "CANCELLED", "EXPIRED")) {
                    val resolved = resolveActiveRideFields(ride, prev)
                    _activeRide.value = resolved
                    RiderWebSocketClient.connectRideTracking(ride.id)
                    startActiveRideSyncLoop(ride.id)
                    Result.success(resolved)
                } else if (ride != null && normalizedStatus == "COMPLETED") {
                    val receipt = tryFetchReceipt(ride.id)
                    if (receipt != null) {
                        _rideReceipt.value = receipt
                    }
                    _lastCompletedRide.value = buildCompletedRideSnapshot(ride, receipt)
                    _activeRide.value = null
                    activeRideSyncJob?.cancel()
                    RiderWebSocketClient.disconnect()
                    Result.success(null)
                } else if (ride != null && normalizedStatus in listOf("CANCELLED", "EXPIRED")) {
                    val resolved = resolveActiveRideFields(ride, prev).copy(status = normalizedStatus)
                    _activeRide.value = resolved
                    activeRideSyncJob?.cancel()
                    RiderWebSocketClient.disconnect()
                    Result.success(resolved)
                } else {
                    val previousStatus = prev?.status?.trim()?.uppercase().orEmpty()
                    val rideDetails = if (ride == null && prev != null && prev.id.isNotBlank()) {
                        fetchRideDetailsById(prev.id)
                    } else null
                    val detailStatus = rideDetails?.status?.trim()?.uppercase().orEmpty()
                    when {
                        rideDetails != null && detailStatus == "COMPLETED" -> {
                            val receipt = tryFetchReceipt(rideDetails.id)
                            if (receipt != null) {
                                _rideReceipt.value = receipt
                            }
                            _lastCompletedRide.value = buildCompletedRideSnapshot(rideDetails, receipt)
                            _activeRide.value = null
                            activeRideSyncJob?.cancel()
                            RiderWebSocketClient.disconnect()
                            Result.success(null)
                        }
                        rideDetails != null && detailStatus in listOf("CANCELLED", "EXPIRED") -> {
                            val resolved = resolveActiveRideFields(rideDetails, prev).copy(status = detailStatus)
                            _activeRide.value = resolved
                            activeRideSyncJob?.cancel()
                            RiderWebSocketClient.disconnect()
                            Result.success(resolved)
                        }
                        rideDetails != null -> {
                            val resolved = resolveActiveRideFields(rideDetails, prev)
                            _activeRide.value = resolved
                            RiderWebSocketClient.connectRideTracking(resolved.id)
                            startActiveRideSyncLoop(resolved.id)
                            Result.success(resolved)
                        }
                        previousStatus in listOf("CANCELLED", "EXPIRED") && prev != null -> {
                            // Do not erase a terminal result already received over the ride socket.
                            _activeRide.value = prev
                            activeRideSyncJob?.cancel()
                            RiderWebSocketClient.disconnect()
                            Result.success(prev)
                        }
                        else -> {
                            _activeRide.value = null
                            activeRideSyncJob?.cancel()
                            RiderWebSocketClient.disconnect()
                            Result.success(null)
                        }
                    }
                }
            } else if (res.code() == 404) {
                _activeRide.value = null
                activeRideSyncJob?.cancel()
                RiderWebSocketClient.disconnect()
                Result.success(null)
            } else {
                // Preserve cached active ride across transient 5xx responses
                Result.failure(IllegalStateException("Active ride check failed: HTTP ${res.code()}"))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // Preserve cached active ride across transient network errors
            Result.failure(e)
        }
    }

    suspend fun triggerDispatchSearch(rideId: String, maxRings: Int = 3): Result<DispatchSearchResponseDto> {
        return triggerDispatchSearchInternal(
            rideId = rideId,
            maxRings = maxRings,
            onSyncRide = { fetchActiveRide() }
        ) { req ->
            NetworkClient.apiService.triggerDispatchSearch(req)
        }
    }

    internal suspend fun triggerDispatchSearchInternal(
        rideId: String,
        maxRings: Int = 3,
        onSyncRide: suspend () -> Result<ActiveRideDto?> = { Result.success(null) },
        sender: suspend (DispatchSearchRequest) -> retrofit2.Response<DispatchSearchResponseDto>
    ): Result<DispatchSearchResponseDto> {
        if (rideId.isBlank()) {
            return Result.failure(IllegalArgumentException("Ride ID is required for dispatch search."))
        }
        return try {
            val res = sender(DispatchSearchRequest(rideId = rideId, maxRings = maxRings.coerceIn(1, 5)))
            val body = res.body()
            if (res.isSuccessful && body != null) {
                onSyncRide()
                Result.success(body)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Dispatch search failed: HTTP ${res.code()}")
                onSyncRide()
                Result.failure(IllegalStateException(err))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun updateActiveRideStatus(rideId: String, status: String) {
        val normalizedStatus = status.trim().uppercase()
        if (normalizedStatus.isBlank()) return
        val current = _activeRide.value
        if (rideId.isNotBlank() && current != null && current.id != rideId) return

        when (normalizedStatus) {
            "COMPLETED" -> {
                val targetRideId = rideId.ifBlank { current?.id.orEmpty() }
                if (current != null) {
                    _lastCompletedRide.value = buildCompletedRideSnapshot(current, null)
                }
                _activeRide.value = null
                activeRideSyncJob?.cancel()
                RiderWebSocketClient.disconnect()
                if (targetRideId.isNotBlank()) {
                    scope.launch { fetchRideReceipt(targetRideId) }
                }
            }
            "CANCELLED", "EXPIRED" -> {
                _activeRide.value = current?.copy(status = normalizedStatus)
                activeRideSyncJob?.cancel()
                RiderWebSocketClient.disconnect()
            }
            else -> {
                val updated = current?.copy(status = normalizedStatus)
                _activeRide.value = updated
                if (normalizedStatus in listOf("ASSIGNED", "ARRIVED", "IN_PROGRESS")) {
                    val missingDriverDetails = updated == null ||
                        (updated.driver?.name.isNullOrBlank() && updated.driverName.isNullOrBlank()) ||
                        updated.otpCode.isNullOrBlank() ||
                        (updated.driver?.vehiclePlate.isNullOrBlank() && updated.vehiclePlate.isNullOrBlank())
                    if (missingDriverDetails) {
                        scope.launch { fetchActiveRide() }
                    }
                }
            }
        }
    }

    fun updateActiveRideStatus(newStatus: String) {
        updateActiveRideStatus(_activeRide.value?.id.orEmpty(), newStatus)
    }

    fun updateDriverLiveLocation(lat: Double, lng: Double, speed: Double?) {
        if (!lat.isFinite() || !lng.isFinite() || lat !in -90.0..90.0 || lng !in -180.0..180.0) return
        _activeRide.value = _activeRide.value?.copy(
            driverLat = lat,
            driverLng = lng,
            speedKmh = speed?.takeIf { it.isFinite() && it >= 0.0 }
        )
    }

    suspend fun fetchWalletBalance(): Result<WalletBalanceDto> {
        return try {
            val response = NetworkClient.apiService.getWalletBalance()
            val balance = response.body()
            if (response.isSuccessful && balance != null &&
                balance.walletId.isNotBlank() && balance.balanceCents >= 0 &&
                balance.currency.equals("INR", ignoreCase = true)
            ) {
                // Paise from the authenticated backend ledger are the source of truth.
                val authoritative = balance.copy(balanceRupees = balance.balanceCents / 100.0)
                _wallet.value = authoritative
                Result.success(authoritative)
            } else {
                _wallet.value = null
                val detail = response.errorBody()?.string()?.takeIf { it.isNotBlank() }
                    ?: ("Wallet balance is unavailable (HTTP " + response.code() + ").")
                Result.failure(IllegalStateException(detail))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            _wallet.value = null
            Result.failure(e)
        }
    }

    fun topupWalletBalance(amount: Double) {
        // Direct unverified wallet mutation is deprecated and rejected by backend.
        // Direct callers should invoke launchWalletTopupCheckout(activity, amount) instead.
        android.util.Log.w("RiderRepository", "topupWalletBalance is deprecated: Please use launchWalletTopupCheckout to initiate verified Razorpay payment.")
        scope.launch {
            try {
                fetchWalletBalance()
            } catch (_: Exception) {}
        }
    }

    suspend fun fetchEmergencyContacts(): Result<List<EmergencyContactDto>> {
        return try {
            val response = NetworkClient.apiService.getEmergencyContacts()
            if (response.isSuccessful && response.body() != null) {
                val contacts = response.body()!!
                _emergencyContacts.value = contacts
                Result.success(contacts)
            } else {
                val err = response.errorBody()?.string() ?: "HTTP ${response.code()}"
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun addEmergencyContact(
        name: String,
        phoneNumber: String,
        relationship: String = "Family"
    ): Result<EmergencyContactDto> {
        return try {
            val payload = mapOf(
                "name" to name.trim(),
                "phone_number" to phoneNumber.trim(),
                "relationship" to relationship.trim()
            )
            val res = NetworkClient.apiService.addEmergencyContact(payload)
            if (res.isSuccessful && res.body() != null) {
                fetchEmergencyContacts() // Supabase se fresh list fetch karein
                Result.success(res.body()!!)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun removeEmergencyContact(contactId: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.deleteEmergencyContact(contactId)
            if (res.isSuccessful) {
                _emergencyContacts.value = _emergencyContacts.value.filter { it.id != contactId }
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
    suspend fun fetchRideHistory(): Result<List<ActiveRideDto>> {
        return try {
            val response = NetworkClient.apiService.getRideHistory()
            if (response.isSuccessful && response.body() != null) {
                val list = response.body()!!
                _rideHistory.value = list
                Result.success(list)
            } else {
                Result.success(_rideHistory.value)
            }
        } catch (e: Exception) {
            Result.success(_rideHistory.value)
        }
    }

    // Default Supabase synced vehicle categories
    private fun defaultVehicleCategories(): List<VehicleCategoryDto> = listOf(
        VehicleCategoryDto(
            id = "12b8f8bd-2d61-4105-a0d8-5661fe822254",
            code = "E_RICKSHAW_STANDARD",
            name = "Standard E-Rickshaw",
            description = "Eco-friendly electric 3-wheeler for quick city commutes and local metro transit.",
            capacity = 4,
            isElectric = true,
            legroomInches = 36.0,
            quietnessDb = 45.0,
            wheelchairAccessible = false,
            petFriendly = true
        ),
        VehicleCategoryDto(
            id = "9b1c4e58-78b3-4a0b-80bb-f625f2d6ea2a",
            code = "E_RICKSHAW_SHARE",
            name = "Shared E-Rickshaw (Eco-Pool)",
            description = "Ultra-affordable per-seat shared electric rickshaw on metro and market feeder routes.",
            capacity = 4,
            isElectric = true,
            legroomInches = 35.0,
            quietnessDb = 45.0,
            wheelchairAccessible = false,
            petFriendly = false
        ),
        VehicleCategoryDto(
            id = "0daec8ce-7e8a-4603-ab3f-6bed9455ccd7",
            code = "E_AUTO",
            name = "High-Speed Electric Auto",
            description = "Modern enclosed L5M electric auto rickshaw with weather-shielding doors and higher speed.",
            capacity = 3,
            isElectric = true,
            legroomInches = 38.0,
            quietnessDb = 44.0,
            wheelchairAccessible = true,
            petFriendly = true
        ),
        VehicleCategoryDto(
            id = "653d62fb-c68e-4799-9d55-411ccc9b5e01",
            code = "E_CARGO_LOADER",
            name = "E-Loader Cargo",
            description = "Electric commercial cargo loader 3-wheeler for parcels, goods, and luggage.",
            capacity = 1,
            isElectric = true,
            legroomInches = 34.0,
            quietnessDb = 46.0,
            wheelchairAccessible = false,
            petFriendly = false
        )
    )

    private val mapboxSdkInitialized = java.util.concurrent.atomic.AtomicBoolean(false)

    internal fun ensureMapboxSdkInitialized(context: Context?) {
        if (context == null || !mapboxSdkInitialized.compareAndSet(false, true)) return
        try {
            val appCtx = context.applicationContext
            val initializer = androidx.startup.AppInitializer.getInstance(appCtx)
            initializer.initializeComponent(com.mapbox.common.MapboxSDKCommonInitializer::class.java)
            initializer.initializeComponent(com.mapbox.maps.loader.MapboxMapsInitializer::class.java)
        } catch (_: Throwable) {
            mapboxSdkInitialized.set(false)
        }
    }

    suspend fun ensureMapboxTokenReady(
        forceRefresh: Boolean = false,
        context: Context? = null
    ): String {
        val localToken = MapboxTokenAndErrorEvaluator.sanitizePublicToken(NetworkClient.mapboxPublicToken)
        if (!forceRefresh && localToken.isNotBlank()) {
            _mapboxPublicToken.value = localToken
            try {
                withContext(Dispatchers.Main) {
                    ensureMapboxSdkInitialized(context)
                    com.mapbox.common.MapboxOptions.accessToken = localToken
                }
            } catch (_: Throwable) {
            }
            return localToken
        }
        val remoteToken = try {
            val res = NetworkClient.apiService.getMapboxConfig()
            val raw = (res.body()?.get("mapbox_public_token") as? String)?.trim().orEmpty()
            MapboxTokenAndErrorEvaluator.sanitizePublicToken(raw)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            ""
        }
        val resolved = remoteToken.ifBlank { localToken }
        NetworkClient.mapboxPublicToken = resolved
        _mapboxPublicToken.value = resolved
        if (resolved.isNotBlank()) {
            try {
                withContext(Dispatchers.Main) {
                    ensureMapboxSdkInitialized(context)
                    com.mapbox.common.MapboxOptions.accessToken = resolved
                }
            } catch (_: Throwable) {
            }
        }
        return resolved
    }

    suspend fun verifyMapboxAccess(
        styleUri: String = "mapbox://styles/mapbox/dark-v11",
        forceRefresh: Boolean = false
    ): MapboxAccessCheckResult {
        val httpClient = NetworkClient.newDirectClient(6, 6, false)
        return verifyMapboxAccessInternal(
            styleUri = styleUri,
            forceRefresh = forceRefresh,
            tokenFetcher = { refresh -> ensureMapboxTokenReady(forceRefresh = refresh) },
            httpProbe = { url ->
                try {
                    val req = Request.Builder().url(url).get().build()
                    httpClient.newCall(req).execute().use { resp ->
                        val err = if (resp.isSuccessful) null else resp.body?.string()?.take(200)
                        resp.code to err
                    }
                } catch (e: Exception) {
                    0 to (e.message ?: "Network error while verifying Mapbox endpoints")
                }
            }
        )
    }

    internal suspend fun verifyMapboxAccessInternal(
        styleUri: String = "mapbox://styles/mapbox/dark-v11",
        forceRefresh: Boolean = false,
        tokenFetcher: suspend (Boolean) -> String,
        httpProbe: (String) -> Pair<Int, String?>
    ): MapboxAccessCheckResult {
        val initialToken = tokenFetcher(forceRefresh).trim()
        var result = MapboxTokenAndErrorEvaluator.verifyEndpointAccess(initialToken, styleUri, httpProbe)
        if (!result.isReady && !forceRefresh &&
            result.classification?.kind in listOf(
                MapboxErrorKind.INVALID_TOKEN,
                MapboxErrorKind.UNAUTHORIZED_401,
                MapboxErrorKind.FORBIDDEN_403
            )
        ) {
            val refreshedToken = tokenFetcher(true).trim()
            if (refreshedToken.isNotBlank() && refreshedToken != initialToken) {
                result = MapboxTokenAndErrorEvaluator.verifyEndpointAccess(refreshedToken, styleUri, httpProbe)
            }
        }
        _mapboxAccessState.value = result
        return result
    }

    private suspend fun resolveMapboxPublicToken(): String = ensureMapboxTokenReady(forceRefresh = false)

    // --- Mapbox Live Places & Routing ---
    suspend fun suggestPlaces(
        query: String,
        sessionToken: String? = null,
        proximityLat: Double? = null,
        proximityLng: Double? = null,
        placeType: String? = null
    ): List<MapSearchResult> {
        val cleanQuery = query.trim()
        if (cleanQuery.length < 2) return emptyList()
        val draft = _bookingDraft.value
        val validProxLat = proximityLat?.takeIf {
            proximityLng != null && NativeLocationEvaluator.isValidCoordinate(it, proximityLng)
        } ?: draft.pickupLat.takeIf { NativeLocationEvaluator.isValidCoordinate(it, draft.pickupLng) }
        val validProxLng = proximityLng?.takeIf { validProxLat != null }
            ?: draft.pickupLng.takeIf { validProxLat != null }

        try {
            val response = NetworkClient.apiService.suggestPlacesMapbox(
                MapSuggestRequest(
                    query = cleanQuery,
                    session_token = sessionToken,
                    proximity_lat = validProxLat,
                    proximity_lng = validProxLng,
                    place_type = placeType,
                    limit = 20
                )
            )
            if (response.isSuccessful && response.body() != null && response.body()!!.results.isNotEmpty()) {
                return response.body()!!.results
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
        }

        return searchPlaces(
            query = cleanQuery,
            sessionToken = sessionToken,
            proximityLat = validProxLat,
            proximityLng = validProxLng,
            placeType = placeType
        )
    }

    suspend fun retrievePlaceDetails(
        mapboxId: String,
        sessionToken: String? = null
    ): MapSearchResult? {
        val cleanId = mapboxId.trim()
        if (cleanId.isBlank()) return null
        return try {
            val response = NetworkClient.apiService.retrievePlaceMapbox(
                MapRetrieveRequest(mapbox_id = cleanId, session_token = sessionToken)
            )
            val body = response.body()
            if (response.isSuccessful && body != null && body.hasValidCoordinates) {
                body
            } else {
                null
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    suspend fun searchPlaces(
        query: String,
        sessionToken: String? = null,
        proximityLat: Double? = null,
        proximityLng: Double? = null,
        placeType: String? = null
    ): List<MapSearchResult> {
        val draft = _bookingDraft.value
        val cleanQuery = query.trim()
        if (cleanQuery.length < 2) return emptyList()
        val validProxLat = proximityLat?.takeIf {
            proximityLng != null && NativeLocationEvaluator.isValidCoordinate(it, proximityLng)
        } ?: draft.pickupLat.takeIf { NativeLocationEvaluator.isValidCoordinate(it, draft.pickupLng) }
        val validProxLng = proximityLng?.takeIf { validProxLat != null }
            ?: draft.pickupLng.takeIf { validProxLat != null }
        val hasPickupFix = validProxLat != null && validProxLng != null

        // 1. Query FastAPI backend (blends Verified Places DB + Mapbox Search Box / Geocoding v5)
        try {
            val response = NetworkClient.apiService.searchPlacesMapbox(
                MapSearchRequest(
                    query = cleanQuery,
                    proximity_lat = validProxLat,
                    proximity_lng = validProxLng,
                    session_token = sessionToken,
                    place_type = placeType,
                    limit = 20
                )
            )
            if (response.isSuccessful && response.body() != null && response.body()!!.results.isNotEmpty()) {
                return response.body()!!.results
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
        }

        // 2. Fallback: Direct Mapbox Geocoding API using configured client/backend public token
        return try {
            val token = ensureMapboxTokenReady()
            if (token.isBlank()) return emptyList()
            val encoded = java.net.URLEncoder.encode(cleanQuery, "UTF-8")
            val proximityParam = if (hasPickupFix) "&proximity=$validProxLng,$validProxLat" else ""
            val urlStr = "https://api.mapbox.com/geocoding/v5/mapbox.places/$encoded.json" +
                "?access_token=$token" +
                proximityParam +
                "&autocomplete=true" +
                "&country=in" +
                "&limit=10"

            val req = Request.Builder().url(urlStr).build()
            val jsonText = NetworkClient.newDirectClient(8, 8, false).newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use ""
                resp.body?.string().orEmpty()
            }
            if (jsonText.isBlank()) return emptyList()
            val root = JsonParser.parseString(jsonText).asJsonObject
            val features = root.getAsJsonArray("features") ?: return emptyList()

            val list = mutableListOf<MapSearchResult>()
            for (i in 0 until features.size()) {
                val feat = features.get(i).asJsonObject
                val center = feat.getAsJsonArray("center") ?: continue
                if (center.size() < 2) continue
                val lng = center.get(0).asDouble
                val lat = center.get(1).asDouble
                val featId = feat.get("id")?.asString ?: ""
                val name = feat.get("text")?.asString ?: cleanQuery
                val fullAddr = feat.get("place_name")?.asString ?: name
                list.add(
                    MapSearchResult(
                        id = featId,
                        mapboxId = featId,
                        name = name,
                        fullAddress = fullAddr,
                        latitude = lat,
                        longitude = lng,
                        provider = "MAPBOX_GEOCODING_DIRECT"
                    )
                )
            }
            list
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            emptyList()
        }
    }

    suspend fun searchMapboxPlaces(query: String): List<MapSearchResult> {
        return searchPlaces(query = query, sessionToken = UUID.randomUUID().toString())
    }

    suspend fun getMapboxRoutePreview(
        originLat: Double,
        originLng: Double,
        destLat: Double,
        destLng: Double,
        vehicleClass: String
    ): MapRoutePreviewResponse? {
        return try {
            val response = NetworkClient.apiService.getRoutePreviewMapbox(
                MapRoutePreviewRequest(
                    originLat, originLng, destLat, destLng,
                    vehicle_class = vehicleClass
                )
            )
            if (response.isSuccessful) response.body() else null
        } catch (e: Exception) {
            null
        }
    }

    // --- 100% Backend Connected Operations ---
    suspend fun submitRating(rideId: String, rating: Int, feedback: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.rateDriver(
                rideId,
                mapOf("overall_rating" to rating, "feedback" to feedback)
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitTip(rideId: String, tipRupees: Int): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.tipDriver(
                rideId,
                mapOf("tip_cents" to (tipRupees * 100))
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitDispute(
        rideId: String,
        reason: String,
        description: String,
        claimedAmountCents: Int = 0
    ): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.submitDispute(
                rideId,
                mapOf(
                    "dispute_reason" to reason,
                    "claimed_amount_cents" to claimedAmountCents.coerceAtLeast(0),
                    "customer_comment" to description
                )
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun reportLostProperty(
        rideId: String,
        itemType: String,
        description: String,
        seatLocation: String = "BACK_SEAT",
        contactPhone: String = ""
    ): Result<Boolean> {
        return try {
            val resolvedPhone = contactPhone.ifBlank { NetworkClient.apiService.getCurrentUserMe().body()?.phoneNumber.orEmpty() }
            val res = NetworkClient.apiService.reportLostProperty(
                rideId,
                mapOf(
                    "item_type" to itemType,
                    "description" to description,
                    "seat_location" to seatLocation,
                    "contact_phone" to resolvedPhone
                )
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun scheduleRideBooking(
        pickup: String,
        dest: String,
        pickupTimeIso: String,
        pickupLat: Double? = null,
        pickupLng: Double? = null,
        destLat: Double? = null,
        destLng: Double? = null
    ): Result<Boolean> {
        return scheduleRideBookingInternal(
            pickup = pickup,
            dest = dest,
            pickupTimeIso = pickupTimeIso,
            pickupLat = pickupLat,
            pickupLng = pickupLng,
            destLat = destLat,
            destLng = destLng,
            categoriesProvider = { _categories.value },
            categoriesFetcher = { fetchVehicleCategories() },
            estimateFetcher = { req -> NetworkClient.apiService.getFareEstimate(req) },
            scheduleSender = { payload, idemKey -> NetworkClient.apiService.scheduleRide(payload, idemKey) }
        )
    }

    internal suspend fun scheduleRideBookingInternal(
        pickup: String,
        dest: String,
        pickupTimeIso: String,
        pickupLat: Double? = null,
        pickupLng: Double? = null,
        destLat: Double? = null,
        destLng: Double? = null,
        categoriesProvider: () -> List<VehicleCategoryDto> = { _categories.value },
        categoriesFetcher: suspend () -> Result<List<VehicleCategoryDto>>,
        estimateFetcher: suspend (FareEstimateRequest) -> retrofit2.Response<FareEstimateDetailDto>,
        userIdProvider: () -> String? = { NetworkClient.currentUserId() },
        sessionStore: CheckoutSessionStore = NetworkClient.checkoutSessionStore,
        scheduleSender: suspend (Map<String, Any>, String) -> retrofit2.Response<Map<String, Any>>
    ): Result<Boolean> {
        return try {
            val draft = _bookingDraft.value
            val cleanPickup = pickup.trim().ifBlank { draft.pickupAddress.trim() }
            val cleanDest = dest.trim().ifBlank { draft.destinationAddress.trim() }
            val pLat = pickupLat ?: draft.pickupLat
            val pLng = pickupLng ?: draft.pickupLng
            val dLat = destLat ?: draft.destinationLat
            val dLng = destLng ?: draft.destinationLng

            if (!NativeLocationEvaluator.isValidCoordinate(pLat, pLng) ||
                !NativeLocationEvaluator.isValidCoordinate(dLat, dLng) ||
                cleanPickup.isBlank() ||
                cleanDest.isBlank()
            ) {
                return Result.failure(
                    IllegalStateException("Valid pickup and destination coordinates are required to schedule a ride.")
                )
            }

            if (categoriesProvider().isEmpty()) {
                val categoriesResult = categoriesFetcher()
                if (categoriesResult.isFailure) {
                    return Result.failure(
                        categoriesResult.exceptionOrNull()
                            ?: IllegalStateException("Unable to load active vehicle categories.")
                    )
                }
            }
            val availableCategories = categoriesProvider()
            val selectedCategory = availableCategories.firstOrNull {
                it.id == draft.selectedCategoryCode || it.code == draft.selectedCategoryCode
            } ?: return Result.failure(
                IllegalStateException("Select an active vehicle category before scheduling a ride.")
            )

            val estimateResponse = estimateFetcher(
                FareEstimateRequest(
                    categoryId = selectedCategory.id,
                    pickupLatitude = pLat,
                    pickupLongitude = pLng,
                    destinationLatitude = dLat,
                    destinationLongitude = dLng
                )
            )
            val estimate = if (estimateResponse.isSuccessful) estimateResponse.body() else null
            if (estimate == null || estimate.estimateId.isBlank()) {
                val error = parseApiErrorMessage(
                    estimateResponse.errorBody()?.string(),
                    "A valid fare estimate is unavailable for this route."
                )
                return Result.failure(IllegalStateException(error))
            }

            val bookingPayload = mapOf<String, Any>(
                "estimate_id" to estimate.estimateId,
                "category_id" to selectedCategory.id,
                "pickup_address" to cleanPickup,
                "destination_address" to cleanDest,
                "pickup_latitude" to pLat,
                "pickup_longitude" to pLng,
                "destination_latitude" to dLat,
                "destination_longitude" to dLng,
                "payment_method" to draft.paymentMethod,
                "scheduled_pickup_time" to pickupTimeIso
            )
            val bookingFingerprint = MessageDigest.getInstance("SHA-256")
                .digest(
                    bookingPayload.filterKeys { it != "estimate_id" }.toSortedMap().entries
                        .joinToString("\u001f") { "${it.key}=${it.value}" }
                        .toByteArray(Charsets.UTF_8)
                )
                .joinToString("") { "%02x".format(it.toInt() and 0xff) }
            val bookingIntentKey = "SCHEDULED_RIDE_${userIdProvider() ?: "unknown"}_$bookingFingerprint"
            val idempotencyKey = sessionStore
                .getOrCreateScopedIdempotencyKey(bookingIntentKey, "scheduled_ride")
            val res = scheduleSender(bookingPayload, idempotencyKey)
            if (res.isSuccessful) {
                sessionStore.clearScopedIdempotencyKey(bookingIntentKey)
                Result.success(true)
            } else {
                val error = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Schedule ride failed: HTTP ${res.code()}"
                )
                Result.failure(IllegalStateException(error))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun rescheduleRide(
        rideId: String,
        newPickupTimeIso: String,
        reason: String? = null,
        flightNumber: String? = null
    ): Result<Map<String, Any>> {
        return try {
            val req = RescheduleRideRequest(
                newPickupTime = newPickupTimeIso,
                reason = reason,
                flightNumber = flightNumber
            )
            val res = NetworkClient.apiService.rescheduleRide(rideId, req)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(IllegalStateException("Reschedule ride failed: ${res.code()} ${res.message()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun syncFlightDelay(rideId: String, flightNumber: String): Result<Map<String, Any>> {
        return try {
            val res = NetworkClient.apiService.syncFlightDelay(rideId, flightNumber)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(IllegalStateException("Flight delay sync failed: ${res.code()} ${res.message()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchCustomerPreferences(): Result<Map<String, Any>> {
        return try {
            val res = NetworkClient.apiService.getCustomerPreferences()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _customerPreferences.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun setPaymentMethod(method: String) {
        _bookingDraft.value = _bookingDraft.value.copy(paymentMethod = method)
    }

    suspend fun saveCustomerPreferences(
        tempCelsius: Float? = null,
        quietRide: Boolean? = null,
        preferredMusic: String? = null,
        wheelchair: Boolean? = null,
        petFriendly: Boolean? = null,
        extraLegroom: Boolean? = null,
        accessibilityNotes: String? = null,
        preferredPaymentMethod: String? = null
    ): Result<Boolean> {
        return try {
            val payload = mutableMapOf<String, Any>()
            tempCelsius?.let { payload["temperature_celsius"] = it }
            quietRide?.let { payload["quiet_ride"] = it }
            preferredMusic?.let { payload["preferred_music"] = it }
            wheelchair?.let { payload["wheelchair_access_required"] = it }
            petFriendly?.let { payload["pet_friendly_preferred"] = it }
            extraLegroom?.let { payload["extra_legroom_required"] = it }
            accessibilityNotes?.let { payload["accessibility_notes"] = it }
            preferredPaymentMethod?.let { payload["preferred_payment_method"] = it }

            val res = NetworkClient.apiService.updatePreferences(payload)
            if (res.isSuccessful) {
                fetchCustomerPreferences()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchCorporateAccount(): Result<CorporateAccountDto?> {
        return try {
            val res = NetworkClient.apiService.getMyCorporateAccount()
            if (res.isSuccessful) {
                val data = res.body()
                _corporateAccount.value = data
                Result.success(data)
            } else if (res.code() == 404) {
                _corporateAccount.value = null
                Result.success(null)
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun registerCorporateAccount(
        companyName: String,
        taxId: String,
        billingEmail: String,
        billingContactName: String? = null,
        billingContactPhone: String? = null,
        registeredAddress: String? = null,
        defaultCostCenter: String? = "OPS-CORP",
        department: String? = "Executive"
    ): Result<CorporateAccountDto> {
        return try {
            val req = CorporateRegistrationRequest(
                companyName = companyName,
                taxId = taxId,
                billingEmail = billingEmail,
                billingContactName = billingContactName,
                billingContactPhone = billingContactPhone,
                registeredAddress = registeredAddress,
                defaultCostCenter = defaultCostCenter,
                department = department
            )
            val res = NetworkClient.apiService.registerCorporateAccount(req)
            if (res.isSuccessful && res.body() != null) {
                _corporateAccount.value = res.body()
                Result.success(res.body()!!)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Request failed (HTTP ${res.code()})")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitCorporateAccountForApproval(): Result<String> {
        return try {
            val res = NetworkClient.apiService.submitCorporateAccountForApproval()
            if (res.isSuccessful) {
                fetchCorporateAccount()
                Result.success("Submitted for approval")
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun lockTariffPrice(durationHours: Int = 24): Result<Map<String, Any>?> {
        return try {
            val rideId = activeRide.value?.id
            val payload = mutableMapOf<String, Any>(
                "lock_duration_hours" to durationHours,
                "category_id" to "E_AUTO"
            )
            if (!rideId.isNullOrBlank()) {
                payload["ride_id"] = rideId
            }
            val res = NetworkClient.apiService.lockPrice(payload)
            if (res.isSuccessful) Result.success(res.body()) else Result.failure(Exception("HTTP ${res.code()}"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun savePreferences(temp: String, quietRide: Boolean): Result<Boolean> {
        return try {
            val tempFloat = temp.replace("°C", "").replace("C", "").trim().toFloatOrNull() ?: 22f
            saveCustomerPreferences(tempCelsius = tempFloat, quietRide = quietRide)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun sendPoolChatMessage(tripId: String, message: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.sendPoolMessage(
                tripId,
                mapOf("message" to message)
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchTaxInvoice(rideId: String): Map<String, Any>? {
        return try {
            val res = NetworkClient.apiService.getTaxInvoice(rideId)
            if (res.isSuccessful) res.body() else null
        } catch (e: Exception) {
            null
        }
    }

    suspend fun sendInvoiceEmail(rideId: String, recipientEmail: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.sendInvoiceEmail(
                rideId = rideId,
                body = mapOf("recipient_email" to recipientEmail.trim())
            )
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    // --- User Governance & Advanced Wallet Methods ---
    // RiderRepository.kt

    // RiderRepository.kt

    suspend fun registerPasskey(credId: String, pubKey: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.registerPasskey(
                mapOf("credential_id" to credId, "public_key" to pubKey)
            )
            if (res.isSuccessful) {
                NetworkClient.apiService.toggleBiometric(mapOf("enabled" to true))
                Result.success(true)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Passkey registration failed (HTTP ${res.code()})")
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun setAppLockPin(pin: String): Result<Boolean> {
        return try {
            val cleanPin = pin.trim()
            if (cleanPin.length != 4 || !cleanPin.all { it.isDigit() }) {
                return Result.failure(Exception("PIN sirf 4 digits ka hona chahiye."))
            }
            val res = NetworkClient.apiService.setAppLockPin(mapOf("pin" to cleanPin))
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val raw = res.errorBody()?.string()
                val errBody = parseApiErrorMessage(raw, "Server error: HTTP ${res.code()}")
                Result.failure(Exception(errBody))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun verifyAppLockPin(pin: String): Result<Boolean> {
        return try {
            val cleanPin = pin.trim()
            if (cleanPin.length != 4 || !cleanPin.all { it.isDigit() }) {
                return Result.failure(Exception("4-digit PIN daalein."))
            }
            val res = NetworkClient.apiService.verifyAppLockPin(mapOf("pin" to cleanPin))
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val raw = res.errorBody()?.string()
                val errBody = parseApiErrorMessage(raw, "Galat PIN (HTTP ${res.code()})")
                Result.failure(Exception(errBody))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
    suspend fun fetchTrustedDevices(): Result<List<Map<String, Any>>> {
        return try {
            val res = NetworkClient.apiService.getTrustedDevices()
            Result.success(res.body() ?: emptyList())
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun requestDataExport(): Result<Map<String, Any>> {
        return try {
            val res = NetworkClient.apiService.requestDataExport()
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(Exception("Server error: HTTP ${res.code()}"))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
    suspend fun requestAccountDeletion(reason: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.requestAccountDeletion(mapOf("reason" to reason))
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun configureAutoTopup(enabled: Boolean, threshold: Int, amount: Int): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.configureAutoTopup(
                mapOf(
                    "enabled" to enabled,
                    "threshold_cents" to threshold * 100,
                    "amount_cents" to amount * 100
                )
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun redeemGiftCard(code: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.redeemGiftCard(GiftCardRedeemRequest(code = code))
            if (res.isSuccessful) {
                fetchWalletBalance()
                fetchMyGiftCards()
                Result.success(true)
            } else {
                Result.failure(Exception(parseApiErrorMessage(res.errorBody()?.string(), "Gift card redemption failed")))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun registerCustomerProfile(
        name: String,
        email: String
    ): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.registerProfile(
                RegisterCustomerRequest(
                    fullName = name.trim(),
                    email = email.trim().ifBlank { null }
                )
            )
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val errBody = parseApiErrorMessage(res.errorBody()?.string(), "Profile save failed (HTTP ${res.code()})")
                Result.failure(Exception(errBody))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
    suspend fun fetchCustomerKycStatus(): Result<String> {
        return try {
            val response = NetworkClient.apiService.getCustomerKycStatus()
            if (response.isSuccessful) {
                Result.success(response.body()?.get("kyc_status")?.toString() ?: "NOT_SUBMITTED")
            } else {
                Result.failure(Exception(parseApiErrorMessage(response.errorBody()?.string(), "Unable to load identity review status.")))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitCustomerKycDocument(
        context: Context,
        uri: Uri,
        documentType: String
    ): Result<String> {
        return try {
            val allowedTypes = setOf("PAN_CARD", "DRIVING_LICENSE", "PASSPORT", "VOTER_ID")
            if (documentType !in allowedTypes) {
                return Result.failure(IllegalArgumentException("Select a supported identity document type."))
            }
            val mimeType = context.contentResolver.getType(uri)
                ?: return Result.failure(IllegalArgumentException("The selected file type could not be determined."))
            if (mimeType !in setOf("application/pdf", "image/jpeg", "image/png")) {
                return Result.failure(IllegalArgumentException("Choose a PDF, JPEG, or PNG document."))
            }
            val bytes = context.contentResolver.openInputStream(uri)?.use { input ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                var totalBytes = 0
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    totalBytes += count
                    if (totalBytes > 5 * 1024 * 1024) {
                        return Result.failure(IllegalArgumentException("The document must be 5 MB or smaller."))
                    }
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            } ?: return Result.failure(IllegalArgumentException("Unable to read the selected document."))
            if (bytes.isEmpty()) {
                return Result.failure(IllegalArgumentException("The selected document is empty."))
            }
            val displayName = context.contentResolver.query(
                uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null
            )?.use { cursor ->
                if (cursor.moveToFirst()) cursor.getString(0) else null
            } ?: "identity-document"
            val documentTypeBody = documentType.toRequestBody("text/plain".toMediaType())
            val consentBody = "true".toRequestBody("text/plain".toMediaType())
            val fileBody = bytes.toRequestBody(mimeType.toMediaType())
            val filePart = MultipartBody.Part.createFormData("file", displayName, fileBody)
            val response = NetworkClient.apiService.submitCustomerKycDocument(documentTypeBody, consentBody, filePart)
            if (response.isSuccessful) {
                Result.success(response.body()?.get("message")?.toString() ?: "Document submitted for manual review.")
            } else {
                Result.failure(
                    Exception(
                        parseApiErrorMessage(
                            response.errorBody()?.string(),
                            "Identity document upload failed (HTTP ${response.code()})."
                        )
                    )
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun withdrawCustomerKycDocuments(): Result<String> {
        return try {
            val response = NetworkClient.apiService.withdrawCustomerKycDocuments()
            if (response.isSuccessful) {
                Result.success(response.body()?.get("message")?.toString() ?: "Submitted identity documents withdrawn.")
            } else {
                Result.failure(Exception(parseApiErrorMessage(response.errorBody()?.string(), "Unable to withdraw identity documents.")))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun requestPasswordRecovery(identifier: String): Result<String> {
        return try {
            val res = NetworkClient.apiService.requestPasswordRecovery(mapOf("identifier" to identifier))
            if (res.isSuccessful) {
                val uid = res.body()?.get("user_id")?.toString().orEmpty()
                Result.success(uid)
            } else {
                val fallback = if (res.code() == 503) {
                    "Password recovery service is temporarily unavailable. Please try again later."
                } else {
                    "Recovery request failed (HTTP ${res.code()})"
                }
                Result.failure(Exception(parseApiErrorMessage(res.errorBody()?.string(), fallback)))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun resetForgotPassword(userId: String, recoveryCode: String, newPassword: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.resetForgotPassword(
                mapOf(
                    "user_id" to userId,
                    "recovery_code" to recoveryCode,
                    "new_password" to newPassword
                )
            )
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val fallback = if (res.code() == 503) {
                    "Password reset service is temporarily unavailable. Please try again later."
                } else {
                    "Password reset failed (HTTP ${res.code()})"
                }
                Result.failure(Exception(parseApiErrorMessage(res.errorBody()?.string(), fallback)))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }



    suspend fun changeUserPassword(currentPass: String, newPass: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.changePassword(
                mapOf(
                    "current_password" to currentPass,
                    "new_password" to newPass
                )
            )
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val errBody = parseApiErrorMessage(res.errorBody()?.string(), "Password update failed (HTTP ${res.code()})")
                Result.failure(Exception(errBody))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }



    suspend fun uploadProfilePhoto(context: android.content.Context, uri: android.net.Uri): Result<String> {
        return try {
            val inputStream = context.contentResolver.openInputStream(uri)
                ?: return Result.failure(Exception("Unable to read selected image"))
            val originalBitmap = android.graphics.BitmapFactory.decodeStream(inputStream)
            inputStream.close()

            if (originalBitmap == null) {
                return Result.failure(Exception("Invalid image format"))
            }

            val maxDim = 256
            val ratio = minOf(
                maxDim.toFloat() / originalBitmap.width,
                maxDim.toFloat() / originalBitmap.height,
                1f
            )
            val width = (originalBitmap.width * ratio).toInt().coerceAtLeast(1)
            val height = (originalBitmap.height * ratio).toInt().coerceAtLeast(1)
            val scaled = Bitmap.createScaledBitmap(originalBitmap, width, height, true)

            val outputStream = java.io.ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, 80, outputStream)
            val base64Str = android.util.Base64.encodeToString(
                outputStream.toByteArray(),
                android.util.Base64.NO_WRAP
            )
            val dataUri = "data:image/jpeg;base64,$base64Str"

            val res = NetworkClient.apiService.updateProfileAvatar(mapOf("avatar_url" to dataUri))
            if (res.isSuccessful) {
                Result.success(dataUri)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(Exception(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }


    suspend fun lockPrice(categoryId: String, pickupLat: Double, pickupLng: Double, destLat: Double, destLng: Double): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.lockPrice(
                mapOf(
                    "category_id" to categoryId,
                    "pickup_latitude" to pickupLat,
                    "pickup_longitude" to pickupLng,
                    "destination_latitude" to destLat,
                    "destination_longitude" to destLng
                )
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun validatePromo(code: String, fareRupees: Int): Result<Map<String, Any>?> {
        if (fareRupees <= 0) {
            return Result.failure(IllegalStateException("A valid route fare estimate is required before validating a promo code."))
        }
        return try {
            val res = NetworkClient.apiService.validatePromo(
                mapOf("code" to code.trim().uppercase(), "fare_cents" to fareRupees * 100)
            )
            if (res.isSuccessful) {
                Result.success(res.body())
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Invalid or expired promo code")
                Result.failure(Exception(err))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun recordAudioConsent(rideId: String, consented: Boolean): Result<AudioConsentResponse> {
        return try {
            val res = NetworkClient.apiService.recordAudioConsent(
                rideId = rideId,
                body = AudioConsentRequest(consented = consented, role = "CUSTOMER")
            )
            if (res.isSuccessful && res.body() != null) {
                val data = res.body()!!
                _isAudioRecordingActive.value = data.isRecordingActive
                Result.success(data)
            } else {
                Result.failure(Exception(res.errorBody()?.string() ?: "Failed to record audio consent"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun withdrawAudioConsent(rideId: String, reason: String? = null): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.withdrawAudioConsent(
                rideId = rideId,
                body = AudioConsentWithdrawRequest(reason = reason)
            )
            if (res.isSuccessful) {
                _isAudioRecordingActive.value = false
                Result.success(true)
            } else {
                Result.failure(Exception(res.errorBody()?.string() ?: "Failed to withdraw consent"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchAudioConsentStatus(rideId: String): Result<AudioRecordingStatusResponse?> {
        return try {
            val res = NetworkClient.apiService.getAudioConsentStatus(rideId)
            if (res.isSuccessful && res.body() != null) {
                val data = res.body()!!
                _audioRecordingStatus.value = data
                _isAudioRecordingActive.value = data.isRecordingActive
                Result.success(data)
            } else {
                Result.success(_audioRecordingStatus.value)
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun authorizeAudioRecording(rideId: String): Result<Map<String, Any>> {
        return try {
            val res = NetworkClient.apiService.authorizeAudioRecording(rideId)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(Exception(res.errorBody()?.string() ?: "Failed to authorize audio recording"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun setAudioRecordingActive(active: Boolean) {
        _isAudioRecordingActive.value = active
    }

    suspend fun setAudioRecordingConsent(enabled: Boolean, rideId: String? = null): Result<Boolean> {
        val targetRideId = rideId ?: activeRide.value?.id ?: "ride-latest"
        val consentRes = recordAudioConsent(targetRideId, enabled)
        return if (consentRes.isSuccess) Result.success(true) else Result.failure(consentRes.exceptionOrNull() ?: Exception("Consent update failed"))
    }

    suspend fun reportRouteAnomaly(rideId: String, currentLat: Double, currentLng: Double): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.reportRouteAnomaly(
                mapOf("ride_id" to rideId, "current_lat" to currentLat, "current_lng" to currentLng, "deviation_reason" to "ROUTE_DEVIATION")
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun shareRide(rideId: String, recipientPhone: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.shareRide(
                rideId,
                mapOf("recipient_phone" to recipientPhone)
            )
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun getTicketMessages(ticketId: String): Result<List<Map<String, Any>>> {
        return try {
            val res = NetworkClient.apiService.getTicketMessages(ticketId)
            if (res.isSuccessful && res.body() != null) Result.success(res.body()!!) else Result.success(emptyList())
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun sendTicketMessage(ticketId: String, message: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.sendTicketMessage(ticketId, mapOf("message_text" to message))
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun getVehicleCredentials(rideId: String): Result<Map<String, Any>?> {
        return try {
            val res = NetworkClient.apiService.getVehicleCredentials(rideId)
            if (res.isSuccessful) Result.success(res.body()) else Result.failure(Exception("Credentials unavailable"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun getInTripChatMessages(rideId: String): Result<List<Map<String, Any>>> {
        return try {
            val res = NetworkClient.apiService.getInTripChatMessages(rideId)
            if (res.isSuccessful && res.body() != null) Result.success(res.body()!!) else Result.success(emptyList())
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun sendInTripChatMessage(rideId: String, text: String): Result<Boolean> {
        return try {
            val res = NetworkClient.apiService.sendInTripChatMessage(rideId, mapOf("message_text" to text))
            Result.success(res.isSuccessful)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun requestDestinationChange(
        rideId: String,
        newAddress: String,
        latitude: Double,
        longitude: Double
    ): Result<Map<String, Any>?> {
        return try {
            val payload = mapOf<String, Any>(
                "address" to newAddress,
                "latitude" to latitude,
                "longitude" to longitude,
                "reason" to "Customer requested route update via In-Trip HUD"
            )
            val res = NetworkClient.apiService.requestDestinationChange(rideId, payload)
            if (res.isSuccessful && res.body() != null) {
                updateDestination(newAddress, latitude, longitude)
                Result.success(res.body())
            } else {
                Result.failure(Exception(parseApiErrorMessage(res.errorBody()?.string(), "Destination change rejected")))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    // --- Gift Cards Suite Methods ---

    suspend fun fetchGiftCardConfig(): Result<GiftCardConfigDto> {
        return try {
            val res = NetworkClient.apiService.getGiftCardConfig()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _giftCardConfig.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Failed to load gift card configuration: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun purchaseGiftCard(req: GiftCardPurchaseRequest): Result<GiftCardPurchaseResponse> {
        val currentUid = NetworkClient.currentUserId()
        val requestFingerprint = listOf(
            req.amountCents.toString(),
            req.cardDesign,
            req.recipientName.orEmpty(),
            req.recipientEmail.orEmpty(),
            req.recipientPhone.orEmpty(),
            req.senderName.orEmpty(),
            req.message.orEmpty(),
            req.deliveryMethod,
        ).joinToString("\u001f")
        val requestDigest = java.security.MessageDigest.getInstance("SHA-256")
            .digest(requestFingerprint.toByteArray(Charsets.UTF_8))
            .take(12)
            .joinToString("") { "%02x".format(it) }
        val intentScopeKey = "GIFT_CARD_PURCHASE_${currentUid ?: "anon"}_$requestDigest"
        val idempotencyKey = NetworkClient.checkoutSessionStore.getOrCreateScopedIdempotencyKey(
            intentScopeKey,
            "giftcard"
        )
        val safeRequest = req.copy(
            paymentMethod = "WALLET",
            idempotencyKey = idempotencyKey
        )
        return try {
            val res = NetworkClient.apiService.purchaseGiftCard(safeRequest)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                fetchMyGiftCards()
                fetchWalletBalance()
                Result.success(body)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Request failed (HTTP ${res.code()})")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            // Keep the same key after transport failures: the server may have committed the purchase.
            Result.failure(e)
        }
    }

    suspend fun checkGiftCardBalance(code: String, pin: String? = null): Result<GiftCardBalanceResponse> {
        return try {
            val res = NetworkClient.apiService.checkGiftCardBalance(GiftCardBalanceRequest(code = code, pin = pin))
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "Invalid gift card code or expired"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun redeemGiftCard(code: String, pin: String? = null): Result<GiftCardRedeemResponse> {
        return try {
            val res = NetworkClient.apiService.redeemGiftCard(GiftCardRedeemRequest(code = code, pin = pin))
            val body = res.body()
            if (res.isSuccessful && body != null) {
                fetchWalletBalance()
                fetchMyGiftCards()
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "Redemption failed: HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchMyGiftCards(filterType: String = "ALL"): Result<List<GiftCardSummaryDto>> {
        return try {
            val res = NetworkClient.apiService.getMyGiftCards(filterType)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _myGiftCards.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Failed to fetch gift cards: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchGiftCardDetails(giftCardId: String): Result<GiftCardDetailDto> {
        return try {
            val res = NetworkClient.apiService.getGiftCardDetails(giftCardId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Failed to load gift card details: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    private var activeTopupLaunchInProgress = false
    private var activeRideLaunchInProgress = false

    fun hasPendingVerification(flowType: CheckoutFlowType? = null): Boolean {
        val store = NetworkClient.checkoutSessionStore
        val currentUid = NetworkClient.currentUserId()
        return if (flowType == null) {
            store.getRetryableSession(CheckoutFlowType.WALLET_TOPUP, currentUid) != null ||
                store.getRetryableSession(CheckoutFlowType.RIDE_FARE, currentUid) != null
        } else {
            store.getRetryableSession(flowType, currentUid) != null
        }
    }

    private val _historicalRecoverableTopups = MutableStateFlow<List<CheckoutSession>>(emptyList())
    val historicalRecoverableTopups: StateFlow<List<CheckoutSession>> = _historicalRecoverableTopups.asStateFlow()

    private val _pendingBackendTopups = MutableStateFlow<List<PendingWalletTopupOrderDto>>(emptyList())
    val pendingBackendTopups: StateFlow<List<PendingWalletTopupOrderDto>> = _pendingBackendTopups.asStateFlow()

    fun refreshHistoricalRecoverableTopups(
        store: CheckoutSessionStore = NetworkClient.checkoutSessionStore,
        currentUserId: String? = NetworkClient.currentUserId()
    ) {
        _historicalRecoverableTopups.value = store.getHistoricalRecoverableSessions(
            CheckoutFlowType.WALLET_TOPUP,
            currentUserId
        )
    }

    suspend fun fetchPendingWalletTopups(): Result<List<PendingWalletTopupOrderDto>> {
        return try {
            val res = NetworkClient.apiService.getPendingWalletTopups()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _pendingBackendTopups.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Pending wallet top-ups unavailable: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun restoreCheckoutStates() {
        val store = NetworkClient.checkoutSessionStore
        val currentUid = NetworkClient.currentUserId()
        refreshHistoricalRecoverableTopups(store, currentUid)
        val topupSess = store.getLatestRestorableSession(CheckoutFlowType.WALLET_TOPUP, currentUid)
        if (topupSess != null && _topupState.value is TopupState.Idle) {
            _topupState.value = when (topupSess.state) {
                CheckoutSessionState.VERIFICATION_RETRYABLE ->
                    TopupState.Error(topupSess.failureReason ?: "Wallet verification interrupted; retry available.")
                CheckoutSessionState.VERIFICATION_PENDING ->
                    TopupState.ReconciliationRequired("Previous top-up verification interrupted; refresh wallet or contact support.")
                CheckoutSessionState.PAYMENT_AUTHORIZED ->
                    TopupState.AuthorizedPending("Wallet top-up payment authorized by gateway; awaiting final capture.")
                CheckoutSessionState.RECONCILIATION_REQUIRED ->
                    TopupState.ReconciliationRequired(topupSess.failureReason ?: "Wallet payment requires backend reconciliation.")
                else -> _topupState.value
            }
        }
        val rideSess = store.getLatestRestorableSession(CheckoutFlowType.RIDE_FARE, currentUid)
        if (rideSess != null && _ridePaymentState.value is RidePaymentState.Idle) {
            _ridePaymentState.value = when (rideSess.state) {
                CheckoutSessionState.VERIFICATION_RETRYABLE ->
                    RidePaymentState.Error(rideSess.failureReason ?: "Ride payment verification interrupted; retry available.")
                CheckoutSessionState.VERIFICATION_PENDING ->
                    RidePaymentState.ReconciliationRequired("Previous ride verification interrupted; check ride payment status.")
                CheckoutSessionState.PAYMENT_AUTHORIZED ->
                    RidePaymentState.AuthorizedPending("Ride payment authorized by gateway; awaiting capture confirmation.")
                CheckoutSessionState.RECONCILIATION_REQUIRED ->
                    RidePaymentState.ReconciliationRequired(rideSess.failureReason ?: "Ride payment requires backend reconciliation.")
                else -> _ridePaymentState.value
            }
        }
    }

    // Sealed class for UI state management
    sealed class TopupState {
        object Idle : TopupState()
        object CreatingOrder : TopupState()
        object CheckoutOpen : TopupState()
        object Verifying : TopupState()
        data class AuthorizedPending(val message: String) : TopupState()
        data class ReconciliationRequired(val message: String) : TopupState()
        data class Success(val balanceRupees: Double) : TopupState()
        data class Error(val message: String) : TopupState()
    }

    private val _topupState = MutableStateFlow<TopupState>(TopupState.Idle)
    val topupState: StateFlow<TopupState> = _topupState.asStateFlow()

    sealed class RidePaymentState {
        object Idle : RidePaymentState()
        object CreatingOrder : RidePaymentState()
        object CheckoutOpen : RidePaymentState()
        object Verifying : RidePaymentState()
        data class AuthorizedPending(val message: String) : RidePaymentState()
        data class ReconciliationRequired(val message: String) : RidePaymentState()
        data class Success(val message: String, val rideId: String?) : RidePaymentState()
        data class Error(val message: String) : RidePaymentState()
    }

    private val _ridePaymentState = MutableStateFlow<RidePaymentState>(RidePaymentState.Idle)
    val ridePaymentState: StateFlow<RidePaymentState> = _ridePaymentState.asStateFlow()

    fun launchWalletTopupCheckout(activity: android.app.Activity, amountRupees: Double) {
        if (activeTopupLaunchInProgress ||
            _topupState.value is TopupState.CreatingOrder ||
            _topupState.value is TopupState.CheckoutOpen ||
            _topupState.value is TopupState.Verifying
        ) {
            return
        }
        val amountCents = Math.round(amountRupees * 100.0).toInt()
        if (amountCents < 10000) {
            _topupState.value = TopupState.Error("Minimum wallet top-up is ₹100.00")
            return
        }
        activeTopupLaunchInProgress = true
        val currentUid = NetworkClient.currentUserId()
        val intentScopeKey = "WALLET_TOPUP_${currentUid ?: "anon"}_${amountCents}"
        val idemKey = NetworkClient.checkoutSessionStore.getOrCreateScopedIdempotencyKey(intentScopeKey, "topup")
        _topupState.value = TopupState.CreatingOrder

        scope.launch {
            try {
                val res = NetworkClient.apiService.createWalletTopupOrder(
                    TopupCreateOrderRequest(
                        amountCents = amountCents,
                        idempotencyKey = idemKey
                    )
                )
                if (res.isSuccessful && res.body() != null) {
                    val body = res.body()!!
                    val keyId = body.keyId?.trim().orEmpty()
                    val orderId = body.orderId.trim()
                    val serverAmountCents = body.amountCents
                    if (!CheckoutSessionStore.isValidRazorpayPublicKey(keyId) || orderId.isEmpty() || serverAmountCents <= 0) {
                        NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                        _topupState.value = TopupState.Error("Razorpay configuration unavailable or invalid; checkout aborted safely.")
                        return@launch
                    }

                    val previousSession = NetworkClient.checkoutSessionStore.getSessionByOrderId(orderId)
                    if (body.reusedExistingOrder &&
                        !previousSession?.keyId.isNullOrBlank() &&
                        previousSession?.keyId != keyId
                    ) {
                        NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                        _topupState.value = TopupState.Error("Razorpay merchant credentials changed; please tap recharge again to generate a fresh order.")
                        return@launch
                    }

                    NetworkClient.checkoutSessionStore.saveSession(
                        CheckoutSession(
                            orderId = orderId,
                            backendPaymentId = body.paymentId,
                            checkoutType = CheckoutFlowType.WALLET_TOPUP,
                            rideId = null,
                            userId = currentUid,
                            amountCents = serverAmountCents,
                            currency = body.currency.ifBlank { "INR" },
                            idempotencyKey = idemKey,
                            keyId = keyId,
                            state = CheckoutSessionState.ORDER_CREATED
                        )
                    )
                    NetworkClient.checkoutSessionStore.markCheckoutOpen(orderId)
                    _topupState.value = TopupState.CheckoutOpen

                    withContext(Dispatchers.Main) {
                        val checkout = com.razorpay.Checkout()
                        checkout.setKeyID(keyId)

                        val options = org.json.JSONObject().apply {
                            put("name", "Vaisentra Mobility")
                            put("description", "Wallet Recharge ₹${String.format(java.util.Locale.US, "%.2f", serverAmountCents / 100.0)}")
                            put("currency", body.currency.ifBlank { "INR" })
                            put("amount", serverAmountCents)
                            put("order_id", orderId)
                            put("theme.color", "#0D9488")
                        }
                        checkout.open(activity, options)
                    }
                } else {
                    if (res.code() in 400..499) {
                        NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                    }
                    val errMsg = parseApiErrorMessage(
                        res.errorBody()?.string(),
                        "Order creation failed: HTTP ${res.code()}"
                    )
                    _topupState.value = TopupState.Error(errMsg)
                }
            } catch (e: Exception) {
                _topupState.value = TopupState.Error(e.message ?: "Network error creating top-up order")
            } finally {
                activeTopupLaunchInProgress = false
            }
        }
    }

    fun launchRidePaymentCheckout(activity: android.app.Activity, rideId: String, @Suppress("UNUSED_PARAMETER") amountRupees: Double = 0.0) {
        if (rideId.isBlank()) {
            _ridePaymentState.value = RidePaymentState.Error("Invalid ride reference for payment.")
            return
        }
        if (activeRideLaunchInProgress ||
            _ridePaymentState.value is RidePaymentState.CreatingOrder ||
            _ridePaymentState.value is RidePaymentState.CheckoutOpen ||
            _ridePaymentState.value is RidePaymentState.Verifying
        ) {
            return
        }
        activeRideLaunchInProgress = true
        val currentUid = NetworkClient.currentUserId()
        val intentScopeKey = "RIDE_FARE_${currentUid ?: "anon"}_${rideId}"
        val idemKey = NetworkClient.checkoutSessionStore.getOrCreateScopedIdempotencyKey(intentScopeKey, "ride_${rideId.take(12)}")
        _ridePaymentState.value = RidePaymentState.CreatingOrder

        scope.launch {
            try {
                // Server computes authoritative fare from Ride DB record; never send client-calculated totals
                val res = NetworkClient.apiService.createRidePaymentOrder(
                    RidePaymentOrderRequest(
                        rideId = rideId,
                        idempotencyKey = idemKey
                    )
                )
                if (res.isSuccessful && res.body() != null) {
                    val body = res.body()!!
                    val effectiveOrderId = body.effectiveOrderId.trim()
                    val keyId = body.keyId?.trim().orEmpty()
                    val serverAmountCents = body.amountCents
                    if (!CheckoutSessionStore.isValidRazorpayPublicKey(keyId) || effectiveOrderId.isEmpty() || serverAmountCents <= 0) {
                        NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                        _ridePaymentState.value = RidePaymentState.Error("Razorpay configuration unavailable or invalid for ride payment.")
                        return@launch
                    }

                    NetworkClient.checkoutSessionStore.saveSession(
                        CheckoutSession(
                            orderId = effectiveOrderId,
                            backendPaymentId = body.paymentId,
                            checkoutType = CheckoutFlowType.RIDE_FARE,
                            rideId = rideId,
                            userId = currentUid,
                            amountCents = serverAmountCents,
                            currency = body.currency.ifBlank { "INR" },
                            idempotencyKey = idemKey,
                            state = CheckoutSessionState.ORDER_CREATED
                        )
                    )
                    NetworkClient.checkoutSessionStore.markCheckoutOpen(effectiveOrderId)
                    _ridePaymentState.value = RidePaymentState.CheckoutOpen

                    withContext(Dispatchers.Main) {
                        val checkout = com.razorpay.Checkout()
                        checkout.setKeyID(keyId)

                        val options = org.json.JSONObject().apply {
                            put("name", "Vaisentra Mobility")
                            put("description", "Ride Payment #${rideId.take(8)}")
                            put("currency", body.currency.ifBlank { "INR" })
                            put("amount", serverAmountCents)
                            put("order_id", effectiveOrderId)
                            put("theme.color", "#0D9488")
                        }
                        checkout.open(activity, options)
                    }
                } else {
                    if (res.code() in 400..499) {
                        NetworkClient.checkoutSessionStore.clearScopedIdempotencyKey(intentScopeKey)
                    }
                    _ridePaymentState.value = RidePaymentState.Error("Ride order creation failed: HTTP ${res.code()}")
                }
            } catch (e: Exception) {
                _ridePaymentState.value = RidePaymentState.Error(e.message ?: "Network error creating ride payment order")
            } finally {
                activeRideLaunchInProgress = false
            }
        }
    }

    fun handleRazorpaySuccess(orderId: String, paymentId: String, signature: String) {
        val cleanOrderId = orderId.trim()
        val store = NetworkClient.checkoutSessionStore
        val currentUid = NetworkClient.currentUserId()

        if (cleanOrderId.isEmpty() || paymentId.isBlank() || signature.isBlank()) {
            val cleanPaymentId = paymentId.trim()
            val cleanSig = signature.trim()
            // Preserve order/payment identity without cross-flow fallback, and auto-reconcile wallet top-ups
            val affected = if (cleanOrderId.isNotEmpty()) {
                listOfNotNull(
                    store.markReconciliationRequired(
                        orderId = cleanOrderId,
                        reason = "Gateway callback omitted payment_id or signature; reconciliation required.",
                        paymentId = cleanPaymentId,
                        signature = cleanSig
                    )
                )
            } else {
                store.markOpenCheckoutReconciliationRequired(
                    reason = "Gateway success callback omitted order_id; reconciliation required.",
                    currentUserId = currentUid,
                    paymentId = cleanPaymentId
                )
            }
            val msg = "Gateway callback lacked complete order identity; checking authoritative payment status..."
            affected.forEach { sess ->
                if (sess.checkoutType == CheckoutFlowType.RIDE_FARE) {
                    _ridePaymentState.value = RidePaymentState.ReconciliationRequired(msg)
                } else {
                    _topupState.value = TopupState.ReconciliationRequired(msg)
                    reconcileWalletSession(
                        orderId = sess.orderId,
                        paymentId = sess.paymentId ?: cleanPaymentId.takeIf { it.isNotBlank() },
                        intentScopeKey = "WALLET_TOPUP_${sess.userId ?: "anon"}_${sess.amountCents}",
                        fallbackReason = msg
                    )
                }
            }
            return
        }

        when (val resolution = store.resolveSuccessCallback(cleanOrderId, paymentId, signature, currentUid)) {
            is CallbackResolutionResult.BeginVerification -> executeSessionVerification(resolution.session)
            is CallbackResolutionResult.DuplicateIgnored,
            is CallbackResolutionResult.UnknownOrder,
            is CallbackResolutionResult.OldOrderSuperseded -> {
                // Ignore duplicates, stale superseded orders, or unrecognized order IDs without corrupting active UI flows
                return
            }
            is CallbackResolutionResult.OwnershipMismatch -> {
                val sess = store.getSessionByOrderId(resolution.orderId)
                val err = "Payment callback rejected: account mismatch for order ${resolution.orderId}."
                if (sess?.checkoutType == CheckoutFlowType.RIDE_FARE) {
                    _ridePaymentState.value = RidePaymentState.Error(err)
                } else if (sess?.checkoutType == CheckoutFlowType.WALLET_TOPUP) {
                    _topupState.value = TopupState.Error(err)
                }
            }
            is CallbackResolutionResult.TerminalState -> return
            is CallbackResolutionResult.MissingIdentity -> return
        }
    }

    fun retryPendingVerification(flowType: CheckoutFlowType = CheckoutFlowType.WALLET_TOPUP) {
        val currentUid = NetworkClient.currentUserId()
        val retryable = NetworkClient.checkoutSessionStore.getRetryableSession(flowType, currentUid) ?: return
        val lockedSession = NetworkClient.checkoutSessionStore.tryBeginVerification(
            retryable.orderId,
            retryable.paymentId.orEmpty(),
            retryable.signature.orEmpty(),
            currentUid
        ) ?: return
        executeSessionVerification(lockedSession)
    }

    fun reconcilePendingWalletTopup() {
        val currentUid = NetworkClient.currentUserId()
        val reconcilable = NetworkClient.checkoutSessionStore.getReconcilableSession(CheckoutFlowType.WALLET_TOPUP, currentUid)
        if (reconcilable == null) {
            scope.launch {
                fetchPendingWalletTopups()
                fetchWalletBalance()
            }
            return
        }
        val intentScopeKey = "WALLET_TOPUP_${reconcilable.userId ?: currentUid ?: "anon"}_${reconcilable.amountCents}"
        reconcileWalletSession(
            orderId = reconcilable.orderId,
            paymentId = reconcilable.paymentId,
            intentScopeKey = intentScopeKey,
            fallbackReason = reconcilable.failureReason ?: "Checking authoritative Razorpay payment status..."
        )
    }

    /**
     * Explicitly reconciles a wallet top-up order (including historical TERMINAL_FAILURE checkout
     * sessions or server-listed unsettled orders) against POST /api/v1/wallets/topup/reconcile
     * under the currently authenticated Rider account. Never mutates balance locally.
     */
    fun reconcileWalletTopupByOrderId(orderId: String) {
        val cleanOrderId = orderId.trim()
        if (cleanOrderId.isEmpty()) {
            _topupState.value = TopupState.Error("Valid Razorpay order ID is required.")
            return
        }
        val store = NetworkClient.checkoutSessionStore
        val currentUid = NetworkClient.currentUserId()
        _topupState.value = TopupState.Verifying
        scope.launch {
            reconcileWalletTopupByOrderIdInternal(
                orderId = cleanOrderId,
                store = store,
                currentUserId = currentUid,
                reconcileCall = { req -> NetworkClient.apiService.reconcileWalletTopup(req) },
                refreshWalletCall = { fetchWalletBalance() },
                refreshPendingCall = { fetchPendingWalletTopups() }
            )
        }
    }

    internal suspend fun reconcileWalletTopupByOrderIdInternal(
        orderId: String,
        store: CheckoutSessionStore = NetworkClient.checkoutSessionStore,
        currentUserId: String? = NetworkClient.currentUserId(),
        fallbackReason: String = "Checking authoritative Razorpay payment status...",
        reconcileCall: suspend (TopupReconcileRequest) -> retrofit2.Response<TopupVerifyResponse>,
        refreshWalletCall: suspend () -> Result<WalletBalanceDto>,
        refreshPendingCall: suspend () -> Result<List<PendingWalletTopupOrderDto>>
    ): Result<TopupVerifyResponse> {
        val cleanOrderId = orderId.trim()
        if (cleanOrderId.isEmpty()) {
            _topupState.value = TopupState.Error("Valid Razorpay order ID is required.")
            return Result.failure(IllegalArgumentException("Order ID cannot be blank"))
        }

        // Explicitly promote any matching local historical TERMINAL_FAILURE session to RECONCILIATION_REQUIRED
        // while preserving its order/payment/signature/keyId identity.
        val promoted = store.promoteTerminalSessionForReconciliation(
            orderId = cleanOrderId,
            currentUserId = currentUserId,
            reason = fallbackReason
        )
        val existingSession = promoted ?: store.getSessionByOrderId(cleanOrderId)
        val preservedPaymentId = existingSession?.paymentId?.trim()?.takeIf { it.isNotEmpty() }
        val intentScopeKey = if (existingSession != null) {
            "WALLET_TOPUP_${existingSession.userId ?: currentUserId ?: "anon"}_${existingSession.amountCents}"
        } else {
            ""
        }
        refreshHistoricalRecoverableTopups(store, currentUserId)
        _topupState.value = TopupState.Verifying

        return try {
            val res = reconcileCall(
                TopupReconcileRequest(
                    razorpayOrderId = cleanOrderId,
                    razorpayPaymentId = preservedPaymentId
                )
            )
            if (res.isSuccessful && res.body() != null) {
                val recBody = res.body()!!
                val normalized = recBody.status.trim().uppercase()
                when (normalized) {
                    "SUCCESS", "ALREADY_PROCESSED", "CAPTURED" -> {
                        if (existingSession != null) {
                            store.markVerifiedAndClearIntentKey(cleanOrderId, intentScopeKey)
                        }
                        _topupState.value = TopupState.Success(recBody.balanceRupees)
                    }
                    "AUTHORIZED" -> {
                        if (existingSession != null) {
                            store.markPaymentAuthorized(cleanOrderId, recBody.message)
                        }
                        _topupState.value = TopupState.AuthorizedPending(
                            recBody.message.ifBlank { "Payment authorized by Razorpay; awaiting capture." }
                        )
                    }
                    "FAILED" -> {
                        val failMsg = recBody.message.ifBlank {
                            "Gateway reported payment failure; wallet was not credited."
                        }
                        if (existingSession != null) {
                            store.markTerminalAndClearIntentKey(
                                orderId = cleanOrderId,
                                intentScopeKey = intentScopeKey,
                                finalState = CheckoutSessionState.TERMINAL_FAILURE,
                                reason = failMsg
                            )
                        }
                        _topupState.value = TopupState.Error(failMsg)
                    }
                    else -> {
                        val waitMsg = recBody.message.ifBlank { fallbackReason }
                        if (existingSession != null) {
                            store.markReconciliationRequired(cleanOrderId, reason = waitMsg)
                        }
                        _topupState.value = TopupState.ReconciliationRequired(waitMsg)
                    }
                }
                refreshHistoricalRecoverableTopups(store, currentUserId)
                refreshWalletCall()
                refreshPendingCall()
                Result.success(recBody)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), fallbackReason)
                if (res.code() in 400..499 && res.code() != 429) {
                    if (existingSession != null && existingSession.state == CheckoutSessionState.RECONCILIATION_REQUIRED) {
                        store.markReconciliationRequired(cleanOrderId, reason = err)
                    }
                    _topupState.value = TopupState.Error(err)
                } else {
                    if (existingSession != null) {
                        store.markReconciliationRequired(cleanOrderId, reason = err)
                    }
                    _topupState.value = TopupState.ReconciliationRequired(err)
                }
                refreshHistoricalRecoverableTopups(store, currentUserId)
                refreshWalletCall()
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            val msg = e.message ?: fallbackReason
            if (existingSession != null) {
                store.markReconciliationRequired(cleanOrderId, reason = msg)
            }
            _topupState.value = TopupState.ReconciliationRequired(msg)
            refreshHistoricalRecoverableTopups(store, currentUserId)
            Result.failure(e)
        }
    }

    private fun reconcileWalletSession(
        orderId: String,
        paymentId: String?,
        intentScopeKey: String,
        fallbackReason: String
    ) {
        val store = NetworkClient.checkoutSessionStore
        val cleanOrderId = orderId.trim()
        if (cleanOrderId.isEmpty()) return
        val existing = store.getSessionByOrderId(cleanOrderId)
        val preservedPaymentId = paymentId?.trim()?.takeIf { it.isNotEmpty() }
        if (existing != null && preservedPaymentId != null && existing.paymentId.isNullOrBlank()) {
            store.markReconciliationRequired(cleanOrderId, reason = fallbackReason, paymentId = preservedPaymentId)
        }
        val currentUid = NetworkClient.currentUserId()
        scope.launch {
            reconcileWalletTopupByOrderIdInternal(
                orderId = cleanOrderId,
                store = store,
                currentUserId = currentUid,
                fallbackReason = fallbackReason,
                reconcileCall = { req ->
                    NetworkClient.apiService.reconcileWalletTopup(
                        req.copy(razorpayPaymentId = req.razorpayPaymentId ?: preservedPaymentId)
                    )
                },
                refreshWalletCall = { fetchWalletBalance() },
                refreshPendingCall = { fetchPendingWalletTopups() }
            )
        }
    }

    private fun executeSessionVerification(session: CheckoutSession) {
        val store = NetworkClient.checkoutSessionStore
        val paymentId = session.paymentId.orEmpty()
        val signature = session.signature.orEmpty()
        if (session.checkoutType == CheckoutFlowType.RIDE_FARE) {
            val targetRideId = session.rideId
            val intentScopeKey = "RIDE_FARE_${session.userId ?: "anon"}_${targetRideId ?: session.orderId}"
            _ridePaymentState.value = RidePaymentState.Verifying
            scope.launch {
                try {
                    val res = NetworkClient.apiService.verifyRidePayment(
                        RidePaymentVerifyRequest(
                            razorpayOrderId = session.orderId,
                            razorpayPaymentId = paymentId,
                            razorpaySignature = signature,
                            rideId = targetRideId
                        )
                    )
                    if (res.isSuccessful && res.body() != null) {
                        val respBody = res.body()!!
                        val normalizedStatus = respBody.status.trim().uppercase()
                        when (normalizedStatus) {
                            "CAPTURED", "ALREADY_PROCESSED", "SUCCESS" -> {
                                store.markVerifiedAndClearIntentKey(session.orderId, intentScopeKey)
                                _ridePaymentState.value = RidePaymentState.Success("Ride payment verified successfully!", targetRideId)
                                fetchActiveRide()
                            }
                            "AUTHORIZED" -> {
                                store.markPaymentAuthorized(session.orderId, "Gateway authorized payment; awaiting final capture.")
                                _ridePaymentState.value = RidePaymentState.AuthorizedPending("Ride payment authorized; awaiting gateway capture confirmation.")
                            }
                            else -> {
                                val recMsg = "Unexpected gateway verification status '$normalizedStatus'; reconciliation required."
                                store.markReconciliationRequired(session.orderId, intentScopeKey, recMsg)
                                _ridePaymentState.value = RidePaymentState.ReconciliationRequired(recMsg)
                            }
                        }
                    } else if (res.code() in 400..499 && res.code() != 429) {
                        val errMsg = parseApiErrorMessage(res.errorBody()?.string(), "Verification rejected (HTTP ${res.code()}).")
                        store.markTerminalAndClearIntentKey(session.orderId, intentScopeKey, CheckoutSessionState.TERMINAL_FAILURE, errMsg)
                        _ridePaymentState.value = RidePaymentState.Error(errMsg)
                    } else {
                        val retryMsg = "Verification temporarily unavailable (HTTP ${res.code()}); retry available."
                        store.markRetryableFailure(session.orderId, retryMsg)
                        _ridePaymentState.value = RidePaymentState.Error(retryMsg)
                    }
                } catch (e: Exception) {
                    val netMsg = e.message ?: "Verification network timeout; retry available."
                    store.markRetryableFailure(session.orderId, netMsg)
                    _ridePaymentState.value = RidePaymentState.Error(netMsg)
                }
            }
        } else {
            val intentScopeKey = "WALLET_TOPUP_${session.userId ?: "anon"}_${session.amountCents}"
            _topupState.value = TopupState.Verifying
            scope.launch {
                try {
                    val res = NetworkClient.apiService.verifyWalletTopup(
                        TopupVerifyRequest(
                            razorpayOrderId = session.orderId,
                            razorpayPaymentId = paymentId,
                            razorpaySignature = signature
                        )
                    )
                    if (res.isSuccessful && res.body() != null) {
                        val updated = res.body()!!
                        val normalizedStatus = updated.status.trim().uppercase()
                        when (normalizedStatus) {
                            "SUCCESS", "ALREADY_PROCESSED", "CAPTURED" -> {
                                store.markVerifiedAndClearIntentKey(session.orderId, intentScopeKey)
                                refreshHistoricalRecoverableTopups(store, NetworkClient.currentUserId())
                                _topupState.value = TopupState.Success(updated.balanceRupees)
                                fetchPendingWalletTopups()
                                fetchWalletBalance()
                            }
                            else -> {
                                val recMsg = "Unexpected wallet verification status '$normalizedStatus'; reconciliation required."
                                store.markReconciliationRequired(session.orderId, intentScopeKey, recMsg)
                                refreshHistoricalRecoverableTopups(store, NetworkClient.currentUserId())
                                _topupState.value = TopupState.ReconciliationRequired(recMsg)
                            }
                        }
                    } else if (res.code() in 400..499 && res.code() != 429) {
                        val errMsg = parseApiErrorMessage(res.errorBody()?.string(), "Verification rejected (HTTP ${res.code()}).")
                        // Preserve order & payment identity and reconcile directly against Razorpay before declaring failure,
                        // since webhook capture or key rotation may have already settled this payment.
                        store.markReconciliationRequired(
                            orderId = session.orderId,
                            reason = errMsg,
                            paymentId = paymentId,
                            signature = signature
                        )
                        reconcileWalletSession(
                            orderId = session.orderId,
                            paymentId = paymentId.takeIf { it.isNotBlank() },
                            intentScopeKey = intentScopeKey,
                            fallbackReason = errMsg
                        )
                    } else {
                        val retryMsg = "Verification temporarily unavailable (HTTP ${res.code()}); retry available."
                        store.markRetryableFailure(session.orderId, retryMsg)
                        refreshHistoricalRecoverableTopups(store, NetworkClient.currentUserId())
                        _topupState.value = TopupState.Error(retryMsg)
                    }
                } catch (e: Exception) {
                    val netMsg = e.message ?: "Verification network timeout; retry available."
                    store.markRetryableFailure(session.orderId, netMsg)
                    refreshHistoricalRecoverableTopups(store, NetworkClient.currentUserId())
                    _topupState.value = TopupState.Error(netMsg)
                }
            }
        }
    }

    fun handleRazorpayFailure(code: Int, description: String, orderId: String? = null) {
        val store = NetworkClient.checkoutSessionStore
        val currentUid = NetworkClient.currentUserId()
        val session = store.getSessionByOrderId(orderId)
        if (session != null) {
            if (session.state in setOf(
                    CheckoutSessionState.VERIFIED,
                    CheckoutSessionState.CANCELLED,
                    CheckoutSessionState.TERMINAL_FAILURE,
                    CheckoutSessionState.EXPIRED
                )
            ) {
                return
            }
            val msg = "Payment cancelled ($code): $description"
            val finalState = if (code == com.razorpay.Checkout.PAYMENT_CANCELED || code == 0 || code == 2) {
                CheckoutSessionState.CANCELLED
            } else {
                CheckoutSessionState.TERMINAL_FAILURE
            }
            if (session.checkoutType == CheckoutFlowType.RIDE_FARE) {
                val scopeKey = "RIDE_FARE_${session.userId ?: "anon"}_${session.rideId ?: session.orderId}"
                store.markTerminalAndClearIntentKey(session.orderId, scopeKey, finalState, msg)
                _ridePaymentState.value = RidePaymentState.Error(msg)
            } else {
                val scopeKey = "WALLET_TOPUP_${session.userId ?: "anon"}_${session.amountCents}"
                store.markTerminalAndClearIntentKey(session.orderId, scopeKey, finalState, msg)
                refreshHistoricalRecoverableTopups(store, currentUid)
                _topupState.value = TopupState.Error(msg)
            }
            return
        }
        // Without orderId: never cross-contaminate or blindly guess Ride/Wallet; flag strictly CHECKOUT_OPEN sessions
        val affected = store.markOpenCheckoutReconciliationRequired(
            reason = "Gateway error callback ($code: $description) omitted order_id.",
            currentUserId = currentUid
        )
        affected.forEach { sess ->
            val msg = "Payment outcome ($code) lacked order identity; marked for reconciliation."
            if (sess.checkoutType == CheckoutFlowType.RIDE_FARE) {
                _ridePaymentState.value = RidePaymentState.ReconciliationRequired(msg)
            } else {
                refreshHistoricalRecoverableTopups(store, currentUid)
                _topupState.value = TopupState.ReconciliationRequired(msg)
            }
        }
    }
}

