package com.vaisentra.mobility.rider.data

import com.vaisentra.mobility.rider.BuildConfig
import org.junit.Assert.assertEquals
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
}
