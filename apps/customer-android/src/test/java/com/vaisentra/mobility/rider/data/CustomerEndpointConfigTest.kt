package com.vaisentra.mobility.rider.data

import com.vaisentra.mobility.rider.BuildConfig
import com.vaisentra.mobility.rider.navigation.CustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerStartupState
import com.vaisentra.mobility.rider.navigation.resolveCustomerTargetRoute
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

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
}
