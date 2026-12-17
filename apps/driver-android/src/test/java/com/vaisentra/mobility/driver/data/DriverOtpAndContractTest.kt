package com.vaisentra.mobility.driver.data

import com.google.gson.Gson
import com.mapbox.geojson.Point
import com.vaisentra.mobility.driver.components.haversineMeters
import com.vaisentra.mobility.driver.components.shouldUpdateFollowCamera
import com.vaisentra.mobility.driver.feature.trip.minDistanceToPolylineMeters
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class DriverOtpAndContractTest {

    private val gson = Gson()
    private var fakeElapsedMs = 1_000_000L

    @Before
    fun setUp() {
        fakeElapsedMs = 1_000_000L
        DriverRepository.elapsedRealtimeProvider = { fakeElapsedMs }
        DriverRepository.clearOtpCooldownsForTests()
    }

    @After
    fun tearDown() {
        DriverRepository.clearOtpCooldownsForTests()
    }

    @Test
    fun normalizeIndianPhone_handlesCountryAndTrunkPrefixesWithoutTruncation() {
        assertEquals("+919876543210", normalizeIndianPhone("9876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("09876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("+91 98765 43210"))
        assertEquals("+919876543210", normalizeIndianPhone("+9109876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("919876543210"))
        assertEquals("+14155552671", normalizeIndianPhone("+1 415 555 2671"))
        assertNull(normalizeIndianPhone("12345"))
        assertNull(normalizeIndianPhone(""))
    }

    @Test
    fun otpCooldown_tracksPerPhoneDeadlineAcrossNavigationAndExpiry() {
        DriverRepository.setOtpCooldownSeconds("+91 9876543210", 60)
        assertEquals(60, DriverRepository.getOtpCooldownRemainingSeconds("9876543210"))

        fakeElapsedMs += 25_000L
        assertEquals(35, DriverRepository.getOtpCooldownRemainingSeconds("09876543210"))
        assertEquals(0, DriverRepository.getOtpCooldownRemainingSeconds("9999999999"))

        fakeElapsedMs += 40_000L
        assertEquals(0, DriverRepository.getOtpCooldownRemainingSeconds("+919876543210"))
    }

    @Test
    fun parseApiErrorMessage_extractsFastApiErrorAndPydanticValidationDetail() {
        val pydantic = """{"detail":[{"loc":["body","new_password"],"msg":"String should have at least 12 characters","type":"string_too_short"}]}"""
        assertEquals("String should have at least 12 characters", DriverRepository.parseApiErrorMessage(pydantic, "Fallback"))

        val errorEnvelope = """{"error":{"code":"OTP_COOLDOWN","message":"Wait 45 seconds before requesting another OTP"}}"""
        assertEquals("Wait 45 seconds before requesting another OTP", DriverRepository.parseApiErrorMessage(errorEnvelope, "Fallback"))

        assertEquals("Gateway Timeout", DriverRepository.parseApiErrorMessage("Gateway Timeout", "Fallback"))
        assertEquals("Fallback", DriverRepository.parseApiErrorMessage("{bad-json", "Fallback"))
        assertEquals("Fallback", DriverRepository.parseApiErrorMessage(null, "Fallback"))
    }

    @Test
    fun auth401RefreshPolicy_excludesChangePasswordAndRecoveryPaths() {
        assertFalse(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/auth/change-password"))
        assertFalse(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/auth/password/reset-with-otp"))
        assertFalse(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/auth/login"))
        assertFalse(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/auth/otp/verify"))
        assertFalse(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/auth/token/refresh"))
        assertTrue(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/drivers/profile"))
        assertTrue(DriverNetworkClient.shouldTriggerRefreshOn401("/api/v1/rides/active"))
    }

    @Test
    fun tokenEncryptionFallbackAndJwtExpiryCheck_workOnJvm() {
        val token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjE5MDAwMDAwMDB9.sig"
        val encrypted = DriverNetworkClient.encryptTokenValue(token)
        assertEquals(token, DriverNetworkClient.decryptTokenValue(encrypted))
        assertFalse(DriverNetworkClient.isTokenExpired(token))

        val expiredJwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJleHAiOjEwMDAwMDAwfQ.sig"
        assertTrue(DriverNetworkClient.isTokenExpired(expiredJwt))
        assertTrue(DriverNetworkClient.isTokenExpired(null))
    }

    @Test
    fun dispatchOfferParser_parsesEarningsCommissionAndVehicleCategory() {
        val payload = """
            {
              "ride_id": "ride-101",
              "assignment_id": "assign-202",
              "passenger_name": "Aarav",
              "passenger_phone": "+919876543210",
              "passenger_rating": 4.9,
              "pickup_address": "Metro Gate 2",
              "destination_area": "Tech Park",
              "vehicle_category": "E_RICKSHAW",
              "estimated_trip_distance_km": 3.4,
              "pickup_distance_km": 0.6,
              "pickup_duration_minutes": 4,
              "trip_duration_minutes": 12,
              "estimated_fare_cents": 8500,
              "estimated_driver_earnings_cents": 7225,
              "estimated_commission_cents": 1275,
              "estimated_commission_percentage": 15.0,
              "commission_classification": "STANDARD",
              "commission_estimate_available": true,
              "payment_mode": "UPI",
              "expires_at": "2026-12-01T10:00:00Z",
              "timeout_seconds": 25
            }
        """.trimIndent()

        val offer = parseDispatchOfferJson(payload)
        assertNotNull(offer)
        offer!!
        assertEquals("ride-101", offer.rideId)
        assertEquals("E_RICKSHAW", offer.vehicleCategory)
        assertEquals(7225L, offer.estimatedDriverEarningsCents)
        assertEquals(1275L, offer.estimatedCommissionCents)
        assertEquals(15.0, offer.estimatedCommissionPercentage!!, 0.001)
        assertEquals("STANDARD", offer.commissionClassification)
        assertTrue(offer.commissionEstimateAvailable)
        assertEquals(72.25, offer.estimatedDriverEarningsRupees, 0.001)
    }

    @Test
    fun rideBreakdownDto_prefersNestedDeductionsAndSupplementsCommission() {
        val raw = """
            {
              "ride_id": "ride-55",
              "status": "COMPLETED",
              "driver_gross_earnings_rupees": 120.0,
              "deductions_and_supplements": {
                "platform_commission_cents": 1800,
                "platform_commission_percentage": 15.0,
                "commission_classification": "STANDARD",
                "commission_snapshot_available": true
              },
              "net_driver_earnings_rupees": 102.0
            }
        """.trimIndent()
        val dto = gson.fromJson(raw, RideBreakdownDto::class.java)
        assertEquals(1800L, dto.effectiveCommissionCents)
        assertEquals(15.0, dto.effectiveCommissionPercentage!!, 0.001)
        assertEquals("STANDARD", dto.effectiveCommissionClassification)
        assertTrue(dto.effectiveCommissionSnapshotAvailable)
    }

    @Test
    fun activeRideDto_recognizesPausedAndActiveStatesUniformly() {
        assertTrue(ActiveRideDto(id = "r1", status = "ASSIGNED").isActiveStatus())
        assertTrue(ActiveRideDto(id = "r1", status = "ARRIVED").isActiveStatus())
        assertTrue(ActiveRideDto(id = "r1", status = "IN_PROGRESS").isActiveStatus())
        assertTrue(ActiveRideDto(id = "r1", status = "PAUSED").isActiveStatus())
        assertTrue(ActiveRideDto(id = "r1", status = "started").isActiveStatus())
        assertFalse(ActiveRideDto(id = "r1", status = "COMPLETED").isActiveStatus())
        assertFalse(ActiveRideDto(id = "r1", status = "CANCELLED").isActiveStatus())
        assertFalse(ActiveRideDto(id = "", status = "IN_PROGRESS").isActiveStatus())
    }

    @Test
    fun backendRequestDtos_serializeRequiredSchemaFields() {
        val noShowJson = gson.toJson(ClaimNoShowRequest(evidenceNote = "Passenger did not respond after 5 mins"))
        assertTrue(noShowJson.contains("\"evidence_note\""))

        val rerouteJson = gson.toJson(RerouteRideRequest(category = "ROAD_CLOSURE", description = "Waterlogging blocking main road"))
        assertTrue(rerouteJson.contains("\"category\":\"ROAD_CLOSURE\""))
        assertTrue(rerouteJson.contains("\"description\":\"Waterlogging blocking main road\""))

        val resetJson = gson.toJson(PasswordResetWithOtpRequest(phoneNumber = "+919876543210", otpCode = "123456", newPassword = "DriverSafe#2026"))
        assertTrue(resetJson.contains("\"phone_number\":\"+919876543210\""))
        assertTrue(resetJson.contains("\"otp_code\":\"123456\""))
        assertTrue(resetJson.contains("\"new_password\":\"DriverSafe#2026\""))

        val sosJson = gson.toJson(EmergencyPingRequest(alertId = "sos-1", latitude = 28.61, longitude = 77.21, rideId = "ride-9", speedKmh = 18.0, accuracyMeters = 10.0))
        assertTrue(sosJson.contains("\"alert_id\":\"sos-1\""))
        assertTrue(sosJson.contains("\"ride_id\":\"ride-9\""))
    }

    @Test
    fun followCameraHysteresis_suppressesMicroJitterAndTriggersOnSignificantMove() {
        val lat = 28.6139
        val lng = 77.2090

        // Uninitialized -> true
        assertTrue(shouldUpdateFollowCamera(true, Double.NaN, Double.NaN, Double.NaN, lat, lng, 10.0, null, true, false))

        // Tiny move (~3m) and small heading delta (4 deg) -> false
        assertFalse(shouldUpdateFollowCamera(true, lat, lng, 10.0, lat + 0.00002, lng, 14.0, true, true, false))

        // Large move (>20m) -> true
        assertTrue(shouldUpdateFollowCamera(true, lat, lng, 10.0, lat + 0.0003, lng, 10.0, true, true, false))

        // Follow mode disabled -> false
        assertFalse(shouldUpdateFollowCamera(false, lat, lng, 10.0, lat + 0.01, lng, 180.0, true, true, true))
    }

    @Test
    fun routeDeviationDetector_measuresDistanceToPolylineAccurately() {
        val route = listOf(
            Point.fromLngLat(77.2090, 28.6139),
            Point.fromLngLat(77.2190, 28.6139)
        )
        // On route
        assertTrue(minDistanceToPolylineMeters(28.6139, 77.2140, route) < 5.0)
        // ~111m North (0.001 deg lat) -> exceeds 80m off-route threshold
        val offRouteDist = minDistanceToPolylineMeters(28.6149, 77.2140, route)
        assertTrue("Expected offRouteDist > 80m, got $offRouteDist", offRouteDist > 80.0)
        // Sanity check haversineMeters
        assertTrue(haversineMeters(28.6139, 77.2090, 28.6149, 77.2090) > 100.0)
    }

    @Test
    fun vehicleCategoryDto_treatsOmittedIsActiveAsActiveAndFiltersExplicitFalse() {
        val json = """
            [
              {"id": "cat-1", "code": "E_RICKSHAW_STANDARD", "name": "Standard E-Rickshaw", "capacity": 4, "sort_order": 1},
              {"id": "cat-2", "code": "BIKE", "name": "Bike", "capacity": 1, "is_active": true, "sort_order": 2},
              {"id": "cat-3", "code": "OLD", "name": "Inactive", "capacity": 3, "is_active": false, "sort_order": 3}
            ]
        """.trimIndent()
        val parsed = gson.fromJson(json, Array<VehicleCategoryDto>::class.java).toList()
        val active = DriverRepository.filterActiveVehicleCategories(parsed)
        assertEquals(2, active.size)
        assertEquals(listOf("cat-1", "cat-2"), active.map { it.id })
    }

    @Test
    fun ridePersistedRouteDto_deserializesPersistedWaypointsAndMetadata() {
        val json = """
            {
              "ride_id": "ride-42",
              "route_preference": "Alternative 1",
              "route_label": "Alternative via JP Setu",
              "distance_km": 18.4,
              "estimated_minutes": 39.0,
              "polyline": "encoded_poly",
              "traffic_aware": true,
              "points": [
                {"latitude": 25.6093, "longitude": 85.1376},
                {"latitude": 25.6420, "longitude": 85.1710},
                {"latitude": 25.6850, "longitude": 85.2050}
              ]
            }
        """.trimIndent()
        val parsed = gson.fromJson(json, RidePersistedRouteDto::class.java)
        assertEquals("ride-42", parsed.rideId)
        assertEquals("Alternative via JP Setu", parsed.routeLabel)
        assertEquals(18.4, parsed.distanceKm, 0.01)
        val routePoints = requireNotNull(parsed.points)
        assertEquals(3, routePoints.size)
        val middlePoint = requireNotNull(routePoints[1])
        assertEquals(25.6420, requireNotNull(middlePoint.latitude), 1e-6)
        assertEquals(85.1710, requireNotNull(middlePoint.longitude), 1e-6)
    }

    @Test
    fun autoAcceptStatusDto_preservesExplicitOffAndOnValues() {
        val off = gson.fromJson(
            """{"driver_id":"driver-1","auto_accept_enabled":false,"auto_accept_max_distance_km":5.0}""",
            AutoAcceptStatusDto::class.java
        )
        assertEquals(false, off.autoAcceptEnabled)

        val on = gson.fromJson(
            """{"driver_id":"driver-1","auto_accept_enabled":true,"auto_accept_max_distance_km":5.0}""",
            AutoAcceptStatusDto::class.java
        )
        assertEquals(true, on.autoAcceptEnabled)

        val missing = gson.fromJson(
            """{"driver_id":"driver-1"}""",
            AutoAcceptStatusDto::class.java
        )
        assertNull(missing.autoAcceptEnabled)
    }
}
