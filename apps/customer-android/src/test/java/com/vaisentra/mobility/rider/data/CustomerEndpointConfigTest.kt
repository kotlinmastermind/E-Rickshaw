package com.vaisentra.mobility.rider.data

import com.vaisentra.mobility.rider.BuildConfig
import com.vaisentra.mobility.rider.navigation.CustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerTargetRoute
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStreamReader
import java.net.ServerSocket
import java.nio.charset.StandardCharsets
import java.util.Base64
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response as OkHttpResponse
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class CustomerEndpointConfigTest {

    @Test
    fun `devFlavorUsesIsolatedQaBackendByDefault`() {
        if (BuildConfig.FLAVOR == "dev") {
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", BuildConfig.API_BASE_URL)
        }
        assertTrue(BuildConfig.API_BASE_URL.endsWith("/"))
        assertTrue(BuildConfig.API_BASE_URL.startsWith("https://"))
    }

    @Test
    fun `stagingFlavorUsesIsolatedQaBackend`() {
        if (BuildConfig.FLAVOR == "staging") {
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", BuildConfig.API_BASE_URL)
        }
    }

    @Test
    fun `networkClientDefaultsToConfiguredBuildConfigUrl`() {
        NetworkClient.baseUrl = BuildConfig.API_BASE_URL
        assertEquals(BuildConfig.API_BASE_URL, NetworkClient.baseUrl)
    }

    @Test
    fun `sanitizedDiagnosticInterceptorAttachedInDevAndStagingAndAbsentInProd`() {
        assertNotNull(NetworkClient.createSanitizedDiagnosticInterceptor(flavor = "dev"))
        assertNotNull(NetworkClient.createSanitizedDiagnosticInterceptor(flavor = "staging"))
        assertNull(NetworkClient.createSanitizedDiagnosticInterceptor(flavor = "prod"))

        val directClient = NetworkClient.newDirectClient()
        val wsClient = NetworkClient.newWebSocketClient()

        if (NetworkClient.isDiagnosticFlavor()) {
            val diag = NetworkClient.stagingDiagnosticInterceptor
            assertNotNull(diag)
            assertEquals(1, NetworkClient.okHttpClient.interceptors.count { it === diag })
            assertEquals(1, NetworkClient.refreshOkHttpClient.interceptors.count { it === diag })
            assertEquals(1, directClient.interceptors.count { it === diag })
            assertEquals(0, wsClient.interceptors.count { it === diag })
        } else {
            assertNull(NetworkClient.stagingDiagnosticInterceptor)
            assertEquals(0, directClient.interceptors.size)
            assertEquals(0, wsClient.interceptors.size)
            assertEquals(3, NetworkClient.okHttpClient.interceptors.size)
            assertEquals(0, NetworkClient.refreshOkHttpClient.interceptors.size)
        }
    }

    @Test
    fun `stagingDiagnosticInterceptorPreservesRequestResponseAndRedactsSensitiveUrls`() {
        val infoLogs = mutableListOf<String>()
        val warnLogs = mutableListOf<String>()
        val interceptor = NetworkClient.createStagingDiagnosticInterceptor(
            flavor = "staging",
            logInfo = { infoLogs.add(it) },
            logWarn = { warnLogs.add(it) }
        )!!

        var observedAuthHeader: String? = null
        val okClient = OkHttpClient.Builder()
            .addInterceptor(interceptor)
            .addInterceptor { chain ->
                val incoming = chain.request()
                observedAuthHeader = incoming.header("Authorization")
                OkHttpResponse.Builder()
                    .request(incoming)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .header("X-Correlation-ID", "corr-123")
                    .body("{\"status\":\"LIVE\"}".toResponseBody())
                    .build()
            }
            .build()

        val req = Request.Builder()
            .url("https://user:pass123@e-rickshaw-qa-api-5gdv.onrender.com/health/live?secret_query=should_not_appear#frag")
            .header("Authorization", "Bearer secret-jwt-token")
            .get()
            .build()

        okClient.newCall(req).execute().use { resp ->
            assertEquals(200, resp.code)
            assertEquals("corr-123", resp.header("X-Correlation-ID"))
            assertEquals("{\"status\":\"LIVE\"}", resp.body?.string())
        }
        assertEquals("Bearer secret-jwt-token", observedAuthHeader)

        assertEquals(1, infoLogs.size)
        assertTrue(infoLogs[0].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/health/live -> 200 ("))
        assertTrue(infoLogs[0].contains("cid=corr-123"))
        assertFalse(infoLogs[0].contains("user"))
        assertFalse(infoLogs[0].contains("pass123"))
        assertFalse(infoLogs[0].contains("secret_query"))
        assertFalse(infoLogs[0].contains("should_not_appear"))
        assertFalse(infoLogs[0].contains("frag"))
        assertFalse(infoLogs[0].contains("secret-jwt-token"))
        assertFalse(infoLogs[0].contains("LIVE"))

        // Sensitive path segments (geocoding coordinates, phones, emails, JWTs) are redacted
        val geoReq = Request.Builder()
            .url("https://api.mapbox.com/geocoding/v5/mapbox.places/77.2167,28.6315.json?access_token=pk.secret")
            .get()
            .build()
        okClient.newCall(geoReq).execute().use { resp ->
            assertEquals(200, resp.code)
            assertEquals("{\"status\":\"LIVE\"}", resp.body?.string())
        }
        assertTrue(infoLogs[1].startsWith("HTTP GET api.mapbox.com/geocoding/<redacted> -> 200 ("))
        assertFalse(infoLogs[1].contains("77.2167"))
        assertFalse(infoLogs[1].contains("pk.secret"))

        val phonePathReq = Request.Builder()
            .url("https://e-rickshaw-qa-api-5gdv.onrender.com/api/v1/users/+919876543210/eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9")
            .get()
            .build()
        okClient.newCall(phonePathReq).execute().use { resp ->
            assertEquals(200, resp.code)
        }
        assertTrue(infoLogs[2].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/api/v1/users/<redacted>/<redacted> -> 200 ("))
        assertFalse(infoLogs[2].contains("9876543210"))
        assertFalse(infoLogs[2].contains("eyJhbGciOi"))

        val failClient = OkHttpClient.Builder()
            .addInterceptor(interceptor)
            .addInterceptor { _ ->
                throw IOException("sensitive detail should not be logged")
            }
            .build()

        var thrown: IOException? = null
        try {
            failClient.newCall(
                Request.Builder()
                    .url("https://e-rickshaw-qa-api-5gdv.onrender.com/api/v1/auth/otp/send")
                    .build()
            ).execute()
        } catch (e: IOException) {
            thrown = e
        }

        assertNotNull(thrown)
        assertEquals(1, warnLogs.size)
        assertTrue(warnLogs[0].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/api/v1/auth/otp/send -> FAILED IOException ("))
        assertFalse(warnLogs[0].contains("sensitive detail"))
    }

    @Test
    fun `networkClientDirectAndRetrofitClientsExecuteEndToEndWithoutConsumingBody`() = runBlocking {
        val originalBaseUrl = NetworkClient.baseUrl
        val serverSocket = ServerSocket(0)
        val serverThread = Thread {
            repeat(2) {
                val sock = serverSocket.accept()
                sock.use {
                    val reader = BufferedReader(InputStreamReader(it.getInputStream(), StandardCharsets.UTF_8))
                    val reqLine = reader.readLine().orEmpty()
                    while (true) {
                        val line = reader.readLine() ?: break
                        if (line.isEmpty()) break
                    }
                    val body = if (reqLine.contains("/api/v1/fares/rules")) {
                        """[{"id":"rule-1","category_id":"cat-1","base_fare_rupees":15.0,"per_km_rupees":10.0,"minimum_fare_rupees":20.0,"is_active":true}]"""
                    } else {
                        """{"status":"LIVE"}"""
                    }
                    val bodyBytes = body.toByteArray(StandardCharsets.UTF_8)
                    val headers = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${bodyBytes.size}\r\nConnection: close\r\n\r\n"
                    val out = it.getOutputStream()
                    out.write(headers.toByteArray(StandardCharsets.US_ASCII))
                    out.write(bodyBytes)
                    out.flush()
                }
            }
        }.apply { isDaemon = true; start() }

        try {
            val localBase = "http://127.0.0.1:${serverSocket.localPort}/"
            NetworkClient.baseUrl = localBase

            NetworkClient.newDirectClient(5, 5, false)
                .newCall(Request.Builder().url("${localBase}health/live").get().build())
                .execute()
                .use { resp ->
                    assertEquals(200, resp.code)
                    assertEquals("""{"status":"LIVE"}""", resp.body?.string())
                }

            val retrofitResp = NetworkClient.apiService.getFareRules()
            assertTrue(retrofitResp.isSuccessful)
            assertEquals(1, retrofitResp.body()?.size)
            assertEquals("rule-1", retrofitResp.body()?.first()?.id)
            assertEquals(15.0, retrofitResp.body()?.first()?.baseFareRupees ?: 0.0, 1e-6)
        } finally {
            NetworkClient.baseUrl = originalBaseUrl
            try {
                serverSocket.close()
            } catch (_: Throwable) {
            }
            serverThread.join(2000)
        }
    }

    @Test
    fun `startupFreshInstallResolvesToUnauthenticatedWithoutNetworkCall`() = runBlocking {
        var fetchCalls = 0
        var clearCalls = 0

        val state = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { false },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                fetchCalls++
                error("Unauthenticated startup must not block on /auth/me")
            },
            clearInvalidSession = { clearCalls++ }
        )

        assertEquals(CustomerStartupState.Unauthenticated, state)
        assertEquals("auth_phone", resolveCustomerTargetRoute(state))
        assertEquals(0, fetchCalls)
        assertEquals(0, clearCalls)
    }

    @Test
    fun `startupPendingOtpResumesOtpVerificationRoute`() = runBlocking {
        val state = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { false },
            pendingOtpPhoneProvider = { "+919876543210" },
            fetchUserMe = { error("Pending OTP must not call /auth/me") },
            clearInvalidSession = {}
        )

        assertEquals(CustomerStartupState.PendingOtp("+919876543210"), state)
        assertEquals("auth_otp", resolveCustomerTargetRoute(state))
    }

    @Test
    fun `startupValidSavedSessionNavigatesToHomeOrAppLock`() = runBlocking {
        val noPinState = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { true },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                RiderRepository.UserMeFetchResult.Success(
                    UserMeResponse(
                        id = "cust-1",
                        phoneNumber = "+919876543210",
                        email = null,
                        fullName = "Test Rider",
                        role = "customer",
                        hasPin = false
                    )
                )
            },
            clearInvalidSession = {}
        )
        assertEquals(CustomerStartupState.Authenticated(requiresAppLock = false), noPinState)
        assertEquals("map_home", resolveCustomerTargetRoute(noPinState))

        val pinState = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { true },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                RiderRepository.UserMeFetchResult.Success(
                    UserMeResponse(
                        id = "cust-1",
                        phoneNumber = "+919876543210",
                        email = null,
                        fullName = "Test Rider",
                        role = "customer",
                        hasPin = true
                    )
                )
            },
            clearInvalidSession = {}
        )
        assertEquals(CustomerStartupState.Authenticated(requiresAppLock = true), pinState)
        assertEquals("app_lock", resolveCustomerTargetRoute(pinState))
    }

    @Test
    fun `startupExpiredOrUnauthorizedSessionClearsTokensAndRoutesToPhoneAuth`() = runBlocking {
        var clearCalls = 0

        val state = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { true },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                RiderRepository.UserMeFetchResult.Unauthorized("Session expired")
            },
            clearInvalidSession = { clearCalls++ }
        )

        assertEquals(CustomerStartupState.Unauthenticated, state)
        assertEquals("auth_phone", resolveCustomerTargetRoute(state))
        assertEquals(1, clearCalls)
    }

    @Test
    fun `startupBackendUnavailableOrSlowReturnsRecoverableErrorWithoutClearingSession`() = runBlocking {
        var clearCalls = 0

        val unavailableState = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { true },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                RiderRepository.UserMeFetchResult.TransientError("Service unavailable", 503)
            },
            clearInvalidSession = { clearCalls++ }
        )

        assertTrue(unavailableState is CustomerStartupState.RecoverableError)
        assertNull(resolveCustomerTargetRoute(unavailableState))
        assertEquals(0, clearCalls)

        val slowState = resolveCustomerStartupState(
            ensureInitialized = {},
            isAuthenticated = { true },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = {
                delay(500L)
                RiderRepository.UserMeFetchResult.TransientError("Too slow")
            },
            clearInvalidSession = { clearCalls++ },
            sessionCheckTimeoutMs = 50L
        )

        assertTrue(slowState is CustomerStartupState.RecoverableError)
        assertNull(resolveCustomerTargetRoute(slowState))
        assertEquals(0, clearCalls)
        assertNull(resolveCustomerTargetRoute(CustomerStartupState.Initializing))
    }

    @Test
    fun `startupLocalInitFailureReturnsRecoverableError`() = runBlocking {
        val state = resolveCustomerStartupState(
            ensureInitialized = { throw IllegalStateException("Keystore temporarily locked") },
            isAuthenticated = { false },
            pendingOtpPhoneProvider = { "" },
            fetchUserMe = { error("Should not reach network") },
            clearInvalidSession = {}
        )

        assertTrue(state is CustomerStartupState.RecoverableError)
        assertFalse((state as CustomerStartupState.RecoverableError).message.isBlank())
        assertNull(resolveCustomerTargetRoute(state))
    }

    @Test
    fun `fetchCurrentUserMeResult treats only 401 as Unauthorized and preserves session and pending OTP on 403`() = runBlocking {
        val futureExp = (System.currentTimeMillis() / 1000L) + 3600L
        val payloadJson = """{"sub":"cust-403","exp":$futureExp}"""
        val encodedPayload = Base64.getUrlEncoder().withoutPadding()
            .encodeToString(payloadJson.toByteArray(Charsets.UTF_8))
        val validJwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.$encodedPayload.sig"
        val validRefreshJwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.$encodedPayload.refresh"

        NetworkClient.clearAuthToken()
        try {
            val unauthorizedResult = RiderRepository.fetchCurrentUserMeResultInternal {
                Response.error(
                    401,
                    """{"detail":"Token expired"}""".toResponseBody("application/json".toMediaType())
                )
            }
            assertTrue(unauthorizedResult is RiderRepository.UserMeFetchResult.Unauthorized)

            NetworkClient.setAuthToken(validJwt, validRefreshJwt)
            NetworkClient.savePendingOtpPhone("+919876543210")
            NetworkClient.savePendingOtpCooldownSeconds("+919876543210", 45)

            var clearCalls = 0
            val state = resolveCustomerStartupState(
                ensureInitialized = {},
                isAuthenticated = { NetworkClient.isAuthenticated() },
                pendingOtpPhoneProvider = { RiderRepository.pendingOtpPhone },
                fetchUserMe = {
                    RiderRepository.fetchCurrentUserMeResultInternal {
                        Response.error(
                            403,
                            """{"detail":"Forbidden"}""".toResponseBody("application/json".toMediaType())
                        )
                    }
                },
                clearInvalidSession = {
                    clearCalls++
                    RiderRepository.clearSessionState()
                    NetworkClient.clearAuthToken()
                }
            )

            assertEquals(0, clearCalls)
            assertTrue(state is CustomerStartupState.RecoverableError)
            assertNull(resolveCustomerTargetRoute(state))
            assertTrue(NetworkClient.isAuthenticated())
            assertEquals(validJwt, NetworkClient.authToken)
            assertEquals(validRefreshJwt, NetworkClient.refreshToken)
            assertEquals("+919876543210", RiderRepository.pendingOtpPhone)
            assertTrue(NetworkClient.getPendingOtpCooldownRemainingSeconds("+919876543210") > 0)
        } finally {
            NetworkClient.clearAuthToken()
        }
    }

    @Test
    fun `compareFaresRetriesBounded429WithRetryAfterAndStopsSafely`() = runBlocking {
        val waits = mutableListOf<Long>()
        var attempts = 0
        val okEstimate = listOf(
            VehicleFareComparisonDto(
                categoryId = "cat-1",
                code = "E_RICKSHAW_STANDARD",
                name = "Standard E-Rickshaw",
                capacity = 4,
                description = "Standard",
                iconUrl = null,
                estimate = FareEstimateDetailDto(
                    estimateId = "est-1",
                    distanceKm = 18.2,
                    estimatedDurationMinutes = 35.0,
                    estimatedFareCents = 12000,
                    estimatedFareRupees = 120.0
                )
            )
        )
        val recovered = RiderRepository.compareFaresWithExecutor(
            pickupLat = 25.69,
            pickupLng = 85.21,
            destLat = 25.60,
            destLng = 85.14,
            waitFn = { waits.add(it) },
            executor = {
                attempts += 1
                if (attempts == 1) {
                    val headers = okhttp3.Headers.headersOf("Retry-After", "2")
                    val rawResp = OkHttpResponse.Builder()
                        .request(Request.Builder().url("https://example.test/api/v1/fares/compare").build())
                        .protocol(Protocol.HTTP_1_1)
                        .code(429)
                        .message("Too Many Requests")
                        .headers(headers)
                        .build()
                    Response.error(
                        """{"detail":"Rate limit exceeded"}""".toResponseBody("application/json".toMediaType()),
                        rawResp
                    )
                } else {
                    Response.success(okEstimate)
                }
            }
        )
        assertTrue(recovered.isSuccess)
        assertEquals(2, attempts)
        assertEquals(listOf(2000L), waits)

        // Long Retry-After cooldown must fail fast without sleeping and keep attempt count == 1.
        val longWaits = mutableListOf<Long>()
        var longAttempts = 0
        val fastFail = RiderRepository.compareFaresWithExecutor(
            pickupLat = 25.69,
            pickupLng = 85.21,
            destLat = 25.60,
            destLng = 85.14,
            waitFn = { longWaits.add(it) },
            executor = {
                longAttempts += 1
                val rawResp = OkHttpResponse.Builder()
                    .request(Request.Builder().url("https://example.test/api/v1/fares/compare").build())
                    .protocol(Protocol.HTTP_1_1)
                    .code(429)
                    .message("Too Many Requests")
                    .headers(okhttp3.Headers.headersOf("Retry-After", "60"))
                    .build()
                Response.error(
                    """{"detail":"Cooldown 60s"}""".toResponseBody("application/json".toMediaType()),
                    rawResp
                )
            }
        )
        assertTrue(fastFail.isFailure)
        val err = fastFail.exceptionOrNull() as? RiderRepository.FareCompareException.HttpError
        assertNotNull(err)
        assertEquals(429, err?.code)
        assertEquals(1, longAttempts)
        assertTrue(longWaits.isEmpty())

        // Persistent 429 without Retry-After stops at bounded max retries (1 initial + 2 retries = 3 calls).
        val boundedWaits = mutableListOf<Long>()
        var boundedAttempts = 0
        val persistent = RiderRepository.compareFaresWithExecutor(
            pickupLat = 25.69,
            pickupLng = 85.21,
            destLat = 25.60,
            destLng = 85.14,
            waitFn = { boundedWaits.add(it) },
            executor = {
                boundedAttempts += 1
                Response.error(
                    429,
                    """{"detail":"Still busy"}""".toResponseBody("application/json".toMediaType())
                )
            }
        )
        assertTrue(persistent.isFailure)
        assertEquals(3, boundedAttempts)
        assertEquals(listOf(1000L, 2000L), boundedWaits)
    }
}
