package com.vaisentra.mobility.driver.data

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.SystemClock
import android.util.Base64
import android.util.Log
import com.mapbox.common.MapboxOptions
import com.vaisentra.mobility.driver.components.DriverDialogController
import com.vaisentra.mobility.driver.components.DriverPopupType
import com.vaisentra.mobility.driver.DriverApplication
import com.vaisentra.mobility.driver.service.DriverLocationForegroundService
import java.io.ByteArrayOutputStream
import java.math.BigDecimal
import java.math.RoundingMode
import java.util.concurrent.ConcurrentHashMap
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Normalizes Indian & international phone numbers to E.164 without silently truncating
 * leading country/trunk prefixes (`+91` or `0`).
 */
fun normalizeIndianPhone(raw: String?): String? {
    if (raw.isNullOrBlank()) return null
    val clean = raw.trim().replace(Regex("[^\\d+]"), "")
    if (clean.isBlank()) return null
    val digits = clean.filter { it.isDigit() }
    if (digits.length < 10) return null

    if (clean.startsWith("+91")) {
        val rest = clean.removePrefix("+91").filter { it.isDigit() }
        val local = if (rest.length == 11 && rest.startsWith("0")) rest.substring(1) else rest
        return if (local.length == 10) "+91$local" else null
    }
    if (clean.startsWith("+")) {
        return if (digits.length in 10..15) "+$digits" else null
    }
    if (digits.length == 10) {
        return "+91$digits"
    }
    if (digits.length == 11 && digits.startsWith("0")) {
        return "+91${digits.substring(1)}"
    }
    if (digits.length == 12 && digits.startsWith("91")) {
        return "+$digits"
    }
    if (digits.length == 13 && digits.startsWith("910")) {
        return "+91${digits.substring(3)}"
    }
    return null
}

/**
 * Convert a rupee amount to integer paise without silently truncating fractional paise.
 */
internal fun rupeesToPaise(amountRupees: Double): Long? {
    if (!amountRupees.isFinite() || amountRupees <= 0.0) return null
    return try {
        BigDecimal.valueOf(amountRupees)
            .movePointRight(2)
            .setScale(0, RoundingMode.UNNECESSARY)
            .longValueExact()
    } catch (_: ArithmeticException) {
        null
    }
}

/**
 * DriverGo Central Repository bridging UI Screens and Popups with FastAPI + Supabase Backend
 */
object DriverRepository {

    private const val MAX_DRIVER_DOCUMENT_BYTES = 5L * 1024L * 1024L

    private const val TAG = "DriverRepository"
    private const val MAX_AVATAR_DIMENSION_PX = 512
    private const val MAX_SELECTED_PROFILE_PHOTO_DIMENSION_PX = 640
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    fun parseApiErrorMessage(raw: String?, defaultMessage: String = "An error occurred"): String {
        if (raw.isNullOrBlank()) return defaultMessage
        return try {
            val element = com.google.gson.JsonParser.parseString(raw)
            if (!element.isJsonObject) {
                return if (raw.length < 120 && !raw.trim().startsWith("{")) raw else defaultMessage
            }
            val json = element.asJsonObject
            fun com.google.gson.JsonElement?.asNonBlankString(): String? {
                if (this == null || isJsonNull || !isJsonPrimitive) return null
                return asString.takeIf { it.isNotBlank() }
            }
            if (json.has("error")) {
                val errEl = json.get("error")
                if (errEl != null && errEl.isJsonObject) {
                    val errorObj = errEl.asJsonObject
                    errorObj.get("message").asNonBlankString()
                        ?: errorObj.get("detail").asNonBlankString()
                        ?: defaultMessage
                } else {
                    errEl.asNonBlankString() ?: defaultMessage
                }
            } else if (json.has("detail")) {
                val detailEl = json.get("detail")
                if (detailEl != null && detailEl.isJsonArray && detailEl.asJsonArray.size() > 0) {
                    val first = detailEl.asJsonArray[0]
                    if (first != null && first.isJsonObject) {
                        first.asJsonObject.get("msg").asNonBlankString() ?: defaultMessage
                    } else {
                        first.asNonBlankString() ?: defaultMessage
                    }
                } else {
                    detailEl.asNonBlankString() ?: defaultMessage
                }
            } else if (json.has("message")) {
                json.get("message").asNonBlankString() ?: defaultMessage
            } else {
                defaultMessage
            }
        } catch (_: Exception) {
            if (raw.length < 120 && !raw.trim().startsWith("{")) raw else defaultMessage
        }
    }

    private val _isBackendOnline = MutableStateFlow(true)
    val isBackendOnline: StateFlow<Boolean> = _isBackendOnline.asStateFlow()

    private val _authExpiredEvents = MutableSharedFlow<Unit>(extraBufferCapacity = 1)
    val authExpiredEvents: SharedFlow<Unit> = _authExpiredEvents.asSharedFlow()

    private val _mapboxAccessToken = MutableStateFlow("")
    val mapboxAccessToken: StateFlow<String> = _mapboxAccessToken.asStateFlow()

    private val _osmVectorTileTemplate = MutableStateFlow("")
    val osmVectorTileTemplate: StateFlow<String> = _osmVectorTileTemplate.asStateFlow()

    suspend fun refreshOsmVectorTileTemplate() {
        try {
            val response = DriverNetworkClient.apiService.getLocationConfig()
            val template = response.body()?.osmVectorTileTemplate?.trim().orEmpty()
            _osmVectorTileTemplate.value = template.takeIf {
                it.startsWith("https://") && it.contains("{z}") &&
                    it.contains("{x}") && it.contains("{y}")
            }.orEmpty()
        } catch (_: Exception) {
            _osmVectorTileTemplate.value = ""
        }
    }

    private val _mapboxAccessState = MutableStateFlow<DriverMapboxAccessCheckResult?>(null)
    val mapboxAccessState: StateFlow<DriverMapboxAccessCheckResult?> = _mapboxAccessState.asStateFlow()

    private val _mapboxTilesRenderedCount = MutableStateFlow(0)
    val mapboxTilesRenderedCount: StateFlow<Int> = _mapboxTilesRenderedCount.asStateFlow()

    internal fun recordMapboxTilesRendered() {
        _mapboxTilesRenderedCount.value = _mapboxTilesRenderedCount.value + 1
    }

    internal var elapsedRealtimeProvider: () -> Long = { SystemClock.elapsedRealtime() }
    private val otpCooldownDeadlinesMs = ConcurrentHashMap<String, Long>()
    private val otpIdempotencyKeys = ConcurrentHashMap<String, String>()

    fun seedConfiguredMapboxToken(token: String) {
        val valid = DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(token)
        if (valid.isNotBlank()) {
            DriverNetworkClient.mapboxPublicToken = valid
            _mapboxAccessToken.value = valid
        }
    }

    fun setMapboxToken(token: String) {
        val valid = DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(token)
        if (valid.isNotBlank()) {
            DriverNetworkClient.mapboxPublicToken = valid
            _mapboxAccessToken.value = valid
            try {
                MapboxOptions.accessToken = valid
            } catch (_: Throwable) {
                // Safe no-op in JVM unit test environments without Mapbox native libs.
            }
        }
    }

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
        val localToken = DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(
            _mapboxAccessToken.value.ifBlank { DriverNetworkClient.mapboxPublicToken }
        )
        if (!forceRefresh && localToken.isNotBlank()) {
            DriverNetworkClient.mapboxPublicToken = localToken
            _mapboxAccessToken.value = localToken
            try {
                withContext(Dispatchers.Main) {
                    ensureMapboxSdkInitialized(context)
                    MapboxOptions.accessToken = localToken
                }
            } catch (_: Throwable) {
            }
            return localToken
        }
        val remoteToken = try {
            val res = DriverNetworkClient.apiService.getLocationConfig()
            val raw = res.body()?.mapboxPublicToken?.trim().orEmpty()
            DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(raw)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "ensureMapboxTokenReady remote fetch failed: ${e.message}")
            ""
        }
        val resolved = remoteToken.ifBlank { localToken }
        DriverNetworkClient.mapboxPublicToken = resolved
        _mapboxAccessToken.value = resolved
        if (resolved.isNotBlank()) {
            try {
                withContext(Dispatchers.Main) {
                    ensureMapboxSdkInitialized(context)
                    MapboxOptions.accessToken = resolved
                }
            } catch (_: Throwable) {
            }
        }
        return resolved
    }

    suspend fun verifyMapboxAccess(
        styleUri: String = "mapbox://styles/mapbox/dark-v11",
        forceRefresh: Boolean = false
    ): DriverMapboxAccessCheckResult = withContext(Dispatchers.IO) {
        verifyMapboxAccessWithDependencies(
            styleUri = styleUri,
            forceRefresh = forceRefresh,
            tokenFetcher = { refresh -> ensureMapboxTokenReady(forceRefresh = refresh) },
            httpProbe = { targetUrl ->
                var conn: HttpURLConnection? = null
                try {
                    conn = (URL(targetUrl).openConnection() as HttpURLConnection).apply {
                        connectTimeout = 6000
                        readTimeout = 6000
                        requestMethod = "GET"
                    }
                    val code = conn.responseCode
                    val err = if (code >= 400) conn.errorStream?.bufferedReader()?.use { it.readText() } else null
                    code to err
                } catch (e: Exception) {
                    0 to (e.message ?: "Network error")
                } finally {
                    conn?.disconnect()
                }
            }
        )
    }

    internal suspend fun verifyMapboxAccessWithDependencies(
        styleUri: String = "mapbox://styles/mapbox/dark-v11",
        forceRefresh: Boolean = false,
        tokenFetcher: suspend (Boolean) -> String,
        httpProbe: (String) -> Pair<Int, String?>
    ): DriverMapboxAccessCheckResult {
        val initialToken = tokenFetcher(forceRefresh).trim()
        var result = DriverMapboxTokenAndErrorEvaluator.verifyEndpointAccess(initialToken, styleUri, httpProbe)
        if (!result.isReady && !forceRefresh &&
            result.classification?.kind in listOf(
                DriverMapboxErrorKind.INVALID_TOKEN,
                DriverMapboxErrorKind.UNAUTHORIZED_401,
                DriverMapboxErrorKind.FORBIDDEN_403
            )
        ) {
            val refreshedToken = tokenFetcher(true).trim()
            if (refreshedToken.isNotBlank() && refreshedToken != initialToken) {
                result = DriverMapboxTokenAndErrorEvaluator.verifyEndpointAccess(refreshedToken, styleUri, httpProbe)
            }
        }
        _mapboxAccessState.value = result
        return result
    }

    suspend fun fetchMapConfig(): Result<String> {
        return try {
            val token = ensureMapboxTokenReady(forceRefresh = true)
            if (token.isNotBlank()) {
                Result.success(token)
            } else {
                Result.failure(IllegalStateException("Valid public Mapbox (pk.) token unavailable"))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "fetchMapConfig exception: ${e.message}")
            Result.failure(e)
        }
    }

    fun getOtpCooldownRemainingSeconds(phone: String): Int {
        val key = normalizeIndianPhone(phone) ?: return 0
        val deadline = otpCooldownDeadlinesMs[key]
        if (deadline != null) {
            val remainingMs = deadline - elapsedRealtimeProvider()
            if (remainingMs > 0L) {
                return ((remainingMs + 999L) / 1000L).toInt()
            }
            otpCooldownDeadlinesMs.remove(key)
            DriverNetworkClient.savePendingOtpCooldownSeconds(key, 0)
            return 0
        }
        return DriverNetworkClient.getPendingOtpCooldownRemainingSeconds(key)
    }

    fun setOtpCooldownSeconds(phone: String, seconds: Int) {
        val key = normalizeIndianPhone(phone) ?: return
        if (seconds > 0) {
            otpCooldownDeadlinesMs[key] = elapsedRealtimeProvider() + (seconds * 1000L)
        } else {
            otpCooldownDeadlinesMs.remove(key)
        }
        DriverNetworkClient.savePendingOtpCooldownSeconds(key, seconds)
    }

    internal fun clearOtpCooldownsForTests() {
        otpCooldownDeadlinesMs.clear()
        otpIdempotencyKeys.clear()
        pendingOtpPhone = ""
        pendingAuthPhone = ""
    }

    init {
        DriverNetworkClient.onAuthExpired = {
            logout()
            _authExpiredEvents.tryEmit(Unit)
        }
    }

    suspend fun checkBackendHealth(): Result<BackendHealthDto> {
        return try {
            val res = DriverNetworkClient.apiService.healthCheck()
            if (res.isSuccessful && res.body() != null) {
                _isBackendOnline.value = true
                Result.success(res.body()!!)
            } else {
                _isBackendOnline.value = false
                Result.failure(IllegalStateException("Backend health check failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            _isBackendOnline.value = false
            Log.w(TAG, "checkBackendHealth exception: ${e.message}")
            Result.failure(e)
        }
    }

    private val _isOnline = MutableStateFlow(false)
    val isOnline: StateFlow<Boolean> = _isOnline.asStateFlow()

    private val _isShiftActive = MutableStateFlow(false)
    val isShiftActive: StateFlow<Boolean> = _isShiftActive.asStateFlow()

    fun setShiftActive(active: Boolean) {
        _isShiftActive.value = active
    }

    private val _currentRideId = MutableStateFlow("")
    val currentRideId: StateFlow<String> = _currentRideId.asStateFlow()

    private val _activeRide = MutableStateFlow<ActiveRideDto?>(null)
    val activeRide: StateFlow<ActiveRideDto?> = _activeRide.asStateFlow()

    private val _unreadNotificationCount = MutableStateFlow(0)
    val unreadNotificationCount: StateFlow<Int> = _unreadNotificationCount.asStateFlow()

    private val _profile = MutableStateFlow(DriverProfileDto())
    val profile: StateFlow<DriverProfileDto> = _profile.asStateFlow()

    private val _profilePhotoUri = MutableStateFlow<String?>(null)
    val profilePhotoUri: StateFlow<String?> = _profilePhotoUri.asStateFlow()

    private val _driverLocation = MutableStateFlow(DriverLiveLocation())
    val driverLocation: StateFlow<DriverLiveLocation> = _driverLocation.asStateFlow()

    fun updateCurrentLocation(lat: Double, lng: Double, heading: Double = 0.0, speedMps: Double = 0.0, address: String? = null) {
        _driverLocation.value = _driverLocation.value.copy(
            latitude = lat,
            longitude = lng,
            heading = heading,
            speedKmh = speedMps * 3.6,
            address = address ?: _driverLocation.value.address,
            isLiveGps = true,
            lastUpdatedTimestamp = System.currentTimeMillis()
        )
    }

    fun initProfilePhoto() {
        val cached = DriverNetworkClient.getProfilePhotoUri()
        if (!cached.isNullOrBlank()) {
            _profilePhotoUri.value = cached
        }
    }

    fun updateProfilePhoto(uri: String?) {
        _profilePhotoUri.value = uri
        if (uri != null) {
            DriverNetworkClient.saveProfilePhotoUri(uri)
        } else {
            DriverNetworkClient.clearProfilePhotoUri()
        }
    }

    /**
     * Chooses a power-of-two decode scale so user-supplied profile images stay small
     * enough for the 48-96dp avatar surfaces instead of allocating their full camera resolution.
     */
    internal fun calculateAvatarInSampleSize(
        sourceWidth: Int,
        sourceHeight: Int,
        maxDimension: Int = MAX_AVATAR_DIMENSION_PX
    ): Int {
        if (sourceWidth <= 0 || sourceHeight <= 0 || maxDimension <= 0) return 1
        var sampleSize = 1
        while (maxOf(sourceWidth / sampleSize, sourceHeight / sampleSize) > maxDimension) {
            sampleSize *= 2
        }
        return sampleSize
    }

    private fun decodeSampledBitmap(bytes: ByteArray, maxDimension: Int): Bitmap? {
        if (bytes.isEmpty()) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null

        val options = BitmapFactory.Options().apply {
            inSampleSize = calculateAvatarInSampleSize(bounds.outWidth, bounds.outHeight, maxDimension)
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)
    }

    private fun decodeSampledBitmap(
        openInputStream: () -> java.io.InputStream?,
        maxDimension: Int
    ): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        openInputStream()?.use { BitmapFactory.decodeStream(it, null, bounds) }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null

        val options = BitmapFactory.Options().apply {
            inSampleSize = calculateAvatarInSampleSize(bounds.outWidth, bounds.outHeight, maxDimension)
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return openInputStream()?.use { BitmapFactory.decodeStream(it, null, options) }
    }

    private fun openHttpAvatarStream(source: String): java.io.InputStream {
        val connection = URL(source).openConnection() as HttpURLConnection
        connection.connectTimeout = 8000
        connection.readTimeout = 8000
        connection.doInput = true
        return try {
            connection.connect()
            val input = connection.inputStream
            object : java.io.FilterInputStream(input) {
                override fun close() {
                    try {
                        super.close()
                    } finally {
                        connection.disconnect()
                    }
                }
            }
        } catch (error: Exception) {
            connection.disconnect()
            throw error
        }
    }

    suspend fun loadAvatarBitmap(context: Context, source: String?): Bitmap? = withContext(Dispatchers.IO) {
        if (source.isNullOrBlank()) return@withContext null
        try {
            when {
                source.startsWith("data:image") -> {
                    val base64Part = source.substringAfter("base64,", missingDelimiterValue = "")
                    if (base64Part.isBlank()) null
                    else decodeSampledBitmap(
                        Base64.decode(base64Part, Base64.DEFAULT),
                        MAX_AVATAR_DIMENSION_PX
                    )
                }
                source.startsWith("http://") || source.startsWith("https://") -> {
                    decodeSampledBitmap(
                        openInputStream = { openHttpAvatarStream(source) },
                        maxDimension = MAX_AVATAR_DIMENSION_PX
                    )
                }
                source.startsWith("content://") || source.startsWith("file://") -> {
                    val uri = Uri.parse(source)
                    decodeSampledBitmap(
                        openInputStream = { context.contentResolver.openInputStream(uri) },
                        maxDimension = MAX_AVATAR_DIMENSION_PX
                    )
                }
                else -> {
                    try {
                        decodeSampledBitmap(
                            Base64.decode(source, Base64.DEFAULT),
                            MAX_AVATAR_DIMENSION_PX
                        )
                    } catch (_: IllegalArgumentException) {
                        val uri = Uri.parse(source)
                        decodeSampledBitmap(
                            openInputStream = { context.contentResolver.openInputStream(uri) },
                            maxDimension = MAX_AVATAR_DIMENSION_PX
                        )
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Failed to decode avatar bitmap: ${e.message}")
            null
        }
    }

    /**
     * Decodes gallery selections before upload without first allocating a full-resolution
     * camera bitmap. The upload path subsequently scales the decoded bitmap to 320px.
     */
    suspend fun decodeSelectedProfilePhoto(context: Context, uri: Uri): Bitmap? = withContext(Dispatchers.IO) {
        decodeSampledBitmap(
            openInputStream = { context.contentResolver.openInputStream(uri) },
            maxDimension = MAX_SELECTED_PROFILE_PHOTO_DIMENSION_PX
        )
    }

    suspend fun uploadProfilePhotoBitmap(context: Context, bitmap: Bitmap): Result<Boolean> {
        return withContext(Dispatchers.IO) {
            try {
                val maxDim = 320
                val scale = minOf(1f, maxDim.toFloat() / maxOf(bitmap.width, bitmap.height))
                val scaledWidth = (bitmap.width * scale).toInt().coerceAtLeast(1)
                val scaledHeight = (bitmap.height * scale).toInt().coerceAtLeast(1)
                val scaledBitmap = if (scale < 1f) Bitmap.createScaledBitmap(bitmap, scaledWidth, scaledHeight, true) else bitmap

                val stream = ByteArrayOutputStream()
                scaledBitmap.compress(Bitmap.CompressFormat.JPEG, 80, stream)
                val bytes = stream.toByteArray()
                val base64DataUri = "data:image/jpeg;base64," + Base64.encodeToString(bytes, Base64.NO_WRAP)

                _profilePhotoUri.value = base64DataUri
                DriverNetworkClient.saveProfilePhotoUri(base64DataUri)
                _profile.value = _profile.value.copy(avatarUrl = base64DataUri)

                val updateRes = DriverNetworkClient.apiService.updateDriverProfile(
                    DriverProfileUpdateRequest(avatarUrl = base64DataUri)
                )
                if (updateRes.isSuccessful) {
                    Log.i(TAG, "Profile photo synced to database successfully via PUT /drivers/profile")
                    Result.success(true)
                } else {
                    val avatarRes = DriverNetworkClient.apiService.updateDriverAvatar(
                        AvatarUpdateRequest(avatarUrl = base64DataUri)
                    )
                    if (avatarRes.isSuccessful) {
                        Log.i(TAG, "Profile photo synced to database successfully via /drivers/avatar")
                        Result.success(true)
                    } else {
                        val authRes = DriverNetworkClient.apiService.updateAuthAvatar(
                            AvatarUpdateRequest(avatarUrl = base64DataUri)
                        )
                        if (authRes.isSuccessful) {
                            Log.i(TAG, "Profile photo synced to database successfully via /auth/avatar")
                            Result.success(true)
                        } else {
                            Result.failure(IllegalStateException("Server update failed: HTTP ${updateRes.code()}"))
                        }
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "uploadProfilePhotoBitmap failed: ${e.message}", e)
                Result.failure(e)
            }
        }
    }

    suspend fun removeProfilePhoto(): Result<Boolean> {
        return withContext(Dispatchers.IO) {
            try {
                _profilePhotoUri.value = null
                DriverNetworkClient.clearProfilePhotoUri()
                _profile.value = _profile.value.copy(avatarUrl = null)
                try {
                    DriverNetworkClient.apiService.deleteDriverAvatar()
                } catch (_: Exception) {}
                try {
                    DriverNetworkClient.apiService.updateDriverProfile(
                        DriverProfileUpdateRequest(avatarUrl = "")
                    )
                } catch (_: Exception) {}
                Result.success(true)
            } catch (e: Exception) {
                Result.failure(e)
            }
        }
    }

    private val _earnings = MutableStateFlow(DriverEarningsSummaryDto())
    val earnings: StateFlow<DriverEarningsSummaryDto> = _earnings.asStateFlow()

    private val _scorecard = MutableStateFlow(ScorecardDto())
    val scorecard: StateFlow<ScorecardDto> = _scorecard.asStateFlow()

    private val _dailyTarget = MutableStateFlow(DailyIncentiveDto())
    val dailyTarget: StateFlow<DailyIncentiveDto> = _dailyTarget.asStateFlow()

    private val _documents = MutableStateFlow<List<DriverDocumentDto>>(emptyList())
    val documents: StateFlow<List<DriverDocumentDto>> = _documents.asStateFlow()

    private val _vehicles = MutableStateFlow<List<DriverVehicleDto>>(emptyList())
    val vehicles: StateFlow<List<DriverVehicleDto>> = _vehicles.asStateFlow()

    private val _assignedVehicle = MutableStateFlow<DriverVehicleDto?>(null)
    val assignedVehicle: StateFlow<DriverVehicleDto?> = _assignedVehicle.asStateFlow()

    private val _vehicleCategories = MutableStateFlow<List<VehicleCategoryDto>>(emptyList())
    val vehicleCategories: StateFlow<List<VehicleCategoryDto>> = _vehicleCategories.asStateFlow()

    private val _ledger = MutableStateFlow<List<LedgerItemDto>>(emptyList())
    val ledger: StateFlow<List<LedgerItemDto>> = _ledger.asStateFlow()

    private val _activeOffer = MutableStateFlow<DispatchOfferDto?>(null)
    val activeOffer: StateFlow<DispatchOfferDto?> = _activeOffer.asStateFlow()

    private val _emergencyContacts = MutableStateFlow<List<EmergencyContactDto>>(emptyList())
    val emergencyContacts: StateFlow<List<EmergencyContactDto>> = _emergencyContacts.asStateFlow()

    private val _driverIncidents = MutableStateFlow<List<DriverIncidentDto>>(emptyList())
    val driverIncidents: StateFlow<List<DriverIncidentDto>> = _driverIncidents.asStateFlow()

    private val _sharedPoolTrip = MutableStateFlow<SharedPoolTripDto?>(null)
    val sharedPoolTrip: StateFlow<SharedPoolTripDto?> = _sharedPoolTrip.asStateFlow()

    private val _rideStops = MutableStateFlow<List<RideStopDto>>(emptyList())
    val rideStops: StateFlow<List<RideStopDto>> = _rideStops.asStateFlow()

    private val _trainingModules = MutableStateFlow<List<TrainingModuleDto>>(emptyList())
    val trainingModules: StateFlow<List<TrainingModuleDto>> = _trainingModules.asStateFlow()

    private val _driverTickets = MutableStateFlow<List<DriverTicketDto>>(emptyList())
    val driverTickets: StateFlow<List<DriverTicketDto>> = _driverTickets.asStateFlow()

    private val _supportTickets = MutableStateFlow<List<DriverSupportTicketDto>>(emptyList())
    val supportTickets: StateFlow<List<DriverSupportTicketDto>> = _supportTickets.asStateFlow()

    private val _notifications = MutableStateFlow<List<NotificationItemDto>>(emptyList())
    val notifications: StateFlow<List<NotificationItemDto>> = _notifications.asStateFlow()

    private val _heatMapClusters = MutableStateFlow<List<HeatMapClusterDto>>(emptyList())
    val heatMapClusters: StateFlow<List<HeatMapClusterDto>> = _heatMapClusters.asStateFlow()

    private val _roadRestrictions = MutableStateFlow<List<RoadRestrictionDto>>(emptyList())
    val roadRestrictions: StateFlow<List<RoadRestrictionDto>> = _roadRestrictions.asStateFlow()

    private val _driverPreferences = MutableStateFlow(DriverPreferencesState())
    val driverPreferences: StateFlow<DriverPreferencesState> = _driverPreferences.asStateFlow()

    private val _payoutAccounts = MutableStateFlow<List<PayoutAccountDto>>(emptyList())
    val payoutAccounts: StateFlow<List<PayoutAccountDto>> = _payoutAccounts.asStateFlow()

    private val _payoutHistory = MutableStateFlow<List<PayoutHistoryItemDto>>(emptyList())
    val payoutHistory: StateFlow<List<PayoutHistoryItemDto>> = _payoutHistory.asStateFlow()

    private val _payoutHistoryLoading = MutableStateFlow(false)
    val payoutHistoryLoading: StateFlow<Boolean> = _payoutHistoryLoading.asStateFlow()

    private val _payoutHistoryError = MutableStateFlow<String?>(null)
    val payoutHistoryError: StateFlow<String?> = _payoutHistoryError.asStateFlow()

    private val _weeklyGoal = MutableStateFlow(WeeklyGoalDto())
    val weeklyGoal: StateFlow<WeeklyGoalDto> = _weeklyGoal.asStateFlow()

    private val _incentiveMilestones = MutableStateFlow<List<IncentiveMilestoneDto>>(emptyList())
    val incentiveMilestones: StateFlow<List<IncentiveMilestoneDto>> = _incentiveMilestones.asStateFlow()

    private val _rideBreakdown = MutableStateFlow<RideBreakdownDto?>(null)
    val rideBreakdown: StateFlow<RideBreakdownDto?> = _rideBreakdown.asStateFlow()

    private val _financialSupportRequests = MutableStateFlow<List<FinancialSupportDto>>(emptyList())
    val financialSupportRequests: StateFlow<List<FinancialSupportDto>> = _financialSupportRequests.asStateFlow()

    private val _driverRatings = MutableStateFlow<List<DriverRatingItemDto>>(emptyList())
    val driverRatings: StateFlow<List<DriverRatingItemDto>> = _driverRatings.asStateFlow()

    private val _ratingAppeals = MutableStateFlow<List<Map<String, Any>>>(emptyList())
    val ratingAppeals: StateFlow<List<Map<String, Any>>> = _ratingAppeals.asStateFlow()

    private val _audioRecordingStatus = MutableStateFlow<AudioRecordingStatusResponse?>(null)
    val audioRecordingStatus: StateFlow<AudioRecordingStatusResponse?> = _audioRecordingStatus.asStateFlow()

    private val _isAudioRecordingActive = MutableStateFlow(false)
    val isAudioRecordingActive: StateFlow<Boolean> = _isAudioRecordingActive.asStateFlow()

    fun setAudioRecordingActive(active: Boolean) {
        _isAudioRecordingActive.value = active
    }

    @Volatile
    var pendingAuthPhone: String = ""

    var pendingOtpPhone: String
        get() = DriverNetworkClient.getPendingOtpPhone().orEmpty()
        set(value) { DriverNetworkClient.savePendingOtpPhone(value) }

    suspend fun requestOtp(phone: String, appHash: String? = null): Result<Boolean> {
        return try {
            val normalizedPhone = normalizeIndianPhone(phone)
                ?: return Result.failure(IllegalArgumentException("Please enter a valid 10-digit mobile number"))
            val idempotencyKey = otpIdempotencyKeys.getOrPut(normalizedPhone) {
                "otp_driver_${java.util.UUID.randomUUID()}"
            }
            val res = DriverNetworkClient.apiService.sendOtp(
                OtpSendRequest(phoneNumber = normalizedPhone, role = "driver", appHash = appHash),
                idempotencyKey
            )
            if (res.isSuccessful) {
                otpIdempotencyKeys.remove(normalizedPhone, idempotencyKey)
                val cooldownSec = (res.body()?.get("resend_cooldown_seconds") as? Number)?.toInt() ?: 60
                setOtpCooldownSeconds(normalizedPhone, cooldownSec)
                Result.success(true)
            } else {
                val rawErr = res.errorBody()?.string()
                val errMsg = parseApiErrorMessage(
                    rawErr,
                    "Unable to send verification code (HTTP ${res.code()}). Please try again."
                )
                if (res.code() == 429) {
                    otpIdempotencyKeys.remove(normalizedPhone, idempotencyKey)
                    val headerRetry = res.headers()["Retry-After"]?.toIntOrNull()
                    val parsedWait = Regex("wait\\s+(\\d+)\\s+second", RegexOption.IGNORE_CASE)
                        .find(errMsg)?.groupValues?.getOrNull(1)?.toIntOrNull()
                    val cooldownSec = headerRetry ?: parsedWait ?: 60
                    setOtpCooldownSeconds(normalizedPhone, cooldownSec)
                    // A 429 means an OTP is already within the server-enforced resend window.
                    Result.success(true)
                } else {
                    if (res.code() in 400..499) {
                        otpIdempotencyKeys.remove(normalizedPhone, idempotencyKey)
                        pendingOtpPhone = ""
                    }
                    Log.w(TAG, "requestOtp failed: HTTP ${res.code()}")
                    Result.failure(IllegalStateException(errMsg))
                }
            }
        } catch (e: Exception) {
            // Keep pending phone and idempotency key after an ambiguous network failure:
            // the provider may have accepted the SMS even if this response was lost.
            Log.e(TAG, "requestOtp exception: ${e.message}", e)
            Result.failure(e)
        }
    }

    private fun launchPostLoginSync() {
        com.vaisentra.mobility.driver.fcm.DriverFcmManager.syncTokenIfAuthenticated(force = true)
        scope.launch {
            launch { fetchMapConfig() }
            launch { fetchDriverProfile() }
            launch { fetchDriverAvailability() }
            launch { fetchDriverVehicles() }
            launch { fetchEarningsSummary() }
            launch { fetchDriverDocuments() }
            launch { fetchPerformanceScorecard() }
            launch { fetchDailyTargets() }
            launch { fetchActiveRide() }
            launch { fetchUnreadNotificationsCount() }
        }
    }

    suspend fun verifyOtp(phone: String, otp: String): Result<DriverTokenResponse> {
        return try {
            val normalizedPhone = normalizeIndianPhone(phone)
                ?: return Result.failure(IllegalArgumentException("Please enter a valid 10-digit mobile number"))
            val res = DriverNetworkClient.apiService.verifyOtp(
                OtpVerifyRequest(
                    phoneNumber = normalizedPhone,
                    otpCode = otp.trim(),
                    role = "driver"
                )
            )
            if (!res.isSuccessful) {
                val errMsg = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "OTP verification failed (HTTP ${res.code()})"
                )
                Log.w(TAG, "verifyOtp failed: $errMsg")
                return Result.failure(IllegalStateException(errMsg))
            }
            val body = res.body() ?: return Result.failure(IllegalStateException("Empty verification response from server"))
            val token = body.accessToken.trim()
            if (token.isBlank()) {
                return Result.failure(IllegalStateException("Backend returned an empty access token"))
            }

            // Persist the authenticated session before clearing the OTP restore marker.
            DriverNetworkClient.setAuthToken(token, body.refreshToken)
            otpCooldownDeadlinesMs.remove(normalizedPhone)
            otpIdempotencyKeys.remove(normalizedPhone)
            pendingOtpPhone = ""
            DriverNetworkClient.savePendingOtpCooldownSeconds(normalizedPhone, 0)
            launchPostLoginSync()
            Result.success(body)
        } catch (e: Exception) {
            Log.e(TAG, "verifyOtp exception: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun resetPasswordWithOtp(phone: String, otp: String, newPassword: String): Result<Boolean> {
        return try {
            val normalizedPhone = normalizeIndianPhone(phone)
                ?: return Result.failure(IllegalArgumentException("Please enter a valid 10-digit mobile number"))
            if (newPassword.length < 12) {
                return Result.failure(IllegalArgumentException("Password must be at least 12 characters"))
            }
            val res = DriverNetworkClient.apiService.resetPasswordWithOtp(
                PasswordResetWithOtpRequest(
                    phoneNumber = normalizedPhone,
                    otpCode = otp.trim(),
                    newPassword = newPassword
                )
            )
            if (!res.isSuccessful) {
                val errMsg = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Unable to reset password (HTTP ${res.code()})"
                )
                Log.w(TAG, "resetPasswordWithOtp failed: $errMsg")
                return Result.failure(IllegalStateException(errMsg))
            }
            val body = res.body()
            val token = body?.accessToken?.trim().orEmpty()
            if (token.isBlank()) {
                return Result.failure(IllegalStateException("Password reset failed: missing session token"))
            }
            DriverNetworkClient.setAuthToken(token, body?.refreshToken)
            launchPostLoginSync()
            Result.success(true)
        } catch (e: Exception) {
            Log.e(TAG, "resetPasswordWithOtp exception: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun registerDriver(
        phone: String,
        fullName: String,
        password: String,
        licenseNumber: String,
        vehicleType: String,
        appHash: String? = null
    ): Result<Boolean> {
        return try {
            val normPhone = normalizeIndianPhone(phone)
                ?: return Result.failure(IllegalArgumentException("Please enter a valid 10-digit mobile number"))
            val res = DriverNetworkClient.apiService.registerDriver(
                DriverSignupRequest(
                    phoneNumber = normPhone,
                    fullName = fullName,
                    password = password,
                    licenseNumber = licenseNumber,
                    vehicleType = vehicleType
                )
            )
            if (res.isSuccessful) {
                pendingAuthPhone = normPhone
                pendingOtpPhone = normPhone
                val otpResult = requestOtp(normPhone, appHash)
                if (otpResult.isSuccess) {
                    Result.success(true)
                } else {
                    Result.failure(
                        IllegalStateException(
                            "Registration was saved, but the verification SMS could not be sent. Return to sign-in and request an OTP. " +
                                (otpResult.exceptionOrNull()?.message ?: "")
                        )
                    )
                }
            } else {
                val errMsg = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Registration failed: HTTP ${res.code()}"
                )
                Log.w(TAG, "registerDriver failed: $errMsg")
                Result.failure(IllegalStateException(errMsg))
            }
        } catch (e: Exception) {
            Log.e(TAG, "registerDriver exception: ${e.message}", e)
            Result.failure(e)
        }
    }

    internal fun filterActiveVehicleCategories(raw: List<VehicleCategoryDto>): List<VehicleCategoryDto> =
        raw.filter { it.isActive != false }

    suspend fun fetchVehicleCategories(): Result<List<VehicleCategoryDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getVehicleCategories()
            if (res.isSuccessful && res.body() != null) {
                val list = filterActiveVehicleCategories(res.body()!!)
                _vehicleCategories.value = list
                Result.success(list)
            } else {
                Result.failure(Exception("Failed to load vehicle categories: ${res.code()}"))
            }
        } catch (e: Exception) {
            Log.e(TAG, "fetchVehicleCategories error: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun driverLogin(phone: String, pinOrOtp: String, loginType: String = "PASSWORD"): Result<Boolean> {
        val normalizedPhone = normalizeIndianPhone(phone)
            ?: return Result.failure(IllegalArgumentException("Please enter a valid 10-digit mobile number"))
        if (loginType.equals("OTP", ignoreCase = true)) {
            val verifyRes = verifyOtp(normalizedPhone, pinOrOtp)
            return if (verifyRes.isSuccess) {
                Result.success(true)
            } else {
                Result.failure(verifyRes.exceptionOrNull() ?: IllegalStateException("OTP verification failed"))
            }
        }
        return try {
            val res = DriverNetworkClient.apiService.login(
                DriverLoginRequest(
                    identifier = normalizedPhone,
                    password = pinOrOtp,
                    loginType = loginType
                )
            )
            val body = res.body()
            val token = body?.accessToken
            if (res.isSuccessful && !token.isNullOrBlank()) {
                DriverNetworkClient.setAuthToken(token, body.refreshToken)
                launchPostLoginSync()
                Result.success(true)
            } else {
                val errMsg = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Login failed (HTTP ${res.code()})"
                )
                Log.w(TAG, "driverLogin failed: $errMsg")
                Result.failure(IllegalStateException(errMsg))
            }
        } catch (e: Exception) {
            Log.e(TAG, "driverLogin exception: ${e.message}", e)
            Result.failure(e)
        }
    }

    fun logout() {
        _isOnline.value = false
        _currentRideId.value = ""
        _activeRide.value = null
        _activeOffer.value = null
        _rideBreakdown.value = null
        _unreadNotificationCount.value = 0
        DriverLocationManager.onDriverOnlineStatusChanged(false)
        DriverLocationForegroundService.stop(DriverApplication.instance)
        DriverLocationManager.stopTracking()
        DriverWebSocketClient.disconnectAll()
        com.vaisentra.mobility.driver.fcm.DriverFcmManager.deactivateAndLogoutAsync()
    }

    suspend fun fetchDriverAvailability(syncLocationService: Boolean = true): Result<DriverAvailabilityDto> {
        return try {
            val res = DriverNetworkClient.apiService.getAvailability()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _isOnline.value = body.isOnline
                if (syncLocationService) {
                    if (body.isOnline) {
                        DriverLocationForegroundService.start(DriverApplication.instance)
                    } else {
                        DriverLocationForegroundService.stop(DriverApplication.instance)
                    }
                }
                if (body.isOnline) {
                    DriverWebSocketClient.connectDispatchChannel()
                    DriverLocationManager.onDriverOnlineStatusChanged(true)
                } else {
                    DriverLocationManager.onDriverOnlineStatusChanged(false)
                    if (body.activeRideId.isNullOrBlank()) {
                        DriverWebSocketClient.disconnectAll()
                    }
                }
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getAvailability failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchActiveRide(): Result<ActiveRideDto?> {
        return try {
            val res = DriverNetworkClient.apiService.getActiveRide()
            if (res.isSuccessful) {
                val ride = res.body()?.activeRide
                val isActive = ride?.isActiveStatus() == true
                _activeRide.value = if (isActive) ride else null
                if (isActive) {
                    _currentRideId.value = ride!!.id
                    DriverWebSocketClient.connectRideTracking(ride.id)
                } else {
                    _currentRideId.value = ""
                    DriverWebSocketClient.disconnectRideTracking()
                }
                Result.success(_activeRide.value)
            } else if (res.code() == 404) {
                _activeRide.value = null
                _currentRideId.value = ""
                Result.success(null)
            } else {
                // Preserve cached active ride across transient 5xx responses
                Result.failure(IllegalStateException("getActiveRide failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            // Preserve cached active ride across transient network errors
            Result.failure(e)
        }
    }

    fun clearActiveRide() {
        _activeRide.value = null
        _currentRideId.value = ""
    }

    fun clearSettlementState() {
        _activeOffer.value = null
        _activeRide.value = null
        _currentRideId.value = ""
        _rideBreakdown.value = null
    }

    fun updateActiveRideStatus(rideId: String, status: String) {
        val normalizedStatus = status.trim().uppercase()
        if (rideId.isBlank() || normalizedStatus.isBlank()) return
        val currentRide = _activeRide.value
        if (currentRide == null || currentRide.id != rideId) {
            // The WebSocket snapshot may arrive before the REST active-ride fetch.
            scope.launch { fetchActiveRide() }
            return
        }
        if (normalizedStatus in setOf("COMPLETED", "CANCELLED", "EXPIRED")) {
            clearActiveRide()
            DriverWebSocketClient.disconnectRideTracking()
            return
        }
        if (normalizedStatus in ActiveRideDto.ACTIVE_STATUSES) {
            _activeRide.value = currentRide.copy(status = normalizedStatus)
            _currentRideId.value = rideId
        }
    }

    suspend fun fetchUnreadNotificationsCount(): Result<Int> {
        return try {
            val res = DriverNetworkClient.apiService.getNotificationsInbox(unreadOnly = true, limit = 1)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _unreadNotificationCount.value = body.unreadCount
                Result.success(body.unreadCount)
            } else {
                Result.failure(IllegalStateException("getNotificationsInbox failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun startShiftOdometer(km: Double, soc: Int = 92, vehicleId: String? = null): Result<Boolean> {
        return try {
            val targetVehicleId = vehicleId ?: _assignedVehicle.value?.vehicleId
            val res = DriverNetworkClient.apiService.startShift(
                StartShiftRequest(vehicleId = targetVehicleId, startOdometerKm = km)
            )
            if (res.isSuccessful) {
                _isShiftActive.value = true
                setDutyStatus(true)
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException("startShift failed: $err"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun endShiftOdometer(km: Double, soc: Int = 85): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.endShift(EndShiftRequest(endOdometerKm = km))
            if (res.isSuccessful) {
                _isShiftActive.value = false
                setDutyStatus(false)
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException("endShift failed: $err"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchShiftStatus(): Result<DriverShiftStatusDto> {
        return try {
            val res = DriverNetworkClient.apiService.getShiftStatus()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                body.hasActiveShift?.let { _isShiftActive.value = it }
                Result.success(body)
            } else {
                val error = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "getShiftStatus failed (HTTP ${res.code()})"
                )
                Result.failure(IllegalStateException(error))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverDocuments(): Result<List<DriverDocumentDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getDocuments()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _documents.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getDocuments failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun uploadDriverDocument(
        documentType: String,
        uri: Uri,
        context: Context
    ): Result<Boolean> {
        return try {
            val contentResolver = context.contentResolver
            val mimeType = contentResolver.getType(uri) ?: "image/jpeg"
            val inputStream = contentResolver.openInputStream(uri)
                ?: return Result.failure(IllegalStateException("Cannot read selected file."))
            val bytes = inputStream.use { it.readBytes() }
            if (bytes.isEmpty()) {
                return Result.failure(IllegalStateException("Selected file is empty."))
            }

            var fileName = "${documentType.lowercase()}_${System.currentTimeMillis()}"
            val cursor = contentResolver.query(uri, null, null, null, null)
            cursor?.use {
                if (it.moveToFirst()) {
                    val nameIndex = it.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
                    if (nameIndex >= 0) {
                        val retrievedName = it.getString(nameIndex)
                        if (!retrievedName.isNullOrBlank()) {
                            fileName = retrievedName
                        }
                    }
                }
            }
            if (!fileName.contains(".")) {
                val ext = when {
                    mimeType.contains("pdf", ignoreCase = true) -> "pdf"
                    mimeType.contains("png", ignoreCase = true) -> "png"
                    mimeType.contains("webp", ignoreCase = true) -> "webp"
                    else -> "jpg"
                }
                fileName = "$fileName.$ext"
            }

            val requestFile = bytes.toRequestBody(mimeType.toMediaTypeOrNull(), 0, bytes.size)
            val filePart = MultipartBody.Part.createFormData("file", fileName, requestFile)
            val docTypeBody = documentType.toRequestBody("text/plain".toMediaTypeOrNull())

            val res = DriverNetworkClient.apiService.uploadDocument(docTypeBody, filePart)
            if (res.isSuccessful) {
                fetchDriverDocuments()
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDocumentContentBytes(documentId: String): Result<ByteArray> {
        if (documentId.isBlank()) {
            return Result.failure(IllegalArgumentException("Document reference is missing."))
        }
        return try {
            val res = DriverNetworkClient.apiService.getDocumentContent(documentId)
            val body = res.body()
            if (!res.isSuccessful || body == null) {
                body?.close()
                res.errorBody()?.close()
                return Result.failure(IllegalStateException("Failed to load document content: HTTP ${res.code()}"))
            }

            val contentLength = body.contentLength()
            if (contentLength > MAX_DRIVER_DOCUMENT_BYTES) {
                body.close()
                return Result.failure(IllegalStateException("Document exceeds the 5 MB viewing limit."))
            }

            val bytes = body.byteStream().use { input ->
                val output = java.io.ByteArrayOutputStream(
                    if (contentLength in 1L..MAX_DRIVER_DOCUMENT_BYTES) contentLength.toInt() else 32 * 1024
                )
                val buffer = ByteArray(8 * 1024)
                var total = 0L
                while (true) {
                    val read = input.read(buffer)
                    if (read < 0) break
                    total += read.toLong()
                    if (total > MAX_DRIVER_DOCUMENT_BYTES) {
                        throw java.io.IOException("Document exceeds the 5 MB viewing limit.")
                    }
                    output.write(buffer, 0, read)
                }
                output.toByteArray()
            }
            if (bytes.isEmpty()) {
                Result.failure(IllegalStateException("Document content is empty."))
            } else {
                Result.success(bytes)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverOnboardingOverview(): Result<DriverOnboardingOverviewDto> {
        return try {
            val response = DriverNetworkClient.apiService.getDriverOnboardingOverview()
            val body = response.body()
            if (response.isSuccessful && body != null) {
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getDriverOnboardingOverview failed: HTTP ${response.code()}"))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverProfile(): Result<DriverProfileDto> {
        return try {
            val res = DriverNetworkClient.apiService.getProfile()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                val safeBody = body.normalizedForUi()
                _profile.value = safeBody
                if (!safeBody.avatarUrl.isNullOrBlank()) {
                    _profilePhotoUri.value = safeBody.avatarUrl
                    DriverNetworkClient.saveProfilePhotoUri(safeBody.avatarUrl)
                }
                Result.success(safeBody)
            } else {
                Result.failure(IllegalStateException("getProfile failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverVehicles(): Result<List<DriverVehicleDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getDriverVehicles()
            val body = res.body()
            if (res.isSuccessful && !body.isNullOrEmpty()) {
                _vehicles.value = body
                val activeVeh = body.firstOrNull { it.isActiveVehicle || it.isActive } ?: body.firstOrNull()
                _assignedVehicle.value = activeVeh
                if (activeVeh != null) {
                    val currentProf = _profile.value
                    val updatedPlate = currentProf.assignedVehiclePlate.ifBlank { activeVeh.licensePlate }
                    val updatedModel = currentProf.assignedVehicleModel.ifBlank { activeVeh.model }
                    _profile.value = currentProf.copy(
                        assignedVehiclePlate = updatedPlate,
                        assignedVehicleModel = updatedModel
                    )
                }
                Result.success(body)
            } else {
                // Try fetching assigned vehicle directly
                val vRes = DriverNetworkClient.apiService.getActiveVehicle()
                val vBody = vRes.body()
                if (vRes.isSuccessful && vBody != null) {
                    _vehicles.value = listOf(vBody)
                    _assignedVehicle.value = vBody
                    val currentProf = _profile.value
                    _profile.value = currentProf.copy(
                        assignedVehiclePlate = vBody.licensePlate,
                        assignedVehicleModel = vBody.model
                    )
                    Result.success(listOf(vBody))
                } else {
                    Result.success(_vehicles.value)
                }
            }
        } catch (e: Exception) {
            // Fallback attempt
            try {
                val vRes = DriverNetworkClient.apiService.getActiveVehicle()
                val vBody = vRes.body()
                if (vRes.isSuccessful && vBody != null) {
                    _vehicles.value = listOf(vBody)
                    _assignedVehicle.value = vBody
                    Result.success(listOf(vBody))
                } else {
                    Result.failure(e)
                }
            } catch (ex: Exception) {
                Result.failure(e)
            }
        }
    }

    suspend fun updateActiveVehicle(
        plate: String,
        model: String,
        rc: String,
        permit: String,
        color: String = "Electric Green",
        year: Int = 2025,
        categoryId: String? = null
    ): Result<String> {
        return try {
            val res = DriverNetworkClient.apiService.updateActiveVehicle(
                VehicleUpdateDto(
                    categoryId = categoryId?.trim()?.takeIf { it.isNotBlank() },
                    licensePlate = plate.trim().uppercase(),
                    model = model.trim(),
                    rcNumber = rc.trim().uppercase(),
                    permitNumber = permit.trim().uppercase().takeIf { it.isNotBlank() },
                    color = color.trim(),
                    year = year
                )
            )
            if (res.isSuccessful) {
                val body = res.body()
                val status = body?.get("status")?.toString()?.trim()?.uppercase()
                val isActiveVehicle = (body?.get("is_active_vehicle") as? Boolean)
                    ?: (body?.get("is_active") as? Boolean)
                val backendMessage = body?.get("message")?.toString()?.takeIf { it.isNotBlank() }
                fetchDriverVehicles()
                fetchDriverProfile()
                val displayMessage = when {
                    status == "PENDING_VERIFICATION" || isActiveVehicle == false ->
                        "Registered for Admin Fleet Verification"
                    backendMessage != null -> backendMessage
                    else -> "Vehicle details updated in database!"
                }
                Result.success(displayMessage)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "HTTP ${res.code()}")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchAccountLedger(): Result<List<LedgerItemDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getAccountLedger()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _ledger.value = body.ledger
                Result.success(body.ledger)
            } else {
                Result.failure(IllegalStateException("getAccountLedger failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchPerformanceScorecard(): Result<ScorecardDto> {
        return try {
            val res = DriverNetworkClient.apiService.getPerformanceScorecard()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _scorecard.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getPerformanceScorecard failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDailyTargets(): Result<DailyIncentiveDto> {
        return try {
            val res = DriverNetworkClient.apiService.getDailyTargets()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _dailyTarget.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getDailyTargets failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    internal fun resolveOffersPollState(
        currentOffer: DispatchOfferDto?,
        isSuccess: Boolean,
        body: List<DispatchOfferDto>?
    ): DispatchOfferDto? {
        // Preserve in-flight WebSocket offers if HTTP polling hits a transient error or empty response body.
        return if (isSuccess && body != null) body.firstOrNull() else currentOffer
    }

    internal fun resolveOfferExpiryState(
        currentOffer: DispatchOfferDto?,
        expiredRideId: String,
        expiredAssignmentId: String
    ): DispatchOfferDto? {
        if (currentOffer == null) return null
        val matchesRide = currentOffer.rideId == expiredRideId
        val matchesAssignment = expiredAssignmentId.isBlank() ||
            currentOffer.assignmentId == expiredAssignmentId
        return if (matchesRide && matchesAssignment) null else currentOffer
    }

    fun onDispatchOfferExpired(rideId: String, assignmentId: String) {
        if (rideId.isBlank()) return
        _activeOffer.value = resolveOfferExpiryState(_activeOffer.value, rideId, assignmentId)
        scope.launch { fetchActiveOffers() }
    }

    internal fun shouldClearOfferOnAcceptFailure(httpCode: Int): Boolean {
        return httpCode == 404 || httpCode == 409 || httpCode == 410
    }

    suspend fun fetchActiveOffers(): Result<List<DispatchOfferDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getActiveOffers()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _activeOffer.value = resolveOffersPollState(_activeOffer.value, true, body)
                Result.success(body)
            } else {
                if (res.code() == 401 || res.code() == 403) {
                    _activeOffer.value = null
                }
                Result.failure(IllegalStateException("getActiveOffers failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            // Preserve live WebSocket offer across transient network/serialization errors.
            Result.failure(e)
        }
    }

    fun setDutyStatus(online: Boolean, onResult: (Boolean, String?) -> Unit = { _, _ -> }) {
        scope.launch {
            val appContext = DriverApplication.instance
            if (online && !DriverLocationManager.hasLocationPermission(appContext)) {
                withContext(Dispatchers.Main) {
                    onResult(false, "Location permission is required before going on duty.")
                }
                return@launch
            }
            try {
                val res = DriverNetworkClient.apiService.toggleAvailability(DutyStatusUpdateRequest(isOnline = online))
                if (res.isSuccessful) {
                    _isOnline.value = online
                    if (online) {
                        DriverLocationForegroundService.start(appContext)
                    } else {
                        DriverLocationForegroundService.stop(appContext)
                    }
                    DriverLocationManager.onDriverOnlineStatusChanged(online)
                    if (online) {
                        DriverWebSocketClient.connectDispatchChannel()
                        fetchEarningsSummary()
                        fetchActiveOffers()
                        fetchActiveRide()
                    } else {
                        DriverWebSocketClient.disconnectAll()
                    }
                    withContext(Dispatchers.Main) { onResult(true, null) }
                } else {
                    val err = parseApiErrorMessage(res.errorBody()?.string(), "HTTP ${res.code()}")
                    Log.w(TAG, "toggleAvailability returned error: $err")
                    withContext(Dispatchers.Main) { onResult(false, err) }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Failed to update duty status online: ${e.message}")
                withContext(Dispatchers.Main) { onResult(false, e.message) }
            }
        }
    }

    suspend fun fetchEarningsSummary(): Result<DriverEarningsSummaryDto> {
        return try {
            val response = DriverNetworkClient.apiService.getEarningsSummary()
            val body = response.body()
            if (response.isSuccessful && body != null) {
                _earnings.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getEarningsSummary failed: HTTP ${response.code()}"))
            }
        } catch (e: Exception) {
            Log.e(TAG, "fetchEarningsSummary failed: ${e.message}")
            Result.failure(e)
        }
    }

    fun dismissOffer() {
        _activeOffer.value = null
    }

    fun acceptOffer(rideId: String, onComplete: (Boolean, String?) -> Unit = { _, _ -> }) {
        if (rideId.isBlank()) {
            onComplete(false, "Ride offer is no longer available.")
            return
        }
        val assignmentId = _activeOffer.value
            ?.takeIf { it.rideId == rideId }
            ?.assignmentId
            ?.takeIf { it.isNotBlank() }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.acceptRide(rideId, assignmentId)
                if (res.isSuccessful) {
                    _currentRideId.value = rideId
                    _activeOffer.value = null
                    DriverWebSocketClient.connectRideTracking(rideId)
                    fetchActiveRide()
                    withContext(Dispatchers.Main) { onComplete(true, null) }
                } else {
                    val responseBody = res.errorBody()?.string()
                    val failureMessage = parseApiErrorMessage(
                        responseBody,
                        when (res.code()) {
                            404, 409, 410 -> "This ride offer has expired or is no longer available."
                            else -> "Could not accept the ride. Please try again."
                        }
                    )
                    Log.w(TAG, "acceptRide failed with HTTP " + res.code() + ": " + failureMessage)
                    if (shouldClearOfferOnAcceptFailure(res.code())) {
                        if (_activeOffer.value?.rideId == rideId) {
                            _activeOffer.value = null
                        }
                        fetchActiveOffers()
                        fetchActiveRide()
                    }
                    withContext(Dispatchers.Main) { onComplete(false, failureMessage) }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling acceptRide: " + (e.message ?: "unknown error"))
                withContext(Dispatchers.Main) {
                    onComplete(false, e.message ?: "Could not accept the ride.")
                }
            }
        }
    }

    fun rejectOffer(rideId: String, reason: String = "PILOT_DECLINED", onComplete: (Boolean) -> Unit = {}) {
        val assignmentId = _activeOffer.value
            ?.takeIf { it.rideId == rideId }
            ?.assignmentId
            ?.takeIf { it.isNotBlank() }
        _activeOffer.value = null
        if (rideId.isBlank()) {
            onComplete(false)
            return
        }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.rejectOffer(
                    rideId,
                    assignmentId,
                    RejectOfferRequest(reason = reason)
                )
                if (!res.isSuccessful) {
                    Log.w(TAG, "rejectOffer failed with HTTP ${res.code()}")
                }
                withContext(Dispatchers.Main) { onComplete(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling rejectOffer: ${e.message}")
                withContext(Dispatchers.Main) { onComplete(false) }
            }
        }
    }

    fun markArrived(rideId: String, lat: Double? = null, lng: Double? = null, onComplete: (Boolean) -> Unit = {}) {
        if (rideId.isBlank()) {
            onComplete(false)
            return
        }
        scope.launch {
            try {
                val payload = CoordinatePayloadRequest(latitude = lat, longitude = lng)
                val res = DriverNetworkClient.apiService.markArrived(rideId, payload)
                if (res.isSuccessful) {
                    fetchActiveRide()
                } else {
                    Log.w(TAG, "markArrived failed with HTTP ${res.code()}: ${res.errorBody()?.string()}")
                }
                withContext(Dispatchers.Main) { onComplete(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling markArrived: ${e.message}")
                withContext(Dispatchers.Main) { onComplete(false) }
            }
        }
    }

    fun verifyStartOtp(rideId: String, otp: String, onSuccess: () -> Unit, onFailure: () -> Unit) {
        if (rideId.isBlank()) {
            onFailure()
            return
        }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.startTripWithOtp(rideId, StartTripOtpRequest(otpCode = otp))
                if (res.isSuccessful) {
                    _activeRide.value = _activeRide.value?.takeIf { it.id == rideId }?.copy(status = "ARRIVED", otpVerified = true)
                    fetchActiveRide()
                    withContext(Dispatchers.Main) { onSuccess() }
                } else {
                    val err = res.errorBody()?.string() ?: "Invalid OTP"
                    Log.w(TAG, "startTripWithOtp failed: HTTP ${res.code()} - $err")
                    withContext(Dispatchers.Main) { onFailure() }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling startTripWithOtp: ${e.message}")
                withContext(Dispatchers.Main) { onFailure() }
            }
        }
    }

    fun confirmTripDeparture(
        rideId: String,
        onSuccess: () -> Unit,
        onFailure: (String) -> Unit
    ) {
        if (rideId.isBlank()) {
            onFailure("Active ride is unavailable. Refresh the ride and retry.")
            return
        }
        scope.launch {
            try {
                val response = DriverNetworkClient.apiService.confirmTripDeparture(rideId)
                if (response.isSuccessful) {
                    _activeRide.value = _activeRide.value?.takeIf { it.id == rideId }?.copy(status = "IN_PROGRESS", otpVerified = true)
                    fetchActiveRide()
                    withContext(Dispatchers.Main) { onSuccess() }
                } else {
                    val body = response.errorBody()?.string().orEmpty()
                    val detail = runCatching {
                        org.json.JSONObject(body).optString("detail").takeIf { it.isNotBlank() }
                    }.getOrNull() ?: "Could not confirm departure (HTTP ${response.code()})."
                    withContext(Dispatchers.Main) { onFailure(detail) }
                }
            } catch (error: Exception) {
                Log.e(TAG, "confirmTripDeparture failed: ${error.message}")
                withContext(Dispatchers.Main) { onFailure("Network error while confirming departure. Keep the ride at pickup and retry.") }
            }
        }
    }

    fun cancelRideBeforeDeparture(
        rideId: String,
        reason: String,
        onSuccess: () -> Unit,
        onFailure: (String) -> Unit
    ) {
        if (rideId.isBlank()) {
            onFailure("Active ride is unavailable. Refresh the ride and retry.")
            return
        }
        if (reason.trim().length < 3) {
            onFailure("Enter a cancellation reason of at least 3 characters.")
            return
        }
        scope.launch {
            try {
                val response = DriverNetworkClient.apiService.cancelRideBeforeDeparture(
                    rideId,
                    CancelRideRequest(reason = reason.trim())
                )
                if (response.isSuccessful) {
                    clearActiveRide()
                    DriverWebSocketClient.disconnectRideTracking()
                    fetchActiveRide()
                    withContext(Dispatchers.Main) { onSuccess() }
                } else {
                    val body = response.errorBody()?.string().orEmpty()
                    val detail = runCatching {
                        org.json.JSONObject(body).optString("detail").takeIf { it.isNotBlank() }
                    }.getOrNull() ?: "Could not cancel ride (HTTP ${response.code()})."
                    withContext(Dispatchers.Main) { onFailure(detail) }
                }
            } catch (error: Exception) {
                Log.e(TAG, "cancelRideBeforeDeparture failed: ${error.message}")
                withContext(Dispatchers.Main) { onFailure("Network error while cancelling the ride. Verify ride status before retrying.") }
            }
        }
    }

    fun finishTrip(
        rideId: String,
        actualDistanceKm: Double? = null,
        actualDurationMinutes: Double? = null,
        onComplete: (Boolean) -> Unit = {}
    ) {
        if (rideId.isBlank()) {
            onComplete(false)
            return
        }
        scope.launch {
            try {
                val body = FinishTripRequest(
                    actualDistanceKm = actualDistanceKm,
                    actualDurationMinutes = actualDurationMinutes
                )
                val res = DriverNetworkClient.apiService.finishTrip(rideId, body)
                if (res.isSuccessful) {
                    DriverWebSocketClient.disconnectRideTracking()
                    _activeRide.value = null
                    fetchEarningsSummary()
                    fetchDailyTargets()
                    withContext(Dispatchers.Main) { onComplete(true) }
                } else {
                    Log.w(TAG, "finishTrip failed with HTTP ${res.code()}: ${res.errorBody()?.string()}")
                    withContext(Dispatchers.Main) { onComplete(false) }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling finishTrip: ${e.message}")
                withContext(Dispatchers.Main) { onComplete(false) }
            }
        }
    }

    fun claimNoShow(
        rideId: String,
        evidenceNote: String = "Passenger did not arrive within waiting grace period",
        onComplete: (Boolean) -> Unit = {}
    ) {
        if (rideId.isBlank()) {
            onComplete(false)
            return
        }
        val cleanNote = evidenceNote.trim().let {
            if (it.length >= 10) it else "Passenger did not arrive within waiting grace period"
        }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.claimNoShow(
                    rideId,
                    ClaimNoShowRequest(evidenceNote = cleanNote)
                )
                if (res.isSuccessful) {
                    DriverWebSocketClient.disconnectRideTracking()
                    clearSettlementState()
                } else {
                    Log.w(TAG, "claimNoShow failed with HTTP ${res.code()}: ${res.errorBody()?.string()}")
                }
                withContext(Dispatchers.Main) { onComplete(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "claimNoShow error: ${e.message}")
                withContext(Dispatchers.Main) { onComplete(false) }
            }
        }
    }

    fun collectCash(rideId: String, amountTendered: Double = 0.0, onComplete: (Boolean) -> Unit = {}) {
        if (rideId.isBlank()) {
            onComplete(false)
            return
        }
        scope.launch {
            try {
                val amountTenderedCents = rupeesToPaise(amountTendered)
                val res = DriverNetworkClient.apiService.collectCash(
                    CashCollectRequest(
                        rideId = rideId,
                        amountTenderedCents = amountTenderedCents
                    )
                )
                if (res.isSuccessful) {
                    clearSettlementState()
                    fetchEarningsSummary()
                } else {
                    Log.w(TAG, "collectCash failed with HTTP ${res.code()}: ${res.errorBody()?.string()}")
                }
                withContext(Dispatchers.Main) { onComplete(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "Exception calling collectCash: ${e.message}")
                withContext(Dispatchers.Main) { onComplete(false) }
            }
        }
    }

    fun onNewDispatchOfferReceived(offer: DispatchOfferDto) {
        _activeOffer.value = offer
    }

    fun onDispatchRefresh() {
        scope.launch {
            launch { fetchActiveOffers() }
            launch { fetchActiveRide() }
        }
    }

    fun handleRideCancelledByPassenger() {
        clearSettlementState()
        DriverWebSocketClient.disconnectRideTracking()
        scope.launch(Dispatchers.Main) {
            DriverDialogController.show(DriverPopupType.RIDER_CANCELLED)
        }
    }

    fun requestInstantWithdrawal(
        amountRupees: Double,
        payoutAccountId: String,
        idempotencyKey: String? = null,
        onResult: (Boolean) -> Unit = {}
    ) {
        val amountCents = rupeesToPaise(amountRupees)
        if (amountCents == null || amountCents <= 0L || payoutAccountId.isBlank()) {
            onResult(false)
            return
        }
        val resolvedKey = idempotencyKey?.takeIf { it.isNotBlank() } ?: "payout_${java.util.UUID.randomUUID()}"
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.requestInstantPayout(
                    PayoutRequestDto(
                        amountCents = amountCents,
                        payoutAccountId = payoutAccountId,
                        idempotencyKey = resolvedKey
                    )
                )
                if (res.isSuccessful) {
                    fetchEarningsSummary()
                    fetchPayoutHistory()
                    withContext(Dispatchers.Main) { onResult(true) }
                } else {
                    val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                    Log.w(TAG, "requestInstantPayout failed: $err")
                    withContext(Dispatchers.Main) { onResult(false) }
                }
            } catch (e: Exception) {
                Log.e(TAG, "requestInstantWithdrawal error: ${e.message}")
                withContext(Dispatchers.Main) { onResult(false) }
            }
        }
    }

    suspend fun reverseGeocodeLocation(lat: Double, lng: Double): String? {
        if (!DriverNetworkClient.isAuthenticated()) return null
        return try {
            val res = DriverNetworkClient.apiService.reverseGeocode(
                DriverReverseGeocodeRequest(latitude = lat, longitude = lng)
            )
            if (res.isSuccessful) {
                res.body()?.formattedAddress?.takeIf { it.isNotBlank() }
            } else {
                null
            }
        } catch (e: Exception) {
            Log.w(TAG, "reverseGeocodeLocation error: ${e.message}")
            null
        }
    }

    fun pingLocation(
        lat: Double,
        lng: Double,
        heading: Double = 0.0,
        speedMps: Double = 0.0,
        accuracyM: Double? = null,
        isMockLocation: Boolean = false,
        locationSource: String = "GPS"
    ) {
        if (!DriverNetworkClient.isAuthenticated()) return
        scope.launch {
            try {
                DriverNetworkClient.apiService.pingLocation(
                    DriverLocationPingRequest(
                        latitude = lat,
                        longitude = lng,
                        heading = heading,
                        speedMps = speedMps,
                        accuracyM = accuracyM,
                        isMockLocation = isMockLocation,
                        locationSource = locationSource
                    )
                )
            } catch (e: Exception) {
                Log.w(TAG, "pingLocation error: ${e.message}")
            }
        }
    }

    suspend fun fetchHeatMap(): Result<List<HeatMapClusterDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getHeatMap()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _heatMapClusters.value = body.clusters
                Result.success(body.clusters)
            } else {
                Result.failure(IllegalStateException("getHeatMap failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchRoadRestrictions(lat: Double? = null, lng: Double? = null): Result<List<RoadRestrictionDto>> {
        return try {
            val liveLoc = _driverLocation.value
            val hasValidLive = NativeLocationEvaluator.isValidCoordinate(liveLoc.latitude, liveLoc.longitude)
            val resolvedLat = lat?.takeIf { lng != null && NativeLocationEvaluator.isValidCoordinate(it, lng) }
                ?: if (hasValidLive) liveLoc.latitude else null
            val resolvedLng = lng?.takeIf { lat != null && NativeLocationEvaluator.isValidCoordinate(lat, it) }
                ?: if (hasValidLive) liveLoc.longitude else null
            val res = DriverNetworkClient.apiService.getRoadRestrictions(resolvedLat, resolvedLng)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _roadRestrictions.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getRoadRestrictions failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun clearRoadRestriction(restrictionId: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.clearRoadRestriction(
                restrictionId = restrictionId,
                body = RoadRestrictionClearReportRequest(notes = "Reported cleared by driver")
            )
            if (res.isSuccessful) {
                fetchRoadRestrictions()
                Result.success(true)
            } else {
                Result.failure(
                    IllegalStateException(
                        parseApiErrorMessage(res.errorBody()?.string(), "clearRoadRestriction failed: HTTP ${res.code()}")
                    )
                )
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun rerouteActiveRide(rideId: String, reason: String): Result<Boolean> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No active ride"))
        val desc = reason.trim().let {
            if (it.length >= 5) it else "Road closure detour reported: $it"
        }
        return try {
            val res = DriverNetworkClient.apiService.rerouteRide(
                rideId,
                RerouteRideRequest(category = "ROAD_CLOSURE", description = desc)
            )
            if (res.isSuccessful) Result.success(true)
            else Result.failure(
                IllegalStateException(
                    parseApiErrorMessage(res.errorBody()?.string(), "rerouteRide failed: HTTP ${res.code()}")
                )
            )
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun startTripWaiting(rideId: String, onDone: (Boolean) -> Unit = {}) {
        if (rideId.isBlank()) {
            onDone(false)
            return
        }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.startWaiting(rideId)
                withContext(Dispatchers.Main) { onDone(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "startWaiting error: ${e.message}")
                withContext(Dispatchers.Main) { onDone(false) }
            }
        }
    }

    fun stopTripWaiting(rideId: String, onDone: (Boolean) -> Unit = {}) {
        if (rideId.isBlank()) {
            onDone(false)
            return
        }
        scope.launch {
            try {
                val res = DriverNetworkClient.apiService.stopWaiting(rideId)
                withContext(Dispatchers.Main) { onDone(res.isSuccessful) }
            } catch (e: Exception) {
                Log.e(TAG, "stopWaiting error: ${e.message}")
                withContext(Dispatchers.Main) { onDone(false) }
            }
        }
    }

    suspend fun addPayoutBankAccount(accountNo: String, ifsc: String, holderName: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.addPayoutAccount(
                AddPayoutAccountRequest(
                    accountType = "BANK_ACCOUNT",
                    accountNumber = accountNo.trim(),
                    ifscCode = ifsc.trim().uppercase(),
                    routingNumber = ifsc.trim().uppercase(),
                    beneficiaryName = holderName.trim(),
                    accountHolderName = holderName.trim()
                )
            )
            if (res.isSuccessful) {
                fetchPayoutAccounts()
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun addPayoutUpiAccount(upiVpa: String, holderName: String): Result<Boolean> {
        val cleanVpa = upiVpa.trim()
        val cleanHolder = holderName.trim()
        if (cleanVpa.isBlank() || cleanHolder.isBlank()) {
            return Result.failure(IllegalArgumentException("UPI ID and beneficiary name are required."))
        }
        return try {
            val res = DriverNetworkClient.apiService.addPayoutAccount(
                AddPayoutAccountRequest(
                    accountType = "UPI",
                    upiVpa = cleanVpa,
                    beneficiaryName = cleanHolder,
                    accountHolderName = cleanHolder
                )
            )
            if (res.isSuccessful) {
                fetchPayoutAccounts()
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun reportRouteDeviation(
        rideId: String,
        lat: Double,
        lng: Double,
        reason: String? = null,
        comments: String? = null
    ): Result<Boolean> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No active ride"))
        return try {
            val res = DriverNetworkClient.apiService.reportRouteAnomaly(
                RouteAnomalyRequest(
                    rideId = rideId,
                    currentLat = lat,
                    currentLng = lng,
                    deviationReason = reason,
                    comments = comments
                )
            )
            if (res.isSuccessful) Result.success(true)
            else Result.failure(IllegalStateException("reportRouteAnomaly failed: HTTP ${res.code()}"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitRideToll(
        rideId: String,
        amountRupees: Double,
        tollName: String,
        lat: Double? = null,
        lng: Double? = null
    ): Result<Map<String, Any>> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No active ride"))
        if (amountRupees <= 0.0) return Result.failure(IllegalArgumentException("Toll amount must be greater than zero"))
        return try {
            val req = SubmitTollRequest(
                tollAmountRupees = amountRupees,
                tollName = tollName,
                latitude = lat,
                longitude = lng
            )
            val res = DriverNetworkClient.apiService.submitRideToll(rideId, req)
            if (res.isSuccessful && res.body() != null) {
                Result.success(res.body()!!)
            } else {
                Result.failure(IllegalStateException("Submit toll failed: HTTP ${res.code()} ${res.message()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun generateDynamicUpi(rideId: String, amountRupees: Double): Result<String> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No active ride"))
        return try {
            val res = DriverNetworkClient.apiService.generateUpiCheckout(
                GenerateUpiRequest(rideId = rideId, amountCents = (amountRupees * 100).toInt())
            )
            val body = res.body()
            val url = (
                body?.get("upi_intent_uri")
                    ?: body?.get("upi_intent_url")
                    ?: body?.get("qr_payload")
                    ?: body?.get("qr_code_payload")
            ) as? String
            if (res.isSuccessful && !url.isNullOrBlank()) Result.success(url)
            else Result.failure(IllegalStateException("generateDynamicUpi failed: HTTP ${res.code()}"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun verifyRideUpiPaymentStatus(rideId: String): Result<RidePaymentStatusDto> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No active ride"))
        return try {
            val res = DriverNetworkClient.apiService.getRidePaymentStatus(rideId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Payment status check failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun reportFoundItem(rideId: String, category: String, notes: String): Result<Boolean> {
        return try {
            val cleanRide = rideId.trim()
            val req = SafetyIncidentRequest(
                rideId = if (cleanRide.isNotBlank() && cleanRide != "general" && cleanRide.length > 10) cleanRide else null,
                category = "FOUND_LOST_ITEM",
                severity = "LOW",
                description = "Found item in cab ($category): $notes"
            )
            val res = DriverNetworkClient.apiService.submitDriverSafetyIncident(req)
            if (res.isSuccessful) {
                fetchDriverIncidents()
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Log.w(TAG, "reportFoundItem failed: HTTP ${res.code()} - $err")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun startOrGetDraftInspection(vehicleId: String? = null): Result<InspectionDraftDto> {
        return try {
            val targetVehicleId = vehicleId?.ifBlank { null } ?: _assignedVehicle.value?.vehicleId?.ifBlank { null }
            val res = DriverNetworkClient.apiService.startVehicleInspection(StartInspectionRequest(vehicleId = targetVehicleId))
            val body = res.body()
            if (res.isSuccessful && body != null && body.activeInspectionId.isNotBlank()) {
                Result.success(body)
            } else if (res.isSuccessful && body != null) {
                Log.e(TAG, "startOrGetDraftInspection returned HTTP ${res.code()} without an inspection ID")
                Result.failure(IllegalStateException("The server did not return an inspection session ID. Refresh the assigned vehicle and try again."))
            } else {
                val err = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Unable to start vehicle inspection (HTTP ${res.code()})."
                )
                Log.w(TAG, "startOrGetDraftInspection failed: HTTP ${res.code()}: $err")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "startOrGetDraftInspection request failed: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun fetchCurrentInspection(): Result<InspectionDraftDto> {
        return try {
            val res = DriverNetworkClient.apiService.getCurrentVehicleInspection()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun uploadInspectionPhoto(
        inspectionId: String,
        category: String,
        imageBytes: ByteArray,
        filename: String = "inspection_photo.jpg"
    ): Result<InspectionPhotoUploadResponseDto> {
        return try {
            val mediaType = "image/jpeg".toMediaTypeOrNull()
            val requestFile = imageBytes.toRequestBody(mediaType)
            val filePart = MultipartBody.Part.createFormData("file", filename, requestFile)
            val catBody = category.toRequestBody("text/plain".toMediaTypeOrNull())

            val res = DriverNetworkClient.apiService.uploadVehicleInspectionPhoto(
                inspectionId = inspectionId,
                category = catBody,
                file = filePart
            )
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val err = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Inspection photo upload failed (HTTP ${res.code()})."
                )
                Log.w(TAG, "uploadInspectionPhoto failed: HTTP ${res.code()}: $err")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "uploadInspectionPhoto request failed: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun submitFullVehicleInspection(
        inspectionId: String,
        odometerKm: Double,
        checklist: Map<String, Any>,
        remarks: String? = null
    ): Result<Map<String, Any>> {
        return try {
            val res = DriverNetworkClient.apiService.submitFullVehicleInspection(
                inspectionId = inspectionId,
                body = SubmitInspectionRequest(
                    odometerReading = odometerKm,
                    checklistResults = checklist,
                    driverRemarks = remarks
                )
            )
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val err = parseApiErrorMessage(
                    res.errorBody()?.string(),
                    "Vehicle inspection submission failed (HTTP ${res.code()})."
                )
                Log.w(TAG, "submitFullVehicleInspection failed: HTTP ${res.code()}: $err")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "submitFullVehicleInspection request failed: ${e.message}", e)
            Result.failure(e)
        }
    }

    suspend fun submitVehicleInspectionCheck(
        vehicleId: String,
        tyrePressureOk: Boolean,
        lightsOk: Boolean,
        brakeOk: Boolean,
        notes: String? = null
    ): Result<Boolean> {
        val targetVehicleId = vehicleId.ifBlank {
            _assignedVehicle.value?.vehicleId ?: _profile.value.assignedVehiclePlate
        }
        return try {
            val res = DriverNetworkClient.apiService.submitPreShiftInspection(
                PreShiftInspectionRequest(
                    vehicleId = targetVehicleId.ifBlank { null },
                    tyrePressureOk = tyrePressureOk,
                    lightsOk = lightsOk,
                    brakeBuzzerOk = brakeOk,
                    notes = notes ?: "Pre-shift inspection signed off"
                )
            )
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchLatestPreShiftInspection(): Result<Map<String, Any>> {
        return try {
            val res = DriverNetworkClient.apiService.getLatestPreShiftInspection()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getLatestPreShiftInspection failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun updateAudioShieldConsent(rideId: String, consented: Boolean): Result<Boolean> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("Active ride required for Audio Shield"))
        return try {
            val res = DriverNetworkClient.apiService.updateRecordingConsent(
                RecordingConsentRequest(rideId = rideId, role = "DRIVER", consented = consented)
            )
            if (res.isSuccessful) Result.success(true)
            else Result.failure(IllegalStateException("Recording consent failed: HTTP ${res.code()}"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun triggerEmergencySos(rideId: String, notes: String = "Pilot triggered SOS 112"): Result<String> {
        return try {
            if (rideId.isNotBlank()) {
                val res = DriverNetworkClient.apiService.triggerDriverEmergencyAlert(
                    EmergencyAlertRequest(rideId = rideId, notes = notes)
                )
                if (res.isSuccessful) {
                    val body = res.body()
                    val msg = body?.get("message") as? String ?: "Emergency SOS alert recorded!"
                    return Result.success(msg)
                }
            }
            val liveLoc = _driverLocation.value
            val ride = _activeRide.value
            val resolvedRideId = rideId.ifBlank { ride?.id?.ifBlank { null } ?: "" }.ifBlank { null }
            val pingCoords = when {
                NativeLocationEvaluator.isValidCoordinate(liveLoc.latitude, liveLoc.longitude) ->
                    liveLoc.latitude to liveLoc.longitude
                ride?.pickupLatitude != null && ride.pickupLongitude != null &&
                    NativeLocationEvaluator.isValidCoordinate(ride.pickupLatitude, ride.pickupLongitude) ->
                    ride.pickupLatitude to ride.pickupLongitude
                else -> null
            }
            if (pingCoords == null) {
                return Result.failure(IllegalStateException("Live GPS location unavailable; cannot dispatch coordinate SOS ping"))
            }
            val pingRes = DriverNetworkClient.apiService.sendEmergencyPing(
                EmergencyPingRequest(
                    alertId = null,
                    latitude = pingCoords.first,
                    longitude = pingCoords.second,
                    rideId = resolvedRideId,
                    speedKmh = liveLoc.speedKmh.takeIf { it.isFinite() && it >= 0.0 },
                    accuracyMeters = liveLoc.accuracyMeters.toDouble().takeIf { it.isFinite() && it > 0.0 },
                    note = notes
                )
            )
            if (pingRes.isSuccessful) Result.success("Emergency SOS ping dispatched!")
            else Result.failure(
                IllegalStateException(
                    parseApiErrorMessage(pingRes.errorBody()?.string(), "SOS failed: HTTP ${pingRes.code()}")
                )
            )
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverIncidents(): Result<List<DriverIncidentDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getDriverIncidents()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _driverIncidents.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getDriverIncidents failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitDriverIncident(
        rideId: String?,
        category: String,
        description: String,
        severity: String = "MEDIUM"
    ): Result<String> {
        return try {
            val cleanRide = rideId?.trim()
            val validRideId = if (!cleanRide.isNullOrBlank() && cleanRide != "general" && cleanRide.length > 10) cleanRide else null
            val res = DriverNetworkClient.apiService.submitDriverSafetyIncident(
                SafetyIncidentRequest(
                    rideId = validRideId,
                    category = category,
                    severity = severity,
                    description = description.trim()
                )
            )
            if (res.isSuccessful) {
                val ticket = res.body()?.get("ticket_number") as? String ?: "Submitted"
                fetchDriverIncidents()
                Result.success(ticket)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchEmergencyContacts(): Result<List<EmergencyContactDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getEmergencyContacts()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _emergencyContacts.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getEmergencyContacts failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun addEmergencyContact(name: String, relation: String, phone: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.addEmergencyContact(
                EmergencyContactCreateRequest(
                    name = name.trim(),
                    relationship = relation.trim().ifBlank { "Family" },
                    phoneNumber = phone.trim()
                )
            )
            if (res.isSuccessful) {
                fetchEmergencyContacts()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("addEmergencyContact failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun deleteEmergencyContact(contactId: String): Result<Boolean> {
        if (contactId.isBlank()) {
            return Result.failure(IllegalArgumentException("Contact ID cannot be blank"))
        }
        return try {
            val res = DriverNetworkClient.apiService.deleteEmergencyContact(contactId)
            if (res.isSuccessful) {
                _emergencyContacts.value = _emergencyContacts.value.filter { it.id != contactId }
                fetchEmergencyContacts()
                Result.success(true)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Log.w(TAG, "deleteEmergencyContact failed: HTTP ${res.code()} - $err")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Log.e(TAG, "Exception calling deleteEmergencyContact: ${e.message}")
            Result.failure(e)
        }
    }

    suspend fun fetchSharedTripForRide(rideId: String): Result<SharedPoolTripDto?> {
        if (rideId.isBlank()) {
            _sharedPoolTrip.value = null
            return Result.success(null)
        }
        return try {
            val res = DriverNetworkClient.apiService.getSharedTripForRide(rideId)
            if (res.isSuccessful) {
                val body = res.body()
                _sharedPoolTrip.value = body
                Result.success(body)
            } else {
                _sharedPoolTrip.value = null
                Result.failure(IllegalStateException("getSharedTripForRide failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun updatePoolOccupancy(bookingId: String, rideId: String, eventType: String): Result<Boolean> {
        if (bookingId.isBlank()) return Result.failure(IllegalArgumentException("Missing booking ID"))
        return try {
            val res = DriverNetworkClient.apiService.updatePoolOccupancy(
                bookingId = bookingId,
                body = mapOf("event_type" to eventType.trim().uppercase())
            )
            if (res.isSuccessful) {
                if (rideId.isNotBlank()) fetchSharedTripForRide(rideId)
                Result.success(true)
            } else {
                val err = parseApiErrorMessage(res.errorBody()?.string(), "Occupancy update failed: HTTP ${res.code()}")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchRideStops(rideId: String): Result<List<RideStopDto>> {
        if (rideId.isBlank()) return Result.success(emptyList())
        return try {
            val res = DriverNetworkClient.apiService.getRideStops(rideId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _rideStops.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getRideStops failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun markRideStopArrived(rideId: String, stopId: String): Result<Boolean> {
        if (rideId.isBlank() || stopId.isBlank()) return Result.failure(IllegalStateException("Missing ride or stop ID"))
        return try {
            val res = DriverNetworkClient.apiService.arriveAtRideStop(rideId, stopId)
            if (res.isSuccessful) {
                fetchRideStops(rideId)
                fetchSharedTripForRide(rideId)
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("arriveAtRideStop failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun sendCoPassengerBroadcast(tripId: String?, rideId: String, message: String): Result<Boolean> {
        val text = message.trim()
        if (text.isBlank()) return Result.failure(IllegalStateException("Message cannot be empty"))
        return try {
            if (!tripId.isNullOrBlank()) {
                val res = DriverNetworkClient.apiService.sendPoolMessage(tripId, ChatMessagePayloadRequest(message = text, messageText = text))
                if (res.isSuccessful) return Result.success(true)
            }
            if (rideId.isNotBlank()) {
                val res = DriverNetworkClient.apiService.sendRideChatMessage(rideId, ChatMessagePayloadRequest(message = text, messageText = text))
                if (res.isSuccessful) return Result.success(true)
                return Result.failure(IllegalStateException("sendRideChatMessage failed: HTTP ${res.code()}"))
            }
            Result.failure(IllegalStateException("No active shared trip or ride found"))
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchTrainingCurriculum(): Result<List<TrainingModuleDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getTrainingCurriculum()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _trainingModules.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getTrainingCurriculum failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverTickets(): Result<List<DriverTicketDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getDriverTickets()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _driverTickets.value = body.filter { it.legacy }
                Result.success(_driverTickets.value)
            } else {
                Result.failure(IllegalStateException("getDriverTickets failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun createDriverTicket(subject: String, message: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.createDriverTicket(
                CreateDriverTicketRequest(subject = subject.trim(), message = message.trim())
            )
            if (res.isSuccessful) {
                fetchDriverTickets()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("createDriverTicket failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchSupportTickets(): Result<List<DriverSupportTicketDto>> {
        return try {
            val response = DriverNetworkClient.apiService.getSupportTickets()
            val body = response.body()
            if (response.isSuccessful && body != null) {
                _supportTickets.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Support inbox unavailable: HTTP " + response.code()))
            }
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun createSupportTicket(subject: String, category: String, description: String): Result<String> {
        return try {
            val response = DriverNetworkClient.apiService.createSupportTicket(
                mapOf(
                    "subject" to subject.trim(),
                    "category" to category.trim().uppercase(),
                    "description" to description.trim(),
                    "priority" to "MEDIUM"
                )
            )
            val body = response.body()
            val duplicate = body?.get("status")?.toString() == "DUPLICATE_WARNING"
            val ticketId = if (duplicate) body?.get("existing_ticket_id")?.toString().orEmpty()
                else body?.get("ticket_id")?.toString().orEmpty()
            if (response.isSuccessful && ticketId.isNotBlank()) {
                fetchSupportTickets()
                Result.success(ticketId)
            } else {
                Result.failure(IllegalStateException(body?.get("message")?.toString() ?: "Support ticket creation failed: HTTP " + response.code()))
            }
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun fetchSupportTicketMessages(ticketId: String): Result<List<Map<String, Any>>> {
        return try {
            val response = DriverNetworkClient.apiService.getSupportTicketMessages(ticketId)
            val body = response.body()
            if (response.isSuccessful && body != null) Result.success(body)
            else Result.failure(IllegalStateException("Could not load support messages: HTTP " + response.code()))
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun sendSupportTicketMessage(ticketId: String, message: String): Result<Boolean> {
        val clean = message.trim()
        if (clean.isBlank()) return Result.failure(IllegalArgumentException("Message cannot be empty."))
        return try {
            val response = DriverNetworkClient.apiService.sendSupportTicketMessage(ticketId, mapOf("message_text" to clean))
            if (response.isSuccessful) Result.success(true)
            else Result.failure(IllegalStateException("Support reply failed: HTTP " + response.code()))
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun fetchRideChatMessages(rideId: String): Result<List<Map<String, Any>>> {
        return try {
            val response = DriverNetworkClient.apiService.getRideChatMessages(rideId)
            val body = response.body()
            if (response.isSuccessful && body != null) Result.success(body)
            else Result.failure(IllegalStateException("Ride chat unavailable: HTTP " + response.code()))
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun sendRideChatMessage(rideId: String, message: String): Result<Boolean> {
        val clean = message.trim()
        if (clean.isBlank()) return Result.failure(IllegalArgumentException("Message cannot be empty."))
        return try {
            val response = DriverNetworkClient.apiService.sendRideChatMessage(
                rideId, ChatMessagePayloadRequest(message = clean, messageText = clean)
            )
            if (response.isSuccessful) Result.success(true)
            else Result.failure(IllegalStateException("Ride chat send failed: HTTP " + response.code()))
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun fetchDriverServiceAreaRequests(): Result<List<DriverServiceAreaRequestDto>> {
        return try {
            val response = DriverNetworkClient.apiService.getDriverServiceAreaRequests()
            val body = response.body()
            if (response.isSuccessful && body != null) {
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("Could not load service-area requests: HTTP ${response.code()}"))
            }
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun submitDriverServiceAreaRequest(
        stateName: String,
        districtName: String,
        localityName: String,
        postalCode: String?,
        latitude: Double,
        longitude: Double
    ): Result<DriverServiceAreaRequestSubmitResponse> {
        return try {
            val response = DriverNetworkClient.apiService.submitDriverServiceAreaRequest(
                CreateDriverServiceAreaRequest(
                    stateName = stateName.trim(),
                    districtName = districtName.trim(),
                    localityName = localityName.trim(),
                    postalCode = postalCode?.trim()?.takeIf { it.isNotEmpty() },
                    latitude = latitude,
                    longitude = longitude
                )
            )
            val body = response.body()
            if (response.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val detail = response.errorBody()?.string()?.take(240)
                Result.failure(IllegalStateException(detail ?: "Locality request failed: HTTP ${response.code()}"))
            }
        } catch (error: Exception) {
            Result.failure(error)
        }
    }

    suspend fun fetchNotifications(): Result<List<NotificationItemDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getNotificationsInbox(unreadOnly = false, limit = 30)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _notifications.value = body.items
                _unreadNotificationCount.value = body.unreadCount
                Result.success(body.items)
            } else {
                Result.failure(IllegalStateException("getNotifications failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun markNotificationAsRead(notificationId: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.markNotificationRead(notificationId)
            if (res.isSuccessful) {
                fetchNotifications()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("markNotificationRead failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun fetchPayoutHistory() {
        scope.launch {
            _payoutHistoryLoading.value = true
            _payoutHistoryError.value = null
            try {
                val res = DriverNetworkClient.apiService.getPayoutHistory()
                val body = res.body()
                if (res.isSuccessful && body != null) {
                    _payoutHistory.value = body
                } else {
                    _payoutHistoryError.value = "Payout history could not be loaded (HTTP ${res.code()})."
                    Log.w(TAG, "fetchPayoutHistory failed: HTTP ${res.code()}")
                }
            } catch (e: Exception) {
                _payoutHistoryError.value = "Network error while loading payout history. Please retry."
                Log.e(TAG, "fetchPayoutHistory error: ${e.message}")
            } finally {
                _payoutHistoryLoading.value = false
            }
        }
    }

    suspend fun fetchPayoutAccounts(): Result<List<PayoutAccountDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getPayoutAccounts()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _payoutAccounts.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getPayoutAccounts failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun setPrimaryPayoutAccount(accountId: String): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.setPrimaryPayoutAccount(accountId)
            if (res.isSuccessful) {
                fetchPayoutAccounts()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("setPrimaryPayoutAccount failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchWeeklyGoal(): Result<WeeklyGoalDto> {
        return try {
            val res = DriverNetworkClient.apiService.getWeeklyGoal()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _weeklyGoal.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getWeeklyGoal failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchIncentiveMilestones(): Result<List<IncentiveMilestoneDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getIncentiveOverview()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _incentiveMilestones.value = body.milestones
                Result.success(body.milestones)
            } else {
                Result.failure(IllegalStateException("getIncentiveOverview failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchRideBreakdown(rideId: String): Result<RideBreakdownDto> {
        if (rideId.isBlank()) return Result.failure(IllegalStateException("No ride ID"))
        return try {
            val res = DriverNetworkClient.apiService.getRideBreakdown(rideId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _rideBreakdown.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getRideBreakdown failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchAutoAcceptStatus(): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.getAutoAcceptStatus()
            if (!res.isSuccessful) {
                Result.failure(IllegalStateException("getAutoAcceptStatus failed: HTTP ${res.code()}"))
            } else {
                val enabled = res.body()?.autoAcceptEnabled
                if (enabled != null) {
                    Result.success(enabled)
                } else {
                    Result.failure(IllegalStateException("Auto-accept status response was missing auto_accept_enabled."))
                }
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun updateAutoAccept(enabled: Boolean, maxDistanceKm: Double = 5.0): Result<Boolean> =
        withContext(NonCancellable) {
            try {
                val res = DriverNetworkClient.apiService.setAutoAccept(
                    AutoAcceptRequest(enabled = enabled, maxDistanceKm = maxDistanceKm)
                )
                if (res.isSuccessful) Result.success(true)
                else Result.failure(IllegalStateException("setAutoAccept failed: HTTP ${res.code()}"))
            } catch (e: Exception) {
                Result.failure(e)
            }
        }

    suspend fun updateDriverProfile(fullName: String, email: String? = null, phoneNumber: String? = null): Result<Boolean> {
        return try {
            val res = DriverNetworkClient.apiService.updateDriverProfile(
                DriverProfileUpdateRequest(
                    fullName = fullName.trim().takeIf { it.isNotBlank() },
                    email = email?.trim()?.takeIf { it.isNotBlank() },
                    phoneNumber = phoneNumber?.trim()?.takeIf { it.isNotBlank() }
                )
            )
            if (res.isSuccessful) {
                fetchDriverProfile()
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("updateDriverProfile failed: HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchDriverPreferences(): Result<DriverPreferencesState> {
        return try {
            val res = DriverNetworkClient.apiService.getDriverPreferences()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                val rawNav = (body["navigation_provider"] as? String)?.trim().orEmpty()
                val safeNav = when {
                    rawNav.isBlank() || rawNav.equals("GOOGLE_MAPS", ignoreCase = true) -> "MAPBOX"
                    else -> rawNav.uppercase()
                }
                val prefs = DriverPreferencesState(
                    autoAcceptPool = (body["auto_accept_pool"] as? Boolean) ?: true,
                    highSurgeAlerts = (body["high_surge_alerts"] as? Boolean) ?: true,
                    voiceNavigation = (body["voice_guidance_enabled"] as? Boolean)
                        ?: (body["voice_navigation"] as? Boolean) ?: true,
                    preferredCorridor = (body["preferred_corridor"] as? String) ?: "Anand Vihar / CP",
                    navigationProvider = safeNav
                )
                _driverPreferences.value = prefs
                Result.success(prefs)
            } else {
                Result.failure(IllegalStateException("getDriverPreferences HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun updateDriverPreferences(
        autoAcceptPool: Boolean? = null,
        highSurgeAlerts: Boolean? = null,
        voiceNavigation: Boolean? = null,
        preferredCorridor: String? = null,
        navigationProvider: String? = null
    ): Result<Boolean> {
        return try {
            val current = _driverPreferences.value
            val sanitizedNav = navigationProvider?.trim()?.let { requested ->
                if (requested.isBlank() || requested.equals("GOOGLE_MAPS", ignoreCase = true)) "MAPBOX"
                else requested.uppercase()
            }
            val updated = current.copy(
                autoAcceptPool = autoAcceptPool ?: current.autoAcceptPool,
                highSurgeAlerts = highSurgeAlerts ?: current.highSurgeAlerts,
                voiceNavigation = voiceNavigation ?: current.voiceNavigation,
                preferredCorridor = preferredCorridor ?: current.preferredCorridor,
                navigationProvider = sanitizedNav ?: current.navigationProvider
            )
            _driverPreferences.value = updated

            val req = DriverPreferencesRequest(
                autoAcceptPool = autoAcceptPool,
                autoAcceptShuttle = autoAcceptPool,
                highDemandSurgeAlerts = highSurgeAlerts,
                highSurgeAlerts = highSurgeAlerts,
                voiceGuidanceEnabled = voiceNavigation,
                voiceNavigation = voiceNavigation,
                preferredCorridor = preferredCorridor,
                navigationProvider = sanitizedNav
            )

            val res = DriverNetworkClient.apiService.updateDriverPreferences(req)
            if (res.isSuccessful) {
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("updateDriverPreferences HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchFinancialSupportRequests(): Result<List<FinancialSupportDto>> {
        return try {
            val res = DriverNetworkClient.apiService.getFinancialSupportRequests()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _financialSupportRequests.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getFinancialSupportRequests HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun submitFinancialSupportRequest(
        supportType: String,
        amountRupees: Double,
        reason: String,
        repaymentTermsWeeks: Int = 4
    ): Result<Map<String, Any>> = withContext(Dispatchers.IO) {
        return@withContext try {
            val req = SubmitFinancialSupportRequest(
                supportType = supportType,
                amountRupees = amountRupees,
                reason = reason,
                repaymentTermsWeeks = repaymentTermsWeeks
            )
            val res = DriverNetworkClient.apiService.submitFinancialSupportRequest(req)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                fetchFinancialSupportRequests()
                Result.success(body)
            } else {
                val rawErr = res.errorBody()?.string()
                val err = parseApiErrorMessage(rawErr, "Failed to submit welfare request (HTTP ${res.code()})")
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchSafetyOverviewAndRatings(): Result<Map<String, Any>> {
        return try {
            val res = DriverNetworkClient.apiService.getSafetyOverview()
            val body = res.body()
            if (res.isSuccessful && body != null) {
                @Suppress("UNCHECKED_CAST")
                val ratingsRaw = body["ratings"] as? List<Map<String, Any>> ?: emptyList()
                @Suppress("UNCHECKED_CAST")
                val appealsRaw = body["rating_appeals"] as? List<Map<String, Any>> ?: emptyList()
                _ratingAppeals.value = appealsRaw

                val parsedRatings = ratingsRaw.map { r ->
                    DriverRatingItemDto(
                        id = r["id"] as? String ?: "",
                        rating = (r["rating"] as? Number)?.toFloat() ?: 5f,
                        cleanliness = (r["cleanliness"] as? Number)?.toFloat(),
                        comfort = (r["comfort"] as? Number)?.toFloat(),
                        tags = r["tags"] as? String,
                        feedback = r["feedback"] as? String,
                        createdAt = r["created_at"] as? String
                    )
                }
                _driverRatings.value = parsedRatings
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("getSafetyOverview HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun appealDriverRating(ratingId: String, reason: String): Result<Map<String, Any>> {
        return try {
            val req = RatingAppealRequest(reason = reason)
            val res = DriverNetworkClient.apiService.appealDriverRating(ratingId, req)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                fetchSafetyOverviewAndRatings()
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun recordAudioConsent(
        rideId: String,
        granted: Boolean,
        consentText: String = "Driver voluntarily provides in-cabin safety audio recording consent under DPDP Act 2023."
    ): Result<AudioConsentResponse> {
        return try {
            val req = AudioConsentRequest(
                consented = granted,
                role = "DRIVER"
            )
            val res = DriverNetworkClient.apiService.recordAudioConsent(rideId, req)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                fetchAudioConsentStatus(rideId)
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun withdrawAudioConsent(rideId: String, reason: String = "Revoked by pilot"): Result<Boolean> {
        return try {
            val req = AudioConsentWithdrawRequest(reason = reason)
            val res = DriverNetworkClient.apiService.withdrawAudioConsent(rideId, req)
            if (res.isSuccessful) {
                fetchAudioConsentStatus(rideId)
                Result.success(true)
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun fetchAudioConsentStatus(rideId: String): Result<AudioRecordingStatusResponse> {
        return try {
            val res = DriverNetworkClient.apiService.getAudioConsentStatus(rideId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                _audioRecordingStatus.value = body
                Result.success(body)
            } else {
                Result.failure(IllegalStateException("HTTP ${res.code()}"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun authorizeAudioRecording(rideId: String): Result<Map<String, Any>> {
        return try {
            val res = DriverNetworkClient.apiService.authorizeAudioRecording(rideId)
            val body = res.body()
            if (res.isSuccessful && body != null) {
                fetchAudioConsentStatus(rideId)
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(err))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun checkGiftCardBalance(code: String, pin: String? = null): Result<DriverGiftCardBalanceResponse> {
        return try {
            val res = DriverNetworkClient.apiService.checkGiftCardBalance(
                DriverGiftCardBalanceRequest(code = code.trim().uppercase(), pin = pin?.trim()?.takeIf { it.isNotBlank() })
            )
            val body = res.body()
            if (res.isSuccessful && body != null) {
                Result.success(body)
            } else {
                val err = res.errorBody()?.string() ?: "HTTP ${res.code()}"
                Result.failure(IllegalStateException(parseApiErrorMessage(err, "Invalid or expired gift card code")))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }
}

data class DriverPreferencesState(
    val autoAcceptPool: Boolean = true,
    val highSurgeAlerts: Boolean = true,
    val voiceNavigation: Boolean = true,
    val preferredCorridor: String = "Anand Vihar / CP",
    val navigationProvider: String = "MAPBOX"
)