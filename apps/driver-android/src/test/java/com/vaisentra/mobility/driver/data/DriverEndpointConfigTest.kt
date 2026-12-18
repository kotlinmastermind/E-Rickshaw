package com.vaisentra.mobility.driver.data

import com.google.gson.Gson
import com.vaisentra.mobility.driver.BuildConfig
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

class DriverEndpointConfigTest {

    @Test
    fun `devFlavorUsesSameIsolatedQaBackendAsCustomerByDefault`() {
        if (BuildConfig.FLAVOR == "dev") {
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", BuildConfig.API_BASE_URL)
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", DriverNetworkClient.DEFAULT_RENDER_URL)
        }
        assertEquals(
            DriverNetworkClient.normalizeBaseUrl(BuildConfig.API_BASE_URL),
            DriverNetworkClient.resolveStartupBaseUrl(BuildConfig.API_BASE_URL)
        )
    }

    @Test
    fun `stagingFlavorUsesIsolatedQaBackend`() {
        if (BuildConfig.FLAVOR == "staging") {
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", BuildConfig.API_BASE_URL)
        }
    }

    @Test
    fun `temporary refresh failures do not count as invalid sessions`() {
        assertTrue(isTerminalTokenRefreshStatus(400))
        assertTrue(isTerminalTokenRefreshStatus(401))
        assertTrue(isTerminalTokenRefreshStatus(403))
        assertFalse(isTerminalTokenRefreshStatus(408))
        assertFalse(isTerminalTokenRefreshStatus(409))
        assertFalse(isTerminalTokenRefreshStatus(429))
        assertFalse(isTerminalTokenRefreshStatus(500))
        assertFalse(isTerminalTokenRefreshStatus(503))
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
        assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", DriverNetworkClient.normalizeBaseUrl("https://e-rickshaw-qa-api-5gdv.onrender.com"))
    }

    @Test
    fun `sanitizedDiagnosticInterceptorAttachedInDevAndStagingAndRedactsSecrets`() {
        assertNotNull(DriverNetworkClient.createSanitizedDiagnosticInterceptor(flavor = "dev"))
        assertNotNull(DriverNetworkClient.createSanitizedDiagnosticInterceptor(flavor = "staging"))
        assertNull(DriverNetworkClient.createSanitizedDiagnosticInterceptor(flavor = "prod"))

        val infoLogs = mutableListOf<String>()
        val warnLogs = mutableListOf<String>()
        val interceptor = DriverNetworkClient.createSanitizedDiagnosticInterceptor(
            flavor = "dev",
            logInfo = { infoLogs.add(it) },
            logWarn = { warnLogs.add(it) }
        )!!

        val client = OkHttpClient.Builder()
            .addInterceptor(interceptor)
            .addInterceptor { chain ->
                OkHttpResponse.Builder()
                    .request(chain.request())
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .header("X-Correlation-ID", "drv-corr-77")
                    .body("{\"otp\":\"999999\"}".toResponseBody())
                    .build()
            }
            .build()

        val req = Request.Builder()
            .url("https://e-rickshaw-qa-api-5gdv.onrender.com/api/v1/drivers/+919876543210/status?token=secret")
            .header("Authorization", "Bearer driver-secret-token")
            .get()
            .build()

        client.newCall(req).execute().use { resp ->
            assertEquals(200, resp.code)
        }

        assertEquals(1, infoLogs.size)
        assertTrue(infoLogs[0].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/api/v1/drivers/<redacted>/status -> 200 ("))
        assertTrue(infoLogs[0].contains("cid=drv-corr-77"))
        assertFalse(infoLogs[0].contains("9876543210"))
        assertFalse(infoLogs[0].contains("driver-secret-token"))
        assertFalse(infoLogs[0].contains("secret"))
        assertFalse(infoLogs[0].contains("999999"))
    }
}
