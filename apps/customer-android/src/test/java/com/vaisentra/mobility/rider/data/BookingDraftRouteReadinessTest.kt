package com.vaisentra.mobility.rider.data

import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class BookingDraftRouteReadinessTest {
    @Test
    fun completeTripRequiresConfirmedPickupAndResolvedDestination() {
        val pickupOnly = BookingDraftState(
            pickupAddress = "Patna Junction",
            pickupLat = 25.6093,
            pickupLng = 85.1376,
            pickupSource = PickupSource.MAP_PIN
        )
        assertTrue(pickupOnly.hasValidPickup)
        assertFalse(pickupOnly.hasValidDestination)
        assertFalse(pickupOnly.hasCompleteTrip)

        val complete = pickupOnly.copy(
            destinationAddress = "AIIMS Patna",
            destinationLat = 25.5615,
            destinationLng = 85.0441
        )
        assertTrue(complete.hasValidDestination)
        assertTrue(complete.hasCompleteTrip)
    }

    @Test
    fun incompleteOrUnresolvedRouteNeverPassesFareVisibilityGate() {
        val missingPickup = BookingDraftState(
            destinationAddress = "AIIMS Patna",
            destinationLat = 25.5615,
            destinationLng = 85.0441
        )
        assertFalse(missingPickup.hasCompleteTrip)

        val unresolvedDestination = BookingDraftState(
            pickupAddress = "Patna Junction",
            pickupLat = 25.6093,
            pickupLng = 85.1376,
            pickupSource = PickupSource.SEARCH_RESULT,
            destinationAddress = "Unknown place",
            destinationLat = 0.0,
            destinationLng = 0.0
        )
        assertFalse(unresolvedDestination.hasValidDestination)
        assertFalse(unresolvedDestination.hasCompleteTrip)
    }

    @Test
    fun selectingAlternativeRoutePersistsInDraftCompareAndBookingRequests() = runBlocking {
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6093,
            lng = 85.1376,
            address = "Patna Junction",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Patna Junction") },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        RiderRepository.updateDestination("Hajipur Station", 25.6850, 85.2050)
        val altPoints = listOf(
            RoutePointDto(25.6093, 85.1376),
            RoutePointDto(25.6420, 85.1710),
            RoutePointDto(25.6850, 85.2050)
        )
        RiderRepository.selectRouteOption(
            routeIndex = 1,
            label = "Alternative via JP Setu",
            distanceKm = 18.4,
            durationMinutes = 39.0,
            points = altPoints
        )

        val draft = RiderRepository.bookingDraft.value
        assertEquals(1, draft.selectedRouteIndex)
        assertEquals("Alternative via JP Setu", draft.selectedRouteLabel)
        assertEquals(3, draft.selectedRoutePoints.size)

        var capturedCompareReq: FareCompareRequest? = null
        val compareRes = RiderRepository.compareFaresWithExecutor(
            pickupLat = draft.pickupLat,
            pickupLng = draft.pickupLng,
            destLat = draft.destinationLat,
            destLng = draft.destinationLng
        ) { req ->
            capturedCompareReq = req
            Response.success(
                listOf(
                    VehicleFareComparisonDto(
                        categoryId = "cat-1",
                        code = "E_RICKSHAW_STANDARD",
                        name = "Standard",
                        capacity = 4,
                        description = null,
                        iconUrl = null,
                        estimate = FareEstimateDetailDto(
                            estimateId = "est-alt-1",
                            distanceKm = 18.4,
                            estimatedDurationMinutes = 39.0,
                            estimatedFareCents = 19500,
                            estimatedFareRupees = 195.0
                        )
                    )
                )
            )
        }
        assertTrue(compareRes.isSuccess)
        assertEquals(1, capturedCompareReq?.routeIndex)

        var capturedBookingReq: RideBookingRequest? = null
        val store = CheckoutSessionStore(InMemoryCheckoutStorage())
        val bookingRes = RiderRepository.createRideBookingInternal(
            pickupAddress = draft.pickupAddress,
            destinationAddress = draft.destinationAddress,
            categoryId = "cat-1",
            estimateId = "est-alt-1",
            pickupLat = draft.pickupLat,
            pickupLng = draft.pickupLng,
            destLat = draft.destinationLat,
            destLng = draft.destinationLng,
            userIdProvider = { "rider-1" },
            sessionStore = store,
            onRideCreated = null
        ) { req, _ ->
            capturedBookingReq = req
            Response.error(
                409,
                """{"detail":"Stop after capture"}""".toResponseBody("application/json".toMediaType())
            )
        }
        assertTrue(bookingRes.isFailure)
        assertEquals(1, capturedBookingReq?.selectedRouteIndex)
    }

    @Test
    fun changingDestinationClearsSelectedAlternativeRouteAndQuotedFare() = runBlocking {
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6093,
            lng = 85.1376,
            address = "Patna Junction",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Patna Junction") },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        RiderRepository.updateDestination("Hajipur Station", 25.6850, 85.2050)
        RiderRepository.selectRouteOption(
            routeIndex = 2,
            label = "Alternative 2",
            distanceKm = 20.1,
            durationMinutes = 45.0,
            points = listOf(RoutePointDto(25.6093, 85.1376), RoutePointDto(25.6850, 85.2050))
        )
        RiderRepository.updateQuotedFare(210.0)

        RiderRepository.updateDestination("AIIMS Patna", 25.5615, 85.0441)
        val cleared = RiderRepository.bookingDraft.value
        assertEquals(0, cleared.selectedRouteIndex)
        assertNull(cleared.selectedRouteLabel)
        assertTrue(cleared.selectedRoutePoints.isEmpty())
        assertNull(cleared.quotedFareRupees)
    }

    @Test
    fun ridePersistedRouteResponseDeserializesBackendWaypoints() {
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
        val parsed = Gson().fromJson(json, RidePersistedRouteResponse::class.java)
        assertEquals("ride-42", parsed.rideId)
        assertEquals("Alternative via JP Setu", parsed.routeLabel)
        assertEquals(18.4, parsed.distanceKm, 0.01)
        assertEquals(3, parsed.points.size)
        assertEquals(25.6420, parsed.points[1].latitude, 1e-6)
    }
}
