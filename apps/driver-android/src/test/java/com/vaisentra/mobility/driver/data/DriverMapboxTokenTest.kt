package com.vaisentra.mobility.driver.data

import com.vaisentra.mobility.driver.BuildConfig
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverMapboxTokenTest {

    private val validPublicToken = "pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InZhbGlkUHVibGljVG9rZW4ifQ.signature1234"
    private val restrictedPublicToken = "pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InVybFJlc3RyaWN0ZWRUb2tlbiJ9.restricted99"
    private val mobilePublicToken = "pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InVucmVzdHJpY3RlZE1vYmlsZVRva2VuIn0.mobile123"
    private val secretToken = "sk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InNlY3JldFRva2VuIn0.secret999"

    @Test
    fun configuredBuildToken_matchesPublicFormatAndNeverEmbedsSecret() {
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isSecretToken(BuildConfig.MAPBOX_PUBLIC_TOKEN))
        assertTrue(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken(BuildConfig.MAPBOX_PUBLIC_TOKEN))
    }

    @Test
    fun evaluator_rejectsSecretBlankAndPlaceholderTokens() {
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken(""))
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken("   "))
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken(secretToken))
        assertTrue(DriverMapboxTokenAndErrorEvaluator.isSecretToken(secretToken))
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken("pk.your_mapbox_placeholder_token_value"))
        assertTrue(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken(validPublicToken))
    }

    @Test
    fun repository_ignoresSecretOrPlaceholderTokens() {
        DriverRepository.seedConfiguredMapboxToken(validPublicToken)
        assertEquals(validPublicToken, DriverRepository.mapboxAccessToken.value)

        DriverRepository.seedConfiguredMapboxToken(secretToken)
        DriverRepository.setMapboxToken(secretToken)
        DriverRepository.setMapboxToken("pk.placeholder_token_value_12345")
        assertEquals(validPublicToken, DriverRepository.mapboxAccessToken.value)
    }

    @Test
    fun verifyEndpointAccess_flags403TilesWhenStyleReturns200() {
        val result = DriverMapboxTokenAndErrorEvaluator.verifyEndpointAccess(
            token = restrictedPublicToken
        ) { url ->
            if (url.contains("/styles/v1/")) 200 to null else 403 to """{"message":"Forbidden"}"""
        }
        assertFalse(result.isReady)
        assertEquals(200, result.styleHttpCode)
        assertEquals(403, result.tileHttpCode)
        assertEquals(DriverMapboxErrorKind.FORBIDDEN_403, result.classification?.kind)
        assertEquals(403, result.classification?.httpStatusCode)
    }

    @Test
    fun verifyMapboxAccess_forcesRefreshOn403AndSucceedsWithUnrestrictedToken() = runBlocking {
        var fetchCount = 0
        val result = DriverRepository.verifyMapboxAccessWithDependencies(
            styleUri = "mapbox://styles/mapbox/dark-v11",
            forceRefresh = false,
            tokenFetcher = { refresh ->
                fetchCount++
                if (refresh) mobilePublicToken else restrictedPublicToken
            },
            httpProbe = { url ->
                if (url.contains(restrictedPublicToken) && url.contains("/v4/")) {
                    403 to """{"message":"Forbidden"}"""
                } else {
                    200 to null
                }
            }
        )
        assertEquals(2, fetchCount)
        assertTrue(result.isReady)
        assertEquals(200, result.styleHttpCode)
        assertEquals(200, result.tileHttpCode)
    }
}
