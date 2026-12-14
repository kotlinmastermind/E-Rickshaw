package com.vaisentra.mobility.rider.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Log
import androidx.core.content.edit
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

object NetworkClient {
    private enum class TokenRefreshResult { SUCCESS, INVALID_SESSION, RETRYABLE_FAILURE }


    private const val TAG = "RiderNetworkClient"
    private const val PREF_NAME = "ridergo_secure_prefs"
    private const val KEY_TOKEN = "access_token"
    private const val KEY_REFRESH_TOKEN = "refresh_token"
    private const val KEY_TOKEN_ENC = "access_token_enc"
    private const val KEY_REFRESH_TOKEN_ENC = "refresh_token_enc"
    private const val KEY_PENDING_OTP_PHONE = "pending_otp_phone"
    private const val KEY_PENDING_OTP_PHONE_ENC = "pending_otp_phone_enc"
    private const val KEY_PENDING_OTP_COOLDOWN_UNTIL_MS = "pending_otp_cooldown_until_ms"
    private const val KEYSTORE_PROVIDER = "AndroidKeyStore"
    private const val KEYSTORE_ALIAS = "ridergo_auth_token_aes_key"
    private const val AES_GCM_TRANSFORMATION = "AES/GCM/NoPadding"
    private const val GCM_TAG_BITS = 128
    private const val ENC_PREFIX = "v1:"

    private val initialized = AtomicBoolean(false)
    private val initLock = Any()
    @Volatile
    private var appContext: Context? = null
    private var sharedPrefs: android.content.SharedPreferences? = null
    @Volatile private var pendingOtpPhone: String? = null
    @Volatile private var pendingOtpCooldownUntilMs: Long = 0L
    var onAuthExpired: (() -> Unit)? = null

    val checkoutSessionStore: CheckoutSessionStore by lazy {
        CheckoutSessionStore(object : CheckoutStorage {
            override fun readString(key: String): String? = sharedPrefs?.getString(key, null)
            override fun writeString(key: String, value: String?) {
                sharedPrefs?.edit {
                    if (value == null) remove(key) else putString(key, value)
                }
            }
        })
    }

    fun isInitialized(): Boolean = initialized.get()

    suspend fun initAsync(context: Context) {
        if (initialized.get()) return
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            init(context)
        }
    }

    fun init(context: Context) {
        if (initialized.get()) return
        synchronized(initLock) {
            if (initialized.get()) return
            val appCtx = context.applicationContext
            appContext = appCtx
            val prefs = appCtx.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)
            sharedPrefs = prefs

            val resourceToken = try {
                appCtx.getString(com.vaisentra.mobility.rider.R.string.mapbox_access_token).trim()
            } catch (_: Exception) {
                ""
            }
            val buildToken = try {
                com.vaisentra.mobility.rider.BuildConfig.MAPBOX_PUBLIC_TOKEN.trim()
            } catch (_: Exception) {
                ""
            }
            val candidateToken = resourceToken.ifEmpty { buildToken }
            mapboxPublicToken = MapboxTokenAndErrorEvaluator.sanitizePublicToken(candidateToken)

            authToken = readTokenFromPrefs(prefs, KEY_TOKEN_ENC, KEY_TOKEN)
            refreshToken = readTokenFromPrefs(prefs, KEY_REFRESH_TOKEN_ENC, KEY_REFRESH_TOKEN)
            pendingOtpPhone = readTokenFromPrefs(prefs, KEY_PENDING_OTP_PHONE_ENC, KEY_PENDING_OTP_PHONE)
                ?: pendingOtpPhone
            pendingOtpCooldownUntilMs = prefs.getLong(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS, pendingOtpCooldownUntilMs)

            if (authToken != null && isTokenExpired(authToken)) {
                val currentRefresh = refreshToken
                if (currentRefresh == null || isTokenExpired(currentRefresh)) {
                    clearAuthToken()
                }
            }
            initialized.set(true)
        }
    }

    // Default from BuildConfig environment flavor (configurable at runtime)
    @Volatile
    var baseUrl: String = com.vaisentra.mobility.rider.BuildConfig.API_BASE_URL
        set(value) {
            val normalized = if (value.endsWith("/")) value else "$value/"
            if (field != normalized) {
                field = normalized
                synchronized(this) {
                    cachedBaseUrl = null
                    cachedApiService = null
                }
            }
        }

    @Volatile
    private var cachedBaseUrl: String? = null
    @Volatile
    private var cachedApiService: RiderApiService? = null

    @Volatile
    var mapboxPublicToken: String = ""

    @Volatile
    var authToken: String? = null
        private set

    @Volatile
    var refreshToken: String? = null
        private set

    fun setAuthToken(token: String, refresh: String? = null) {
        require(token.isNotBlank()) { "Access token cannot be empty" }
        authToken = token
        sharedPrefs?.let { prefs ->
            writeTokenToPrefs(prefs, KEY_TOKEN_ENC, KEY_TOKEN, token)
            if (!refresh.isNullOrBlank()) {
                refreshToken = refresh
                writeTokenToPrefs(prefs, KEY_REFRESH_TOKEN_ENC, KEY_REFRESH_TOKEN, refresh)
            }
        } ?: run {
            if (!refresh.isNullOrBlank()) {
                refreshToken = refresh
            }
        }
    }

    /**
     * Persist the in-progress OTP phone using the same Android Keystore-backed encryption
     * as auth tokens. A non-empty value means the app must resume at OTP verification.
     */
    fun savePendingOtpPhone(phone: String?) {
        val cleanPhone = phone?.trim()?.takeIf { it.isNotBlank() }
        if (cleanPhone != pendingOtpPhone) {
            pendingOtpCooldownUntilMs = 0L
            sharedPrefs?.edit { remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS) }
        }
        pendingOtpPhone = cleanPhone
        val prefs = sharedPrefs ?: return
        if (cleanPhone == null) {
            prefs.edit {
                remove(KEY_PENDING_OTP_PHONE)
                remove(KEY_PENDING_OTP_PHONE_ENC)
                remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS)
            }
        } else {
            writeTokenToPrefs(prefs, KEY_PENDING_OTP_PHONE_ENC, KEY_PENDING_OTP_PHONE, cleanPhone)
        }
    }

    fun getPendingOtpPhone(): String? {
        pendingOtpPhone?.takeIf { it.isNotBlank() }?.let { return it }
        val prefs = sharedPrefs ?: return null
        return readTokenFromPrefs(prefs, KEY_PENDING_OTP_PHONE_ENC, KEY_PENDING_OTP_PHONE)
            ?.also { pendingOtpPhone = it }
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
        val prefs = sharedPrefs ?: return
        pendingOtpPhone = readTokenFromPrefs(prefs, KEY_PENDING_OTP_PHONE_ENC, KEY_PENDING_OTP_PHONE)
        pendingOtpCooldownUntilMs = prefs.getLong(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS, 0L)
    }

    fun clearAuthToken() {
        authToken = null
        refreshToken = null
        pendingOtpPhone = null
        pendingOtpCooldownUntilMs = 0L
        sharedPrefs?.edit {
            remove(KEY_TOKEN)
            remove(KEY_TOKEN_ENC)
            remove(KEY_REFRESH_TOKEN)
            remove(KEY_REFRESH_TOKEN_ENC)
            remove(KEY_PENDING_OTP_PHONE)
            remove(KEY_PENDING_OTP_PHONE_ENC)
            remove(KEY_PENDING_OTP_COOLDOWN_UNTIL_MS)
        }
    }

    private fun readTokenFromPrefs(
        prefs: android.content.SharedPreferences,
        encKey: String,
        legacyKey: String
    ): String? {
        val encrypted = prefs.getString(encKey, null)
        if (!encrypted.isNullOrBlank()) {
            val decrypted = decryptToken(encrypted)
            if (!decrypted.isNullOrBlank()) {
                return decrypted
            }
            prefs.edit { remove(encKey) }
        }
        val legacy = prefs.getString(legacyKey, null)
        if (!legacy.isNullOrBlank()) {
            writeTokenToPrefs(prefs, encKey, legacyKey, legacy)
            return legacy
        }
        return null
    }

    private fun writeTokenToPrefs(
        prefs: android.content.SharedPreferences,
        encKey: String,
        legacyKey: String,
        plainToken: String
    ) {
        val encrypted = encryptToken(plainToken)
        prefs.edit {
            if (encrypted != null) {
                putString(encKey, encrypted)
                remove(legacyKey)
            } else {
                // Safe fallback when AndroidKeyStore is unavailable (e.g., JVM unit tests)
                putString(legacyKey, plainToken)
            }
        }
    }

    internal fun encryptToken(plainText: String): String? {
        return try {
            val key = getOrCreateSecretKey() ?: return null
            val cipher = Cipher.getInstance(AES_GCM_TRANSFORMATION)
            cipher.init(Cipher.ENCRYPT_MODE, key)
            val iv = cipher.iv ?: return null
            val cipherBytes = cipher.doFinal(plainText.toByteArray(Charsets.UTF_8))
            "$ENC_PREFIX${bytesToHex(iv)}:${bytesToHex(cipherBytes)}"
        } catch (_: Throwable) {
            null
        }
    }

    internal fun decryptToken(storedValue: String): String? {
        if (!storedValue.startsWith(ENC_PREFIX)) return null
        val payload = storedValue.removePrefix(ENC_PREFIX)
        val sepIndex = payload.indexOf(':')
        if (sepIndex <= 0) return null
        val ivHex = payload.substring(0, sepIndex)
        val cipherHex = payload.substring(sepIndex + 1)
        val iv = hexToBytes(ivHex) ?: return null
        val cipherBytes = hexToBytes(cipherHex) ?: return null
        return try {
            val key = getOrCreateSecretKey() ?: return null
            val cipher = Cipher.getInstance(AES_GCM_TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
            String(cipher.doFinal(cipherBytes), Charsets.UTF_8)
        } catch (_: Throwable) {
            null
        }
    }

    private fun getOrCreateSecretKey(): SecretKey? {
        return try {
            val keyStore = KeyStore.getInstance(KEYSTORE_PROVIDER)
            keyStore.load(null)
            val existing = keyStore.getKey(KEYSTORE_ALIAS, null) as? SecretKey
            if (existing != null) return existing

            val keyGen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE_PROVIDER)
            val spec = KeyGenParameterSpec.Builder(
                KEYSTORE_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
            keyGen.init(spec)
            keyGen.generateKey()
        } catch (_: Throwable) {
            null
        }
    }

    private fun bytesToHex(bytes: ByteArray): String {
        val hexChars = "0123456789abcdef"
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            val v = b.toInt() and 0xFF
            sb.append(hexChars[v ushr 4])
            sb.append(hexChars[v and 0x0F])
        }
        return sb.toString()
    }

    private fun hexToBytes(hex: String): ByteArray? {
        if (hex.isEmpty() || hex.length % 2 != 0) return null
        val out = ByteArray(hex.length / 2)
        for (i in out.indices) {
            val hi = hex[i * 2].digitToIntOrNull(16) ?: return null
            val lo = hex[i * 2 + 1].digitToIntOrNull(16) ?: return null
            out[i] = ((hi shl 4) or lo).toByte()
        }
        return out
    }

    private val B64_URL_LOOKUP = IntArray(256) { -1 }.apply {
        for (c in 'A'..'Z') this[c.code] = c - 'A'
        for (c in 'a'..'z') this[c.code] = 26 + (c - 'a')
        for (c in '0'..'9') this[c.code] = 52 + (c - '0')
        this['-'.code] = 62
        this['_'.code] = 63
        this['+'.code] = 62
        this['/'.code] = 63
    }

    private fun decodeJwtPayloadUtf8(token: String?): String? {
        if (token.isNullOrBlank()) return null
        val parts = token.split(".")
        if (parts.size < 2) return null
        val clean = parts[1].trimEnd('=')
        if (clean.isEmpty()) return null
        val out = ArrayList<Byte>((clean.length * 3) / 4)
        var buffer = 0
        var bitsCollected = 0
        for (ch in clean) {
            val code = ch.code
            val val6 = if (code in 0..255) B64_URL_LOOKUP[code] else -1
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

    fun isTokenExpired(token: String?): Boolean {
        if (token.isNullOrBlank()) return true
        return try {
            val payload = decodeJwtPayloadUtf8(token) ?: return true
            val expSeconds = try {
                JSONObject(payload).optLong("exp", 0L)
            } catch (_: Throwable) {
                Regex("\"exp\"\\s*:\\s*(\\d+)").find(payload)?.groupValues?.getOrNull(1)?.toLongOrNull() ?: 0L
            }
            if (expSeconds == 0L) return false
            val nowSeconds = System.currentTimeMillis() / 1000
            nowSeconds >= (expSeconds - 30)
        } catch (e: Exception) {
            try {
                Log.w(TAG, "Error checking token expiration: ${e.message}")
            } catch (_: Throwable) {
            }
            false
        }
    }

    fun currentUserId(): String? {
        val token = authToken ?: return null
        return try {
            val payload = decodeJwtPayloadUtf8(token) ?: return null
            val sub = try {
                JSONObject(payload).optString("sub", "").trim()
            } catch (_: Throwable) {
                Regex("\"sub\"\\s*:\\s*\"([^\"]+)\"").find(payload)?.groupValues?.getOrNull(1)?.trim().orEmpty()
            }
            sub.takeIf { it.isNotEmpty() }
        } catch (_: Exception) {
            null
        }
    }

    fun isAuthenticated(): Boolean {
        val token = authToken
        if (token.isNullOrBlank()) return false
        if (isTokenExpired(token)) {
            val currentRefresh = refreshToken
            return !currentRefresh.isNullOrBlank() && !isTokenExpired(currentRefresh)
        }
        return true
    }

    private val authInterceptor = Interceptor { chain ->
        val original = chain.request()
        val requestBuilder = original.newBuilder()
            .header("Accept", "application/json")
            .header("Content-Type", "application/json")
            .header("X-App-Platform", "Android-RiderGo")

        authToken?.let { token ->
            requestBuilder.header("Authorization", "Bearer $token")
        }

        chain.proceed(requestBuilder.build())
    }

    private val auth401Interceptor = Interceptor { chain ->
        val request = chain.request()
        val response = chain.proceed(request)

        if (response.code == 401) {
            val path = request.url.encodedPath
            if (!path.contains("/auth/login") &&
                !path.contains("/auth/otp") &&
                !path.contains("/auth/token/refresh") &&
                !path.contains("/auth/change-password")
            ) {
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
                        clearAuthToken()
                        android.os.Handler(android.os.Looper.getMainLooper()).post { onAuthExpired?.invoke() }
                    }
                    TokenRefreshResult.RETRYABLE_FAILURE -> {
                        Log.w(TAG, "Token refresh temporarily unavailable; retaining the current session for retry.")
                    }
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

            refreshOkHttpClient.newCall(refreshRequest).execute().use { res ->
                if (res.isSuccessful) {
                    val bodyStr = res.body?.string() ?: ""
                    val json = JSONObject(bodyStr)
                    val newAccess = json.optString("access_token", "")
                    val newRefresh = json.optString("refresh_token", refresh)
                    if (newAccess.isNotBlank()) {
                        setAuthToken(newAccess, newRefresh)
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

    private val loggingInterceptor = HttpLoggingInterceptor().apply {
        level = HttpLoggingInterceptor.Level.NONE
    }

    internal fun isStagingFlavor(
        flavor: String = com.vaisentra.mobility.rider.BuildConfig.FLAVOR
    ): Boolean = flavor.equals("staging", ignoreCase = true)

    internal fun isDiagnosticFlavor(
        flavor: String = com.vaisentra.mobility.rider.BuildConfig.FLAVOR
    ): Boolean = flavor.equals("staging", ignoreCase = true) || flavor.equals("dev", ignoreCase = true)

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

    /**
     * Sanitized diagnostic interceptor enabled in dev and staging builds. Logs only
     * HTTP method, sanitized host/path (no query string), status code, duration,
     * exception class, retry count, and sanitized correlation/request ID.
     */
    internal fun createSanitizedDiagnosticInterceptor(
        flavor: String = com.vaisentra.mobility.rider.BuildConfig.FLAVOR,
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

    internal fun createStagingDiagnosticInterceptor(
        flavor: String = com.vaisentra.mobility.rider.BuildConfig.FLAVOR,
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
    ): Interceptor? = createSanitizedDiagnosticInterceptor(flavor, logInfo, logWarn)

    internal val stagingDiagnosticInterceptor: Interceptor? by lazy {
        createSanitizedDiagnosticInterceptor()
    }

    private fun OkHttpClient.Builder.applyStagingDiagnostics(): OkHttpClient.Builder {
        stagingDiagnosticInterceptor?.let { addInterceptor(it) }
        return this
    }

    private val baseOkHttpClient: OkHttpClient by lazy {
        val builder = OkHttpClient.Builder()
            .connectionPool(ConnectionPool(5, 5, TimeUnit.MINUTES))
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(45, TimeUnit.SECONDS)
            .writeTimeout(45, TimeUnit.SECONDS)
        appContext?.let { ctx ->
            val cacheDir = File(ctx.cacheDir, "rider_http_cache")
            builder.cache(Cache(cacheDir, 10L * 1024L * 1024L))
        }
        builder.build()
    }

    internal val refreshOkHttpClient: OkHttpClient by lazy {
        baseOkHttpClient.newBuilder()
            .cache(null)
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .applyStagingDiagnostics()
            .build()
    }

    fun newWebSocketClient(): OkHttpClient {
        return baseOkHttpClient.newBuilder()
            .cache(null)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .pingInterval(25, TimeUnit.SECONDS)
            .build()
    }

    fun newDirectClient(
        connectTimeoutSeconds: Long = 15,
        readTimeoutSeconds: Long = 15,
        retryOnConnectionFailure: Boolean = false
    ): OkHttpClient {
        return baseOkHttpClient.newBuilder()
            .cache(null)
            .connectTimeout(connectTimeoutSeconds, TimeUnit.SECONDS)
            .readTimeout(readTimeoutSeconds, TimeUnit.SECONDS)
            .retryOnConnectionFailure(retryOnConnectionFailure)
            .applyStagingDiagnostics()
            .build()
    }

    internal val okHttpClient: OkHttpClient by lazy {
        baseOkHttpClient.newBuilder()
            .retryOnConnectionFailure(true)
            .addInterceptor(authInterceptor)
            .addInterceptor(auth401Interceptor)
            .applyStagingDiagnostics()
            .addInterceptor(loggingInterceptor)
            .build()
    }

    val apiService: RiderApiService
        get() {
            val current = baseUrl
            val cached = cachedApiService
            if (cached != null && cachedBaseUrl == current) return cached
            return synchronized(this) {
                val recheck = cachedApiService
                if (recheck != null && cachedBaseUrl == current) {
                    recheck
                } else {
                    val created = Retrofit.Builder()
                        .baseUrl(current)
                        .client(okHttpClient)
                        .addConverterFactory(GsonConverterFactory.create())
                        .build()
                        .create(RiderApiService::class.java)
                    cachedBaseUrl = current
                    cachedApiService = created
                    created
                }
            }
        }
}

