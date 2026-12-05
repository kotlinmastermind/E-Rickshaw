package com.vaisentra.mobility.driver.data

import com.google.gson.Gson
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
    fun `null profile strings from api are normalized before reaching ui`() {
        val parsed = Gson().fromJson(
            """
            {
              "id": null,
              "driver_id": null,
              "user_id": null,
              "full_name": null,
              "phone_number": null,
              "email": null,
              "license_number": null,
              "approval_status": null,
              "badge_number": null,
              "assigned_vehicle_plate": null,
              "assigned_vehicle_model": null,
              "avatar_url": null
            }
            """.trimIndent(),
            DriverProfileDto::class.java
        )

        val safe = parsed.normalizedForUi()

        assertEquals("", safe.id)
        assertEquals("", safe.driverId)
        assertEquals("", safe.userId)
        assertEquals("", safe.fullName)
        assertEquals("", safe.phoneNumber)
        assertEquals("", safe.email)
        assertEquals("", safe.licenseNumber)
        assertEquals("PENDING", safe.approvalStatus)
        assertEquals("", safe.badgeNumber)
        assertEquals("", safe.assignedVehiclePlate)
        assertEquals("", safe.assignedVehicleModel)
        assertEquals(null, safe.avatarUrl)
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
