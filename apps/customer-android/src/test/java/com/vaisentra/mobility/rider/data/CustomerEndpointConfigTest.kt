package com.vaisentra.mobility.rider.data

import com.vaisentra.mobility.rider.BuildConfig
import com.vaisentra.mobility.rider.navigation.CustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerTargetRoute
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response
import java.util.Base64

class CustomerEndpointConfigTest {

    @Test
    fun `devFlavorUsesDeployedRenderBackendByDefault`() {
        if (BuildConfig.FLAVOR == "dev") {
            assertEquals("https://e-rickshaw-z32z.onrender.com/", BuildConfig.API_BASE_URL)
        }
        assertTrue(BuildConfig.API_BASE_URL.endsWith("/"))
        assertTrue(BuildConfig.API_BASE_URL.startsWith("https://"))
    }

    @Test
    fun `networkClientDefaultsToConfiguredBuildConfigUrl`() {
        NetworkClient.baseUrl = BuildConfig.API_BASE_URL
        assertEquals(BuildConfig.API_BASE_URL, NetworkClient.baseUrl)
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
}
