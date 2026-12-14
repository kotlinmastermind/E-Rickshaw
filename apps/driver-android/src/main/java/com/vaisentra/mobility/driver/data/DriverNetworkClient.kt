package com.vaisentra.mobility.driver.data

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import androidx.core.content.edit
import com.vaisentra.mobility.driver.BuildConfig
import com.vaisentra.mobility.driver.R
import okhttp3.Cache
import okhttp3.ConnectionPool
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.logging.HttpLoggingInterceptor
import org.json.JSONObject
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.io.File
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal fun isTerminalTokenRefreshStatus(statusCode: Int): Boolean = statusCode in setOf(400, 401, 403)

object DriverNetworkClient {
    private enum class TokenRefreshResult { SUCCESS, INVALID_SESSION, RETRYABLE_FAILURE }



    private const val TAG = "DriverNetworkClient"
    private const val PREF_NAME = "drivergo_secure_prefs"
    private const val KEY_TOKEN = "driver_access_token"
    private const val KEY_REFRESH_TOKEN = "driver_refresh_token"
    private const val KEY_PROFILE_PHOTO = "driver_profile_photo_uri"
    private const val KEY_CUSTOM_BASE_URL = "driver_custom_base_url"
    private const val KEY_PENDING_OTP_PHONE = "driver_pending_otp_phone"
    private const val KEY_PENDING_OTP_COOLDOWN_UNTIL_MS = "driver_pending_otp_cooldown_until_ms"
    private const val KEYSTORE_PROVIDER = "AndroidKeyStore"
    private const val KEY_ALIAS = "drivergo_token_aes_key"
    private const val ENCRYPTED_PREFIX = "v1:"
    private const val GCM_IV_LENGTH = 12
    private const val GCM_TAG_BITS = 128

    const val CLOUD_RENDER_URL = "https://e-rickshaw-z32z.onrender.com/"
    val DEFAULT_RENDER_URL: String = BuildConfig.API_BASE_URL
    const val LOCAL_EMULATOR_URL = "http://10.0.2.2:8000/"

    internal fun normalizeBaseUrl(rawUrl: String): String {
        val trimmed = rawUrl.trim()
        return if (trimmed.endsWith("/")) trimmed else "$trimmed/"
    }

    internal fun resolveStartupBaseUrl(configuredUrl: String): String {
        return normalizeBaseUrl(configuredUrl)
    }

    internal fun canSwitchServer(isDebug: Boolean, flavor: String): Boolean {
        return isDebug && flavor.equals("dev", ignoreCase = true)
    }

    private val initialized = AtomicBoolean(false)
    private val initLock = Any()
    @Volatile
    private var appContext: Context? = null
    private var sharedPrefs: SharedPreferences? = null
    @Volatile private var pendingOtpPhone: String? = null
    @Volatile private var pendingOtpCooldownUntilMs: Long = 0L
    @Volatile var mapboxPublicToken: String = ""
    var onAuthExpired: (() -> Unit)? = null

    fun isInitialized(): Boolean = initialized.get()

    fun init(context: Context) {
        if (initialized.get()) return
        synchronized(initLock) {
            if (initialized.get()) return
            val appCtx = context.applicationContext
            appContext = appCtx
            sharedPrefs = appCtx.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)
            val resourceToken = try {
                appCtx.getString(R.string.mapbox_access_token).trim()
            } catch (_: Exception) {
                ""
            }
            val buildToken = try {
                BuildConfig.MAPBOX_PUBLIC_TOKEN.trim()
            } catch (_: Exception) {
                ""
            }
            val candidateToken = resourceToken.ifEmpty { buildToken }
            mapboxPublicToken = DriverMapboxTokenAndErrorEvaluator.sanitizePublicToken(candidateToken)
            // Clear any legacy persisted custom base URL so physical-device Dev builds
            // never silently revert to an emulator URL across launches or upgrades.
            sharedPrefs?.edit { remove(KEY_CUSTOM_BASE_URL) }
            baseUrl = resolveStartupBaseUrl(BuildConfig.API_BASE_URL)
            authToken = readProtectedPref(KEY_TOKEN)
            refreshToken = readProtectedPref(KEY_REFRESH_TOKEN)
            pendingOtpPhone = readProtectedPref(KEY_PENDING_OTP_PHONE) ?: pendingOtpPhone
            pendingOtpCooldownUntilMs = sharedPrefs?.getLong(
                KEY_PENDING_OTP_COOLDOWN_UNTIL_MS,
                pendingOtpCooldownUntilMs
            ) ?: pendingOtpCooldownUntilMs

            // Validate access token expiry on startup
            if (authToken != null && isTokenExpired(authToken)) {
                Log.w(TAG, "Stored access token is expired on startup.")
                val refresh = refreshToken
                if (refresh != null && !isTokenExpired(refresh)) {
                    Log.i(TAG, "Valid refresh token found; will auto-rotate on next request.")
                } else {
                    Log.w(TAG, "Refresh token is also missing or expired; clearing cached credentials.")
                    clearAuthToken()
                }
            }
            initialized.set(true)
        }
    }

    @Volatile
    var baseUrl: String = normalizeBaseUrl(BuildConfig.API_BASE_URL)
        set(value) {
            val normalized = normalizeBaseUrl(value)
            if (field != normalized) {
                field = normalized
                synchronized(this) {
                    cachedBaseUrl = null
                    cachedApiService = null
                }
            }
        }

    fun switchServer(url: String): Boolean {
        if (!canSwitchServer(BuildConfig.DEBUG, BuildConfig.FLAVOR)) {
            try { Log.w(TAG, "Ignoring switchServer outside devDebug build.") } catch (_: Throwable) {}
            return false
        }
        val clean = url.trim()
        if (!clean.startsWith("https://") && !clean.startsWith("http://")) {
            try { Log.w(TAG, "Ignoring invalid server URL scheme: $clean") } catch (_: Throwable) {}
            return false
        }
        baseUrl = clean
        try { Log.i(TAG, "Switched backend server for current session to: $baseUrl") } catch (_: Throwable) {}
        return true
    }

    @Volatile
    var authToken: String? = null
        private set

    @Volatile
    var refreshToken: String? = null
        private set

    @Volatile
    private var cachedBaseUrl: String? = null

    @Volatile
    private var cachedApiService: DriverApiService? = null

    fun setAuthToken(token: String, refresh: String? = null) {
        require(token.isNotBlank()) {
            "Access token cannot be empty"
        }
        authToken = token
        writeProtectedPref(KEY_TOKEN, token)
        if (!refresh.isNullOrBlank()) {
            refreshToken = refresh
            writeProtectedPref(KEY_REFRESH_TOKEN, refresh)
        }
    }

    /**
     * Stores only the pending phone/stage marker, never the OTP digits. The value is
     * protected with the existing Android Keystore-backed preference encryption.
     */
    fun savePendingOtpPhone(phone: String?) {
        val cleanPhone = phone?.trim()?.takeIf { it.isNotBlank() }
        if (cleanPhone != pendingOtpPhone) {
            pendingOtpCooldownUntilMs = 0L
            sharedPrefs?.edit { remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS) }
        }
        pendingOtpPhone = cleanPhone
        if (cleanPhone == null) {
            sharedPrefs?.edit {
                remove(KEY_PENDING_OTP_PHONE)
                remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS)
            }
        } else {
            writeProtectedPref(KEY_PENDING_OTP_PHONE, cleanPhone)
        }
    }

    fun getPendingOtpPhone(): String? {
        pendingOtpPhone?.takeIf { it.isNotBlank() }?.let { return it }
        return readProtectedPref(KEY_PENDING_OTP_PHONE)?.also { pendingOtpPhone = it }
    }

    fun savePendingOtpCooldownSeconds(phone: String, seconds: Int) {
        if (!phone.equals(getPendingOtpPhone(), ignoreCase = true)) return
        val deadline = if (seconds > 0) {
            System.currentTimeMillis() + seconds.coerceAtMost(86_400) * 1000L
        } else {
            0L
        }
        pendingOtpCooldownUntilMs = deadline
        sharedPrefs?.edit {
            if (deadline > 0L) putLong(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS, deadline)
            else remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS)
        }
    }

    fun getPendingOtpCooldownRemainingSeconds(phone: String): Int {
        if (!phone.equals(getPendingOtpPhone(), ignoreCase = true)) return 0
        val remainingMs = pendingOtpCooldownUntilMs - System.currentTimeMillis()
        if (remainingMs <= 0L) {
            pendingOtpCooldownUntilMs = 0L
            sharedPrefs?.edit { remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS) }
            return 0
        }
        return ((remainingMs + 999L) / 1000L).toInt()
    }

    /** Re-read persisted pending state to exercise process-restart restoration in tests. */
    internal fun reloadPendingOtpStateForTesting() {
        pendingOtpPhone = readProtectedPref(KEY_PENDING_OTP_PHONE)
        pendingOtpCooldownUntilMs = sharedPrefs?.getLong(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS, 0L) ?: 0L
    }

    fun clearAuthToken() {
        authToken = null
        refreshToken = null
        pendingOtpPhone = null
        pendingOtpCooldownUntilMs = 0L
        sharedPrefs?.edit {
            remove(KEY_TOKEN)
            remove(KEY_REFRESH_TOKEN)
            remove(KEY_PENDING_OTP_PHONE)
            remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS)
        }
    }

    private fun getOrCreateAesKey(): SecretKey? {
        return try {
            val keyStore = KeyStore.getInstance(KEYSTORE_PROVIDER).apply { load(null) }
            val existing = keyStore.getKey(KEY_ALIAS, null) as? SecretKey
            if (existing != null) return existing
            val keyGenerator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE_PROVIDER)
            val spec = KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
            keyGenerator.init(spec)
            keyGenerator.generateKey()
        } catch (_: Throwable) {
            null
        }
    }

    internal fun encryptTokenValue(plain: String): String {
        val key = getOrCreateAesKey() ?: return plain
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key)
            val iv = cipher.iv
            val cipherBytes = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
            val combined = ByteArray(iv.size + cipherBytes.size)
            System.arraycopy(iv, 0, combined, 0, iv.size)
            System.arraycopy(cipherBytes, 0, combined, iv.size, cipherBytes.size)
            ENCRYPTED_PREFIX + Base64.encodeToString(combined, Base64.NO_WRAP)
        } catch (_: Throwable) {
            plain
        }
    }

    internal fun decryptTokenValue(stored: String?): String? {
        if (stored.isNullOrBlank()) return null
        if (!stored.startsWith(ENCRYPTED_PREFIX)) {
            return stored
        }
        val key = getOrCreateAesKey() ?: return null
        return try {
            val raw = Base64.decode(stored.removePrefix(ENCRYPTED_PREFIX), Base64.NO_WRAP)
            if (raw.size <= GCM_IV_LENGTH) return null
            val iv = raw.copyOfRange(0, GCM_IV_LENGTH)
            val cipherBytes = raw.copyOfRange(GCM_IV_LENGTH, raw.size)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
            String(cipher.doFinal(cipherBytes), Charsets.UTF_8)
        } catch (e: Throwable) {
            Log.w(TAG, "Failed to decrypt stored token: ${e.message}")
            null
        }
    }

    private fun writeProtectedPref(key: String, value: String) {
        val encoded = encryptTokenValue(value)
        sharedPrefs?.edit { putString(key, encoded) }
    }

    private fun readProtectedPref(key: String): String? {
        val raw = sharedPrefs?.getString(key, null) ?: return null
        val decrypted = decryptTokenValue(raw)
        if (decrypted != null && !raw.startsWith(ENCRYPTED_PREFIX)) {
            writeProtectedPref(key, decrypted)
        }
        return decrypted
    }

    fun saveProfilePhotoUri(uriString: String) {
        sharedPrefs?.edit { putString(KEY_PROFILE_PHOTO, uriString) }
    }

    fun getProfilePhotoUri(): String? {
        return sharedPrefs?.getString(KEY_PROFILE_PHOTO, null)
    }

    fun clearProfilePhotoUri() {
        sharedPrefs?.edit { remove(KEY_PROFILE_PHOTO) }
    }

    fun isTokenExpired(token: String?): Boolean {
        if (token.isNullOrBlank()) return true
        return try {
            val parts = token.split(".")
            if (parts.size < 2) return true
            val payloadStr = decodeBase64UrlToUtf8(parts[1]) ?: return true
            val element = com.google.gson.JsonParser.parseString(payloadStr)
            if (!element.isJsonObject) return true
            val expEl = element.asJsonObject.get("exp")
            val expSeconds = if (expEl != null && !expEl.isJsonNull && expEl.isJsonPrimitive) expEl.asLong else 0L
            if (expSeconds == 0L) return false
            // Expired if current time exceeds expiry minus 30 second safety margin
            val nowSeconds = System.currentTimeMillis() / 1000
            nowSeconds >= (expSeconds - 30)
        } catch (e: Exception) {
            try { Log.w(TAG, "Error checking token expiration: ${e.message}") } catch (_: Throwable) {}
            false
        }
    }

    private fun decodeBase64UrlToUtf8(input: String): String? {
        val clean = input.trimEnd('=')
        if (clean.isEmpty()) return null
        val out = ArrayList<Byte>((clean.length * 3) / 4)
        var buffer = 0
        var bitsCollected = 0
        for (ch in clean) {
            val val6 = when (ch) {
                in 'A'..'Z' -> ch - 'A'
                in 'a'..'z' -> 26 + (ch - 'a')
                in '0'..'9' -> 52 + (ch - '0')
                '-', '+' -> 62
                '_', '/' -> 63
                else -> -1
            }
            if (val6 < 0) return null
            buffer = (buffer shl 6) or val6
            bitsCollected += 6
            if (bitsCollected >= 8) {
                bitsCollected -= 8
                out.add(((buffer shr bitsCollected) and 0xFF).toByte())
            }
        }
        return String(out.toByteArray(), Charsets.UTF_8)
    }

    fun isAuthenticated(): Boolean {
        val token = authToken
        if (token.isNullOrBlank()) return false
        if (isTokenExpired(token)) {
            val ref = refreshToken
            return !ref.isNullOrBlank() && !isTokenExpired(ref)
        }
        return true
    }

    private val authInterceptor = Interceptor { chain ->
        val original = chain.request()
        val requestBuilder = original.newBuilder()
            .header("Accept", "application/json")
            .header("X-App-Platform", "Android-DriverGo")

        if (original.body != null && original.header("Content-Type") == null) {
            requestBuilder.header("Content-Type", "application/json")
        }

        authToken?.let { token ->
            requestBuilder.header("Authorization", "Bearer $token")
        }

        chain.proceed(requestBuilder.build())
    }

    internal fun shouldTriggerRefreshOn401(encodedPath: String): Boolean {
        val path = encodedPath.lowercase()
        return !path.contains("/auth/login") &&
            !path.contains("/auth/otp") &&
            !path.contains("/auth/token/refresh") &&
            !path.contains("/auth/change-password") &&
            !path.contains("/auth/password/") &&
            !path.contains("/auth/signup") &&
            !path.contains("/auth/recovery")
    }

    private val auth401Interceptor = Interceptor { chain ->
        val request = chain.request()
        val response = chain.proceed(request)

        if (response.code == 401 && shouldTriggerRefreshOn401(request.url.encodedPath)) {
            Log.w(TAG, "401 Unauthorized encountered on ${sanitizePathForDiagnostics(request.url.encodedPath)}. Checking refresh token...")
            val requestToken = request.header("Authorization")?.removePrefix("Bearer ")?.trim()
            val refreshResult = synchronized(this) {
                val latestToken = authToken
                if (!latestToken.isNullOrBlank() && latestToken != requestToken && !isTokenExpired(latestToken)) {
                    TokenRefreshResult.SUCCESS
                } else {
                    val currentRefresh = refreshToken
                    if (!currentRefresh.isNullOrBlank() && !isTokenExpired(currentRefresh)) {
                        attemptTokenRefresh(currentRefresh)
                    } else {
                        TokenRefreshResult.INVALID_SESSION
                    }
                }
            }
            when (refreshResult) {
                TokenRefreshResult.SUCCESS -> {
                    response.close()
                    val newRequest = request.newBuilder()
                        .header("Authorization", "Bearer $authToken")
                        .build()
                    return@Interceptor chain.proceed(newRequest)
                }
                TokenRefreshResult.INVALID_SESSION -> {
                    Log.w(TAG, "Refresh token is invalid or the 24-hour session has ended; clearing credentials.")
                    clearAuthToken()
                    android.os.Handler(android.os.Looper.getMainLooper()).post { onAuthExpired?.invoke() }
                }
                TokenRefreshResult.RETRYABLE_FAILURE -> {
                    // Keep encrypted credentials on network/5xx/429/rotation-race failures.
                    Log.w(TAG, "Token refresh temporarily unavailable; retaining the current session for retry.")
                }
            }
        }
        response
    }

    private fun attemptTokenRefresh(refresh: String): TokenRefreshResult {
        return try {
            val refreshUrl = "${baseUrl.trimEnd('/')}/api/v1/auth/token/refresh"
            val payload = JSONObject().apply {
                put("refresh_token", refresh)
            }.toString()

            val refreshRequest = Request.Builder()
                .url(refreshUrl)
                .post(payload.toRequestBody("application/json".toMediaType()))
                .header("Accept", "application/json")
                .header("Content-Type", "application/json")
                .build()

            refreshClient.newCall(refreshRequest).execute().use { res ->
                if (res.isSuccessful) {
                    val bodyStr = res.body?.string() ?: ""
                    val json = JSONObject(bodyStr)
                    val newAccess = json.optString("access_token", "")
                    val newRefresh = json.optString("refresh_token", refresh)
                    if (newAccess.isNotBlank()) {
                        setAuthToken(newAccess, newRefresh)
                        Log.i(TAG, "Successfully auto-rotated access token via refresh token.")
                        TokenRefreshResult.SUCCESS
                    } else {
                        Log.w(TAG, "Token refresh response did not contain an access token.")
                        TokenRefreshResult.RETRYABLE_FAILURE
                    }
                } else {
                    Log.w(TAG, "Token refresh call failed with HTTP ${res.code}")
                    if (isTerminalTokenRefreshStatus(res.code)) TokenRefreshResult.INVALID_SESSION
                    else TokenRefreshResult.RETRYABLE_FAILURE
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "Token refresh temporarily failed (${e.javaClass.simpleName}); preserving credentials.")
            TokenRefreshResult.RETRYABLE_FAILURE
        }
    }

    // Do not log HTTP headers or bodies: API payloads can contain bearer tokens,
    // OTPs, passenger PII, location data, and payment information.
    private val loggingInterceptor = HttpLoggingInterceptor().apply {
        level = HttpLoggingInterceptor.Level.NONE
    }

    internal fun isDiagnosticFlavor(
        flavor: String = BuildConfig.FLAVOR
    ): Boolean = flavor.equals("dev", ignoreCase = true) || flavor.equals("staging", ignoreCase = true)

    private val COORD_PAIR_SEGMENT = Regex("""^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?(?:\.\w+)?$""")
    private val PHONE_SEGMENT = Regex("""^\+?\d{8,15}$""")
    private val SAFE_CORRELATION_ID = Regex("""^[A-Za-z0-9._:-]{1,48}$""")

    internal fun sanitizeCorrelationId(raw: String?): String? {
        val trimmed = raw?.trim().orEmpty()
        if (trimmed.isEmpty() || trimmed.startsWith("eyJ")) return null
        return if (SAFE_CORRELATION_ID.matches(trimmed)) trimmed else null
    }

    internal fun sanitizePathForDiagnostics(encodedPath: String): String {
        if (encodedPath.isBlank() || encodedPath == "/") return "/"
        if (encodedPath.startsWith("/geocoding/", ignoreCase = true)) {
            return "/geocoding/<redacted>"
        }
        val sanitized = encodedPath.split('/').joinToString("/") { segment ->
            when {
                segment.isEmpty() -> ""
                segment.startsWith("eyJ") && segment.length >= 20 -> "<redacted>"
                segment.contains('@') -> "<redacted>"
                COORD_PAIR_SEGMENT.matches(segment) -> "<redacted>"
                PHONE_SEGMENT.matches(segment) -> "<redacted>"
                else -> segment
            }
        }
        return if (sanitized.startsWith("/")) sanitized else "/$sanitized"
    }

    internal fun formatDiagnosticSuccess(
        method: String,
        host: String,
        encodedPath: String,
        statusCode: Int,
        durationMs: Long,
        correlationId: String? = null,
        retryCount: Int = 0
    ): String {
        val meta = buildString {
            correlationId?.let { append(" cid=").append(it) }
            if (retryCount > 0) append(" retry=").append(retryCount)
        }
        return "HTTP $method $host${sanitizePathForDiagnostics(encodedPath)} -> $statusCode (${durationMs}ms)$meta"
    }

    internal fun formatDiagnosticFailure(
        method: String,
        host: String,
        encodedPath: String,
        exceptionClass: String,
        durationMs: Long,
        correlationId: String? = null,
        retryCount: Int = 0
    ): String {
        val meta = buildString {
            correlationId?.let { append(" cid=").append(it) }
            if (retryCount > 0) append(" retry=").append(retryCount)
        }
        return "HTTP $method $host${sanitizePathForDiagnostics(encodedPath)} -> FAILED $exceptionClass (${durationMs}ms)$meta"
    }

    internal fun createSanitizedDiagnosticInterceptor(
        flavor: String = BuildConfig.FLAVOR,
        logInfo: (String) -> Unit = { msg ->
            try {
                Log.i(TAG, msg)
            } catch (_: Throwable) {
            }
        },
        logWarn: (String) -> Unit = { msg ->
            try {
                Log.w(TAG, msg)
            } catch (_: Throwable) {
            }
        }
    ): Interceptor? {
        if (!isDiagnosticFlavor(flavor)) return null
        return Interceptor { chain ->
            val request = chain.request()
            val method = request.method
            val host = request.url.host
            val path = request.url.encodedPath
            val retryCount = request.header("X-Client-Retry")?.trim()?.toIntOrNull()?.coerceAtLeast(0) ?: 0
            val reqCorrelationId = sanitizeCorrelationId(
                request.header("X-Correlation-ID") ?: request.header("X-Request-ID")
            )
            val startNs = System.nanoTime()
            try {
                val response = chain.proceed(request)
                val durationMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNs)
                val respCorrelationId = sanitizeCorrelationId(
                    response.header("X-Correlation-ID") ?: response.header("X-Request-ID")
                ) ?: reqCorrelationId
                logInfo(
                    formatDiagnosticSuccess(
                        method = method,
                        host = host,
                        encodedPath = path,
                        statusCode = response.code,
                        durationMs = durationMs,
                        correlationId = respCorrelationId,
                        retryCount = retryCount
                    )
                )
                response
            } catch (e: Exception) {
                val durationMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNs)
                val excName = e::class.java.simpleName.ifBlank { e::class.java.name }
                logWarn(
                    formatDiagnosticFailure(
                        method = method,
                        host = host,
                        encodedPath = path,
                        exceptionClass = excName,
                        durationMs = durationMs,
                        correlationId = reqCorrelationId,
                        retryCount = retryCount
                    )
                )
                throw e
            }
        }
    }

    internal val sanitizedDiagnosticInterceptor: Interceptor? by lazy {
        createSanitizedDiagnosticInterceptor()
    }

    private fun OkHttpClient.Builder.applySanitizedDiagnostics(): OkHttpClient.Builder {
        sanitizedDiagnosticInterceptor?.let { addInterceptor(it) }
        return this
    }

    private val baseOkHttpClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectionPool(ConnectionPool(5, 5, TimeUnit.MINUTES))
            .apply {
                appContext?.let { ctx ->
                    cache(Cache(File(ctx.cacheDir, "http_cache"), 10L * 1024L * 1024L))
                }
            }
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build()
    }

    private val refreshClient: OkHttpClient by lazy {
        baseOkHttpClient.newBuilder()
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .applySanitizedDiagnostics()
            .build()
    }

    private val okHttpClient: OkHttpClient by lazy {
        baseOkHttpClient.newBuilder()
            .addInterceptor(authInterceptor)
            .addInterceptor(auth401Interceptor)
            .applySanitizedDiagnostics()
            .addInterceptor(loggingInterceptor)
            .build()
    }

    fun newWebSocketClient(pingIntervalSeconds: Long = 25L): OkHttpClient {
        return baseOkHttpClient.newBuilder()
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .pingInterval(pingIntervalSeconds, TimeUnit.SECONDS)
            .build()
    }

    fun newRawHttpClient(timeoutSeconds: Long = 15L): OkHttpClient {
        return baseOkHttpClient.newBuilder()
            .connectTimeout(timeoutSeconds, TimeUnit.SECONDS)
            .readTimeout(timeoutSeconds, TimeUnit.SECONDS)
            .applySanitizedDiagnostics()
            .build()
    }

    val apiService: DriverApiService
        get() {
            val currentUrl = baseUrl
            val existing = cachedApiService
            if (existing != null && cachedBaseUrl == currentUrl) {
                return existing
            }
            return synchronized(this) {
                val recheck = cachedApiService
                if (recheck != null && cachedBaseUrl == currentUrl) {
                    recheck
                } else {
                    val created = Retrofit.Builder()
                        .baseUrl(currentUrl)
                        .client(okHttpClient)
                        .addConverterFactory(GsonConverterFactory.create())
                        .build()
                        .create(DriverApiService::class.java)
                    cachedBaseUrl = currentUrl
                    cachedApiService = created
                    created
                }
            }
        }
}