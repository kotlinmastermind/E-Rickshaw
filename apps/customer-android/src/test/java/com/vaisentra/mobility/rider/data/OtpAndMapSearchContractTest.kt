package com.vaisentra.mobility.rider.data

import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.Headers
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class OtpAndMapSearchContractTest {

    private val gson = Gson()

    @Test
    fun normalizeIndianPhone_handlesE164TrunkZero12DigitSpacesAndDashes() {
        assertEquals("+919876543210", normalizeIndianPhone("+919876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("+91 98765-43210"))
        assertEquals("+919876543210", normalizeIndianPhone("9876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("09876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("919876543210"))
        assertEquals("+919876543210", normalizeIndianPhone("  0 98765 43210 "))
        assertEquals("+14155550199", normalizeIndianPhone("+1 (415) 555-0199"))
        assertEquals("", normalizeIndianPhone("   "))
    }

    @Test
    fun requestOtp_enforcesPerPhoneMonotonicCooldownAndPreventsDuplicateSmsOnBackPress() = runBlocking {
        var fakeNowMs = 100_000L
        val originalClock = RiderRepository.monotonicClockMs
        RiderRepository.monotonicClockMs = { fakeNowMs }
        RiderRepository.clearOtpCooldownStateForTesting()

        try {
            var networkCalls = 0
            val sentKeys = mutableListOf<String>()

            val firstResult = RiderRepository.requestOtpInternal("9876543210") { req, idemKey ->
                networkCalls++
                sentKeys.add(idemKey)
                assertEquals("+919876543210", req.phoneNumber)
                Response.success(
                    OtpResponse(
                        message = "Dispatched",
                        phoneMasked = "******3210",
                        resendCooldownSeconds = 60
                    )
                )
            }

            assertTrue(firstResult.isSuccess)
            val firstBody = firstResult.getOrThrow()
            assertFalse(firstBody.cooldownActive)
            assertEquals(60, firstBody.resendCooldownSeconds)
            assertEquals(1, networkCalls)
            assertEquals("+919876543210", RiderRepository.pendingOtpPhone)
            assertTrue(RiderRepository.isOtpCooldownActive("+91 98765-43210"))
            assertEquals(60, RiderRepository.getOtpCooldownRemainingSeconds("09876543210"))

            // Simulate user pressing back after 15s and re-submitting with 0-prefixed format
            fakeNowMs += 15_000L
            val backPressResult = RiderRepository.requestOtpInternal("09876543210") { _, _ ->
                networkCalls++
                error("Duplicate /otp/send network call should not be fired during active cooldown")
            }

            assertTrue(backPressResult.isSuccess)
            val backPressBody = backPressResult.getOrThrow()
            assertTrue(backPressBody.cooldownActive)
            assertEquals(45, backPressBody.retryAfterSeconds)
            assertEquals(1, networkCalls)

            // Different phone number has independent cooldown
            val otherPhoneResult = RiderRepository.requestOtpInternal("9123456789") { req, idemKey ->
                networkCalls++
                sentKeys.add(idemKey)
                assertEquals("+919123456789", req.phoneNumber)
                Response.success(OtpResponse(resendCooldownSeconds = 30))
            }
            assertTrue(otherPhoneResult.isSuccess)
            assertEquals(2, networkCalls)

            // After 60s total elapsed for first phone, a fresh request is permitted with a new Idempotency-Key
            fakeNowMs += 46_000L
            assertFalse(RiderRepository.isOtpCooldownActive("9876543210"))
            val afterExpiryResult = RiderRepository.requestOtpInternal("+91 9876543210") { _, idemKey ->
                networkCalls++
                sentKeys.add(idemKey)
                Response.success(OtpResponse(resendCooldownSeconds = 60))
            }
            assertTrue(afterExpiryResult.isSuccess)
            assertFalse(afterExpiryResult.getOrThrow().cooldownActive)
            assertEquals(3, networkCalls)
            assertNotEquals(sentKeys[0], sentKeys[2])
        } finally {
            RiderRepository.monotonicClockMs = originalClock
            RiderRepository.clearOtpCooldownStateForTesting()
        }
    }

    @Test
    fun requestOtp_onHttp429SyncsCooldownFromRetryAfterHeader() = runBlocking {
        var fakeNowMs = 50_000L
        val originalClock = RiderRepository.monotonicClockMs
        RiderRepository.monotonicClockMs = { fakeNowMs }
        RiderRepository.clearOtpCooldownStateForTesting()

        try {
            val rawError = okhttp3.Response.Builder()
                .request(okhttp3.Request.Builder().url("https://api.example.com/api/v1/auth/otp/send").build())
                .protocol(okhttp3.Protocol.HTTP_1_1)
                .code(429)
                .message("Too Many Requests")
                .headers(Headers.headersOf("Retry-After", "42"))
                .build()

            val result = RiderRepository.requestOtpInternal("9876543210") { _, _ ->
                Response.error(
                    """{"detail":"Please wait 42 seconds before requesting another OTP."}"""
                        .toResponseBody("application/json".toMediaType()),
                    rawError
                )
            }

            assertTrue(result.isSuccess)
            val body = result.getOrThrow()
            assertTrue(body.cooldownActive)
            assertEquals(42, body.retryAfterSeconds)
            assertEquals(42, RiderRepository.getOtpCooldownRemainingSeconds("9876543210"))
            assertEquals("+919876543210", RiderRepository.pendingOtpPhone)
        } finally {
            RiderRepository.monotonicClockMs = originalClock
            RiderRepository.clearOtpCooldownStateForTesting()
        }
    }

    @Test
    fun requestOtp_onTransientServerFailureKeepsPendingPhoneForOtpScreenRestore() = runBlocking {
        RiderRepository.clearOtpCooldownStateForTesting()
        try {
            val rawError = okhttp3.Response.Builder()
                .request(okhttp3.Request.Builder().url("https://api.example.com/api/v1/auth/otp/send").build())
                .protocol(okhttp3.Protocol.HTTP_1_1)
                .code(503)
                .message("Service Unavailable")
                .build()

            val result = RiderRepository.requestOtpInternal("9876543210") { _, _ ->
                Response.error(
                    """{"detail":"Verification service is temporarily unavailable."}"""
                        .toResponseBody("application/json".toMediaType()),
                    rawError
                )
            }

            assertTrue(result.isFailure)
            assertEquals("+919876543210", RiderRepository.pendingOtpPhone)
        } finally {
            RiderRepository.clearOtpCooldownStateForTesting()
        }
    }

    @Test
    fun loginRequest_serializesIdentifierAndPasswordLoginType() {
        val req = LoginRequest(phoneNumber = "+919876543210", password = "StrongPassword123")
        val jsonObj = gson.toJsonTree(req).asJsonObject

        assertEquals("+919876543210", jsonObj.get("identifier").asString)
        assertEquals("PASSWORD", jsonObj.get("login_type").asString)
        assertEquals("StrongPassword123", jsonObj.get("password").asString)
        assertFalse(jsonObj.has("phone_number"))
    }

    @Test
    fun tokenResponse_parsesNestedUserAndNewUserFlag() {
        val json = """
            {
              "access_token": "jwt.access.token",
              "refresh_token": "jwt.refresh.token",
              "token_type": "bearer",
              "is_new_user": false,
              "user": {
                "id": "u-123",
                "phone_number": "+919876543210",
                "email": "rider@vaisentra.in",
                "full_name": "Aarav Sharma",
                "role": "customer"
              }
            }
        """.trimIndent()

        val parsed = gson.fromJson(json, TokenResponse::class.java)
        assertEquals("jwt.access.token", parsed.accessToken)
        assertEquals(false, parsed.isNewUser)
        assertNotNull(parsed.user)
        assertEquals("Aarav Sharma", parsed.user?.fullName)
    }

    @Test
    fun mapSearchAndSuggestResponses_parseVerifiedAndNullCoordSuggestItems() {
        val json = """
            {
              "results": [
                {
                  "id": "vp-1",
                  "mapbox_id": "vp-1",
                  "name": "Connaught Place",
                  "full_address": "Connaught Place, New Delhi, Delhi 110001",
                  "latitude": 28.6315,
                  "longitude": 77.2167,
                  "category": "commercial",
                  "place_type": "LANDMARK",
                  "pincode": "110001",
                  "city": "New Delhi",
                  "district": "New Delhi",
                  "state": "Delhi",
                  "provider": "VERIFIED_PLACES_DB",
                  "is_verified": true,
                  "requires_retrieve": false,
                  "distance_km": 1.45
                },
                {
                  "id": "sb-2",
                  "mapbox_id": "dXJuOm1ieHBvaToy",
                  "name": "AIIMS Metro Gate 1",
                  "full_address": "AIIMS Metro Station, Ansari Nagar, New Delhi",
                  "latitude": null,
                  "longitude": null,
                  "place_type": "TRANSIT",
                  "provider": "MAPBOX_SEARCH_BOX_V1",
                  "is_verified": false,
                  "requires_retrieve": true,
                  "distance_km": null
                }
              ],
              "count": 2,
              "session_token": "sess-abc-123"
            }
        """.trimIndent()

        val parsed = gson.fromJson(json, MapSuggestResponse::class.java)
        assertEquals(2, parsed.count)
        assertEquals("sess-abc-123", parsed.session_token)

        val verified = parsed.results[0]
        assertEquals("vp-1", verified.id)
        assertEquals("Connaught Place, New Delhi, Delhi 110001", verified.full_address)
        assertEquals(28.6315, verified.latitude, 1e-6)
        assertEquals(77.2167, verified.longitude, 1e-6)
        assertTrue(verified.isVerified)
        assertFalse(verified.requiresRetrieve)
        assertTrue(verified.hasValidCoordinates)
        assertEquals(1.45, verified.distanceKm ?: 0.0, 1e-6)
        assertEquals("110001", verified.pincode)

        val suggestOnly = parsed.results[1]
        assertEquals("dXJuOm1ieHBvaToy", suggestOnly.mapboxId)
        assertTrue(suggestOnly.requiresRetrieve)
        assertFalse(suggestOnly.hasValidCoordinates)
        assertEquals("MAPBOX_SEARCH_BOX_V1", suggestOnly.provider)
    }

    @Test
    fun mapRoutePreviewResponse_parsesPointsStepsPolylineAndProvider() {
        val json = """
            {
              "success": true,
              "provider": "MAPBOX_DIRECTIONS_API",
              "distance_km": 8.75,
              "duration_minutes": 21.5,
              "polyline": "28.6139,77.2090;28.6315,77.2167",
              "points": [
                {"latitude": 28.6139, "longitude": 77.2090},
                {"latitude": 28.6220, "longitude": 77.2130},
                {"latitude": 28.6315, "longitude": 77.2167}
              ],
              "steps": [
                {
                  "instruction": "Head north on Janpath",
                  "maneuver": "depart",
                  "modifier": "straight",
                  "distance_meters": 450.0,
                  "duration_seconds": 65.0
                }
              ],
              "routes": [
                {
                  "route_index": 0,
                  "route_label": "Fastest road route",
                  "distance_km": 8.75,
                  "duration_minutes": 21.5,
                  "provider": "MAPBOX_DIRECTIONS_API",
                  "points": [
                    {"latitude": 28.6139, "longitude": 77.2090},
                    {"latitude": 28.6220, "longitude": 77.2130},
                    {"latitude": 28.6315, "longitude": 77.2167}
                  ]
                },
                {
                  "route_index": 1,
                  "route_label": "Alternative 1",
                  "distance_km": 9.1,
                  "duration_minutes": 23.0,
                  "provider": "MAPBOX_DIRECTIONS_API",
                  "points": [
                    {"latitude": 28.6139, "longitude": 77.2090},
                    {"latitude": 28.6180, "longitude": 77.2150},
                    {"latitude": 28.6315, "longitude": 77.2167}
                  ]
                }
              ]
            }
        """.trimIndent()

        val parsed = gson.fromJson(json, MapRoutePreviewResponse::class.java)
        assertTrue(parsed.success)
        assertEquals("MAPBOX_DIRECTIONS_API", parsed.provider)
        assertEquals(8.75, parsed.distance_km, 1e-6)
        assertEquals(21.5, parsed.duration_minutes, 1e-6)
        assertEquals("28.6139,77.2090;28.6315,77.2167", parsed.polyline)
        assertEquals(3, parsed.points.size)
        assertEquals(28.6139, parsed.points[0].latitude, 1e-6)
        assertEquals(77.2090, parsed.points[0].longitude, 1e-6)
        assertEquals(1, parsed.steps.size)
        assertEquals("Head north on Janpath", parsed.steps[0].instruction)
        assertEquals("depart", parsed.steps[0].maneuver)
        assertEquals(450.0, parsed.steps[0].distanceMeters, 1e-6)
        assertEquals(2, parsed.routes.size)
        assertEquals("Fastest road route", parsed.routes[0].routeLabel)
        assertEquals(9.1, parsed.routes[1].distanceKm, 1e-6)
        assertEquals(3, parsed.routes[1].points.size)
    }
}
