package com.vaisentra.mobility.driver.data

import com.vaisentra.mobility.driver.BuildConfig
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverEndpointConfigTest {

    @Test
    fun `devFlavorUsesSameDeployedRenderBackendAsCustomerByDefault`() {
        if (BuildConfig.FLAVOR == "dev") {
            assertEquals("https://e-rickshaw-z32z.onrender.com/", BuildConfig.API_BASE_URL)
            assertEquals("https://e-rickshaw-z32z.onrender.com/", DriverNetworkClient.DEFAULT_RENDER_URL)
        }
        assertEquals(
            DriverNetworkClient.normalizeBaseUrl(BuildConfig.API_BASE_URL),
            DriverNetworkClient.resolveStartupBaseUrl(BuildConfig.API_BASE_URL)
        )
    }

    @Test
    fun `avatarImagesAreDownsampledToBoundedDimensions`() {
        assertEquals(1, DriverRepository.calculateAvatarInSampleSize(512, 512))
        assertEquals(4, DriverRepository.calculateAvatarInSampleSize(2048, 1024))
        assertEquals(8, DriverRepository.calculateAvatarInSampleSize(4032, 3024))
    }

    @Test
    fun `invalidAvatarDimensionsUseSafeDefaultSampleSize`() {
        assertEquals(1, DriverRepository.calculateAvatarInSampleSize(0, 4000))
        assertEquals(1, DriverRepository.calculateAvatarInSampleSize(4000, 0))
        assertEquals(1, DriverRepository.calculateAvatarInSampleSize(4032, 3024, 0))
    }

    @Test
    fun `switchServerIsRestrictedToDevDebugAndValidSchemes`() {
        assertTrue(DriverNetworkClient.canSwitchServer(isDebug = true, flavor = "dev"))
        assertFalse(DriverNetworkClient.canSwitchServer(isDebug = true, flavor = "staging"))
        assertFalse(DriverNetworkClient.canSwitchServer(isDebug = true, flavor = "prod"))
        assertFalse(DriverNetworkClient.canSwitchServer(isDebug = false, flavor = "dev"))

        assertFalse(DriverNetworkClient.switchServer("ftp://invalid-host"))
        assertEquals("https://e-rickshaw-z32z.onrender.com/", DriverNetworkClient.normalizeBaseUrl("https://e-rickshaw-z32z.onrender.com"))
    }
}
