package com.vaisentra.mobility.driver.data

import com.google.gson.Gson
import com.vaisentra.mobility.driver.fcm.DriverFcmDeepLinkResolver
import com.vaisentra.mobility.driver.fcm.FcmTokenSyncPolicy
import com.vaisentra.mobility.driver.navigation.DriverScreen
import com.vaisentra.mobility.driver.navigation.resolveRoute
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NativeLocationAndFcmTest {

    private val gson = Gson()

    @Test
    fun driverLocationPingRequest_defaultsToNativeGpsSource() {
        val req = DriverLocationPingRequest(latitude = 28.6139, longitude = 77.2090)
        assertEquals("GPS", req.locationSource)
        val json = gson.toJson(req)
        assertTrue(json.contains("\"location_source\":\"GPS\""))
        assertFalse(json.contains("FUSED"))
    }

    @Test
    fun nativeLocationEvaluator_validatesAccuracyTimestampAndProviderPriority() {
        val now = 1_700_000_000_000L

        assertFalse(NativeLocationEvaluator.isValidCoordinate(0.0, 0.0))
        assertFalse(NativeLocationEvaluator.isValidCoordinate(Double.NaN, 77.2))
        assertFalse(NativeLocationEvaluator.isValidCoordinate(95.0, 77.2))
        assertTrue(NativeLocationEvaluator.isValidCoordinate(28.6139, 77.2090))

        val networkFix = LocationSample(
            latitude = 28.6139,
            longitude = 77.2090,
            provider = "network",
            accuracyMeters = 40f,
            timestampMs = now - 5_000L
        )
        assertTrue(NativeLocationEvaluator.shouldAcceptLocationUpdate(null, networkFix, nowMs = now))

        // Reject overly stale fix (> 2 min)
        val staleGpsFix = LocationSample(
            latitude = 28.6200,
            longitude = 77.2100,
            provider = "gps",
            accuracyMeters = 5f,
            timestampMs = now - 200_000L
        )
        assertFalse(NativeLocationEvaluator.shouldAcceptLocationUpdate(networkFix, staleGpsFix, nowMs = now))

        // Reject wildly inaccurate fix (> 500m)
        val inaccurateFix = LocationSample(
            latitude = 28.6200,
            longitude = 77.2100,
            provider = "network",
            accuracyMeters = 900f,
            timestampMs = now - 1_000L
        )
        assertFalse(NativeLocationEvaluator.shouldAcceptLocationUpdate(networkFix, inaccurateFix, nowMs = now))

        // Prefer accurate recent GPS fix over network fix
        val gpsFix = LocationSample(
            latitude = 28.6145,
            longitude = 77.2095,
            provider = "gps",
            accuracyMeters = 6f,
            timestampMs = now - 1_000L
        )
        assertTrue(NativeLocationEvaluator.shouldAcceptLocationUpdate(networkFix, gpsFix, nowMs = now))

        val bestLast = NativeLocationEvaluator.selectBestLastKnown(listOf(staleGpsFix, networkFix, gpsFix), nowMs = now)
        assertNotNull(bestLast)
        assertEquals("gps", bestLast!!.provider)
        assertEquals("GPS", NativeLocationEvaluator.normalizeLocationSource(bestLast.provider))
        assertEquals("NETWORK", NativeLocationEvaluator.normalizeLocationSource("network"))
    }

    @Test
    fun driverFcmDeepLinkResolver_mapsActionUrlsAndEventsCorrectly() {
        assertEquals(
            "incoming_offer",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("event_type" to "DISPATCH_OFFER", "ride_id" to "r-1"))
        )
        assertEquals(
            "active_ride_or_offer",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("action_url" to "/rides/r-42"))
        )
        assertEquals(
            "emergency_sos",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("action_url" to "/safety/incidents"))
        )
        assertEquals(
            "helpdesk",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("action_url" to "/support/t-99"))
        )
        assertEquals(
            "notifications",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("event_type" to "ADMIN_BROADCAST"))
        )
        assertEquals(
            "RIDE_CHAT",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("route" to "in_trip_chat"))
        )
        assertEquals(
            "RIDE_CHAT",
            DriverFcmDeepLinkResolver.resolveRoute(mapOf("action_url" to "/rides/r-42/chat"))
        )
        assertEquals(
            DriverScreen.RIDE_CHAT,
            resolveRoute("in_trip_chat")
        )
    }

    @Test
    fun dispatchHeartbeat_requiresARecentNativeLocationTimestamp() {
        val now = 1_700_000_000_000L
        val freshFix = DriverLiveLocation(
            latitude = 25.6123,
            longitude = 85.1412,
            isLiveGps = true,
            lastUpdatedTimestamp = now - 15_000L
        )
        assertTrue(freshFix.isFreshForDispatch(now))

        // A cached last-known point must not be promoted to a new backend heartbeat.
        assertFalse(freshFix.copy(lastUpdatedTimestamp = now - 45_001L).isFreshForDispatch(now))
        assertFalse(freshFix.copy(lastUpdatedTimestamp = 0L).isFreshForDispatch(now))
        assertFalse(freshFix.copy(lastUpdatedTimestamp = now + 1L).isFreshForDispatch(now))
        assertFalse(freshFix.copy(isLiveGps = false).isFreshForDispatch(now))
    }

    @Test
    fun driverDefaults_haveNoFabricatedDelhiCoordinatesAndUseMapbox() {
        val initialLocation = DriverLiveLocation()
        assertFalse(initialLocation.hasValidCoordinates())
        assertEquals(0.0, initialLocation.latitude, 1e-6)
        assertEquals(0.0, initialLocation.longitude, 1e-6)
        assertFalse(initialLocation.isLiveGps)

        val prefs = DriverPreferencesState()
        assertEquals("MAPBOX", prefs.navigationProvider)
    }

    @Test
    fun fcmTokenSyncPolicy_preventsDuplicateSyncAndTracksAccountChanges() {
        val payload = """{"sub":"drv-user-42","role":"driver"}"""
        val b64Payload = java.util.Base64.getUrlEncoder().withoutPadding()
            .encodeToString(payload.toByteArray(Charsets.UTF_8))
        val jwtDriverA = "eyJhbGciOiJIUzI1NiJ9.$b64Payload.sig"
        val jwtDriverB = "eyJhbGciOiJIUzI1NiJ9." +
            java.util.Base64.getUrlEncoder().withoutPadding()
                .encodeToString("""{"sub":"drv-user-99"}""".toByteArray(Charsets.UTF_8)) + ".sig"

        assertEquals("drv-user-42", FcmTokenSyncPolicy.extractUserSubject(jwtDriverA))

        // Unsynced -> should register
        assertTrue(
            FcmTokenSyncPolicy.shouldRegisterWithBackend(
                fcmToken = "fcm_token_driver_abc12345",
                lastSyncedToken = null,
                currentUserKey = "drv-user-42",
                lastSyncedUserKey = null
            )
        )

        // Same user & same token already synced -> skip duplicate POST
        assertFalse(
            FcmTokenSyncPolicy.shouldRegisterWithBackend(
                fcmToken = "fcm_token_driver_abc12345",
                lastSyncedToken = "fcm_token_driver_abc12345",
                currentUserKey = "drv-user-42",
                lastSyncedUserKey = "drv-user-42"
            )
        )

        // Token rotated -> must re-register
        assertTrue(
            FcmTokenSyncPolicy.shouldRegisterWithBackend(
                fcmToken = "fcm_token_driver_rotated_99",
                lastSyncedToken = "fcm_token_driver_abc12345",
                currentUserKey = "drv-user-42",
                lastSyncedUserKey = "drv-user-42"
            )
        )

        // Different authenticated driver on same device -> must re-register
        assertTrue(
            FcmTokenSyncPolicy.shouldRegisterWithBackend(
                fcmToken = "fcm_token_driver_abc12345",
                lastSyncedToken = "fcm_token_driver_abc12345",
                currentUserKey = FcmTokenSyncPolicy.extractUserSubject(jwtDriverB),
                lastSyncedUserKey = "drv-user-42"
            )
        )

        // Forced sync on app startup/login repairs a backend-deactivated token even
        // when local preferences still contain the same token and user key.
        assertTrue(
            FcmTokenSyncPolicy.shouldRegisterWithBackend(
                fcmToken = "fcm_token_driver_abc12345",
                lastSyncedToken = "fcm_token_driver_abc12345",
                currentUserKey = "drv-user-42",
                lastSyncedUserKey = "drv-user-42",
                force = true
            )
        )
    }
}
