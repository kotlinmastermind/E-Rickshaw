package com.vaisentra.mobility.rider.data

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.Response

class PickupAndMapboxFlowTest {

    @Before
    fun resetState() {
        RiderRepository.resetBookingDraftForTesting()
    }

    @Test
    fun `1_gps_pickup_selection_sets_current_location_source_and_reverse_geocodes`() = runBlocking {
        val fetchedCoords = mutableListOf<Pair<Double, Double>>()
        RiderRepository.syncLiveLocationAndVehiclesInternal(
            lat = 25.6912,
            lng = 85.2114,
            forceUseAsPickup = true,
            reverseGeocoder = { lat, lng ->
                Result.success("Gandhi Chowk, Hajipur ($lat, $lng)")
            },
            nearbyFetcher = { lat, lng ->
                fetchedCoords.add(lat to lng)
                Response.success(
                    NearbyVehiclesResponse(
                        serviceable = true,
                        serviceAreaName = "Hajipur Zone",
                        totalAvailable = 2,
                        vehicles = listOf(NearbyVehicleDto(id = "drv-1", latitude = lat + 0.001, longitude = lng + 0.001))
                    )
                )
            }
        )

        val draft = RiderRepository.bookingDraft.value
        assertEquals(PickupSource.CURRENT_LOCATION, draft.pickupSource)
        assertEquals(25.6912, draft.pickupLat, 1e-6)
        assertEquals(85.2114, draft.pickupLng, 1e-6)
        assertTrue(draft.pickupAddress.contains("Hajipur"))
        assertTrue(draft.hasValidPickup)
        assertEquals(listOf(25.6912 to 85.2114), fetchedCoords)
        assertEquals(1, RiderRepository.nearbyVehicles.value.size)
        assertEquals(true, RiderRepository.pickupServiceability.value?.serviceable)
    }

    @Test
    fun `2_manual_map_pin_selection_updates_pickup_atomically_and_resolves_center`() = runBlocking {
        val res = RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6125,
            lng = 85.1376,
            address = null,
            source = PickupSource.MAP_PIN,
            resolveAddressIfBlank = true,
            reverseGeocoder = { _, _ -> Result.success("Dakbungalow Chauraha, Patna") },
            nearbyFetcher = { lat, lng ->
                Response.success(
                    NearbyVehiclesResponse(
                        serviceable = true,
                        totalAvailable = 3,
                        vehicles = listOf(NearbyVehicleDto(id = "drv-patna", latitude = lat, longitude = lng))
                    )
                )
            }
        )

        assertTrue(res.isSuccess)
        val draft = RiderRepository.bookingDraft.value
        assertEquals(PickupSource.MAP_PIN, draft.pickupSource)
        assertEquals("Dakbungalow Chauraha, Patna", draft.pickupAddress)
        assertEquals(25.6125, draft.pickupLat, 1e-6)
        assertEquals(85.1376, draft.pickupLng, 1e-6)
        assertTrue(draft.isPickupManuallyLocked)
    }

    @Test
    fun `3_search_result_selection_updates_pickup_coordinates_address_and_source`() = runBlocking {
        val searchHit = MapSearchResult(
            id = "patna-jn",
            mapboxId = "mbx-patna-jn",
            name = "Patna Junction",
            fullAddress = "Patna Junction Railway Station, Fraser Road, Patna",
            latitude = 25.6030,
            longitude = 85.1375,
            provider = "MAPBOX_SEARCH_BOX_V1"
        )
        val res = RiderRepository.confirmPickupSelectionInternal(
            lat = searchHit.latitude,
            lng = searchHit.longitude,
            address = searchHit.fullAddress,
            source = PickupSource.SEARCH_RESULT,
            reverseGeocoder = { _, _ -> Result.failure(IllegalStateException("unused")) },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true, vehicles = emptyList())) }
        )

        assertTrue(res.isSuccess)
        val draft = RiderRepository.bookingDraft.value
        assertEquals(PickupSource.SEARCH_RESULT, draft.pickupSource)
        assertEquals(searchHit.fullAddress, draft.pickupAddress)
        assertEquals(25.6030, draft.pickupLat, 1e-6)
        assertEquals(85.1375, draft.pickupLng, 1e-6)
        assertTrue(draft.isPickupManuallyLocked)
    }

    @Test
    fun `4_reverse_geocoding_failure_keeps_selected_coordinates_without_fabricating_address`() = runBlocking {
        val revRes = RiderRepository.reverseGeocodeCoordinatesInternal(
            lat = 25.7105,
            lng = 85.2208,
            backendReverse = { _, _ ->
                Response.error(503, """{"detail":"Service unavailable"}""".toResponseBody("application/json".toMediaType()))
            },
            mapboxReverseFallback = { _, _ -> null }
        )
        assertTrue(revRes.isFailure)

        val confirmRes = RiderRepository.confirmPickupSelectionInternal(
            lat = 25.7105,
            lng = 85.2208,
            address = null,
            source = PickupSource.MAP_PIN,
            resolveAddressIfBlank = true,
            reverseGeocoder = { _, _ -> revRes },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        assertTrue(confirmRes.isSuccess)
        val draft = RiderRepository.bookingDraft.value
        assertEquals(25.7105, draft.pickupLat, 1e-6)
        assertEquals(85.2208, draft.pickupLng, 1e-6)
        assertEquals("Selected Location (25.7105, 85.2208)", draft.pickupAddress)
    }

    @Test
    fun `5_and_6_permission_denied_and_gps_unavailable_never_set_zero_coord_or_overwrite_manual_pickup`() = runBlocking {
        // Unset state: permission denied sets helpful guidance while keeping 0,0 as invalid (not confirmed)
        RiderRepository.onLocationPermissionDenied()
        assertFalse(RiderRepository.bookingDraft.value.hasValidPickup)
        assertFalse(RiderRepository.updatePickupLocation(0.0, 0.0, "Allow Location"))
        assertEquals("Allow Location", RiderRepository.pickupStatusMessage.value)

        // GPS unavailable similarly never corrupts coordinates into valid pickup
        RiderRepository.onGpsUnavailable()
        assertFalse(RiderRepository.bookingDraft.value.hasValidPickup)
        assertTrue(RiderRepository.pickupStatusMessage.value?.contains("GPS unavailable") == true)

        // Once user manually picks a MAP_PIN, permission/GPS failure never clears or overwrites it
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6850,
            lng = 85.2050,
            address = "Konhara Ghat, Hajipur",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Konhara Ghat, Hajipur") },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        RiderRepository.onLocationPermissionDenied()
        RiderRepository.onGpsUnavailable()
        val draft = RiderRepository.bookingDraft.value
        assertEquals("Konhara Ghat, Hajipur", draft.pickupAddress)
        assertEquals(25.6850, draft.pickupLat, 1e-6)
        assertEquals(85.2050, draft.pickupLng, 1e-6)
        assertNull(RiderRepository.pickupStatusMessage.value)
    }

    @Test
    fun `7_manually_selected_pickup_survives_background_gps_and_in_flight_reverse_geocode`() = runBlocking {
        val gate = CompletableDeferred<Unit>()
        val staleGpsJob = async {
            RiderRepository.syncLiveLocationAndVehiclesInternal(
                lat = 25.6900,
                lng = 85.2100,
                forceUseAsPickup = false,
                reverseGeocoder = { _, _ ->
                    gate.await()
                    Result.success("Stale GPS Hajipur Address")
                },
                nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
            )
        }
        delay(20)

        // User confirms a manual MAP_PIN while GPS reverse geocode is still in flight
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.8100,
            lng = 85.3200,
            address = "Manual Pinned Bazaar, Vaishali",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Manual Pinned Bazaar, Vaishali") },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        gate.complete(Unit)
        staleGpsJob.await()

        // Subsequent passive GPS updates must NOT overwrite manual pickup
        val syncedCoords = mutableListOf<Pair<Double, Double>>()
        RiderRepository.syncLiveLocationAndVehiclesInternal(
            lat = 25.6999,
            lng = 85.2199,
            forceUseAsPickup = false,
            reverseGeocoder = { _, _ -> Result.success("New Background GPS Address") },
            nearbyFetcher = { lat, lng ->
                syncedCoords.add(lat to lng)
                Response.success(NearbyVehiclesResponse(serviceable = true))
            }
        )

        val draft = RiderRepository.bookingDraft.value
        assertEquals(PickupSource.MAP_PIN, draft.pickupSource)
        assertEquals("Manual Pinned Bazaar, Vaishali", draft.pickupAddress)
        assertEquals(25.8100, draft.pickupLat, 1e-6)
        assertEquals(85.3200, draft.pickupLng, 1e-6)
        // Nearby vehicles queried for selected manual pickup, NOT background GPS
        assertEquals(listOf(25.8100 to 85.3200), syncedCoords)
    }

    @Test
    fun `8_createRideBooking_uses_exact_pickup_coordinates_and_rejects_zero_coordinates`() = runBlocking {
        val store = CheckoutSessionStore(InMemoryCheckoutStorage())
        val zeroResult = RiderRepository.createRideBookingInternal(
            pickupAddress = "Unset Pickup",
            destinationAddress = "Patna Airport",
            categoryId = "cat-1",
            pickupLat = 0.0,
            pickupLng = 0.0,
            destLat = 25.5913,
            destLng = 85.0880,
            userIdProvider = { "rider-1" },
            sessionStore = store,
            onRideCreated = null
        ) { _, _ -> error("Should not call backend API with (0.0, 0.0)") }
        assertTrue(zeroResult.isFailure)

        var sentRequest: RideBookingRequest? = null
        val okResult = RiderRepository.createRideBookingInternal(
            pickupAddress = "Picked Map Spot, Patna",
            destinationAddress = "Patna Airport",
            categoryId = "cat-1",
            estimateId = "est-123",
            pickupLat = 25.6125,
            pickupLng = 85.1376,
            destLat = 25.5913,
            destLng = 85.0880,
            userIdProvider = { "rider-1" },
            sessionStore = store,
            onRideCreated = null
        ) { req, _ ->
            sentRequest = req
            Response.success(
                ActiveRideDto(
                    id = "ride-1",
                    status = "REQUESTED",
                    pickupAddress = req.pickupAddress,
                    destinationAddress = req.destinationAddress
                )
            )
        }
        assertTrue(okResult.isSuccess)
        assertNotNull(sentRequest)
        assertEquals("Picked Map Spot, Patna", sentRequest!!.pickupAddress)
        assertEquals(25.6125, sentRequest!!.pickupLatitude, 1e-6)
        assertEquals(85.1376, sentRequest!!.pickupLongitude, 1e-6)
    }

    @Test
    fun `9_mapbox_invalid_and_secret_sk_tokens_are_rejected_fail_closed`() {
        assertFalse(MapboxTokenAndErrorEvaluator.isValidPublicToken(""))
        assertFalse(MapboxTokenAndErrorEvaluator.isValidPublicToken("pk_placeholder_token_value"))
        assertFalse(MapboxTokenAndErrorEvaluator.isValidPublicToken("sk.eyJ1IjoidGVzdCIsImEiOiJzZWNyZXQifQ=="))
        assertTrue(MapboxTokenAndErrorEvaluator.isSecretToken("sk.eyJ1IjoidGVzdCIsImEiOiJzZWNyZXQifQ=="))
        assertEquals("", MapboxTokenAndErrorEvaluator.sanitizePublicToken("sk.eyJ1IjoidGVzdCIsImEiOiJzZWNyZXQifQ=="))
        assertTrue(MapboxTokenAndErrorEvaluator.isValidPublicToken("pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InZhbGlkUHVibGljVG9rZW4ifQ=="))

        val skClass = MapboxTokenAndErrorEvaluator.classifyMapError(
            rawMessage = null,
            token = "sk.eyJ1IjoidGVzdCIsImEiOiJzZWNyZXQifQ=="
        )
        assertEquals(MapboxErrorKind.INVALID_TOKEN, skClass.kind)
    }

    @Test
    fun `10_mapbox_403_tile_block_detected_even_when_style_200_and_recovers_on_retry`() = runBlocking {
        val restrictedPublicToken = "pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InVybFJlc3RyaWN0ZWRUb2tlbiJ9"
        val unrestrictedPublicToken = "pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InVucmVzdHJpY3RlZE1vYmlsZVRva2VuIn0="

        var fetchCount = 0
        val failedCheck = RiderRepository.verifyMapboxAccessInternal(
            styleUri = "mapbox://styles/mapbox/dark-v11",
            forceRefresh = false,
            tokenFetcher = { refresh ->
                fetchCount++
                if (!refresh) restrictedPublicToken else restrictedPublicToken
            },
            httpProbe = { url ->
                if (url.contains("/styles/v1/")) {
                    200 to null
                } else {
                    403 to """{"message":"Forbidden"}"""
                }
            }
        )
        assertFalse(failedCheck.isReady)
        assertEquals(200, failedCheck.styleHttpCode)
        assertEquals(403, failedCheck.tileHttpCode)
        assertEquals(MapboxErrorKind.FORBIDDEN_403, failedCheck.classification?.kind)
        assertEquals(403, failedCheck.classification?.httpStatusCode)

        // Retry refreshes from backend and succeeds once unrestricted pk. token is returned
        val retryCheck = RiderRepository.verifyMapboxAccessInternal(
            styleUri = "mapbox://styles/mapbox/dark-v11",
            forceRefresh = true,
            tokenFetcher = { unrestrictedPublicToken },
            httpProbe = { url ->
                if (url.contains(unrestrictedPublicToken)) 200 to null else 403 to "Forbidden"
            }
        )
        assertTrue(retryCheck.isReady)
        assertEquals(200, retryCheck.styleHttpCode)
        assertEquals(200, retryCheck.tileHttpCode)
        assertNull(retryCheck.classification)
    }

    @Test
    fun `11_pickup_changes_immediately_update_nearby_vehicles_and_serviceability`() = runBlocking {
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6912,
            lng = 85.2114,
            address = "Area A",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Area A") },
            nearbyFetcher = { _, _ ->
                Response.success(NearbyVehiclesResponse(serviceable = false, message = "Outside zone"))
            }
        )
        assertEquals(false, RiderRepository.pickupServiceability.value?.serviceable)
        assertTrue(RiderRepository.nearbyVehicles.value.isEmpty())

        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6125,
            lng = 85.1376,
            address = "Area B",
            source = PickupSource.SEARCH_RESULT,
            reverseGeocoder = { _, _ -> Result.success("Area B") },
            nearbyFetcher = { _, _ ->
                Response.success(
                    NearbyVehiclesResponse(
                        serviceable = true,
                        serviceAreaName = "Patna Central",
                        totalAvailable = 1,
                        vehicles = listOf(NearbyVehicleDto(id = "drv-99", latitude = 25.6130, longitude = 85.1380))
                    )
                )
            }
        )
        assertEquals(true, RiderRepository.pickupServiceability.value?.serviceable)
        assertEquals("Patna Central", RiderRepository.pickupServiceability.value?.serviceAreaName)
        assertEquals(listOf("drv-99"), RiderRepository.nearbyVehicles.value.map { it.id })
    }

    @Test
    fun `12_scheduled_and_guest_bookings_consistently_use_selected_pickup_coordinates`() = runBlocking {
        RiderRepository.confirmPickupSelectionInternal(
            lat = 25.6200,
            lng = 85.1400,
            address = "Selected Station Gate, Patna",
            source = PickupSource.MAP_PIN,
            reverseGeocoder = { _, _ -> Result.success("Selected Station Gate, Patna") },
            nearbyFetcher = { _, _ -> Response.success(NearbyVehiclesResponse(serviceable = true)) }
        )
        RiderRepository.updateDestination("AIIMS Patna", 25.5600, 85.0400)
        RiderRepository.selectVehicleCategory("E_RICKSHAW_STANDARD")

        val store = CheckoutSessionStore(InMemoryCheckoutStorage())
        val categories = listOf(
            VehicleCategoryDto(id = "cat-std-id", code = "E_RICKSHAW_STANDARD", name = "Standard", description = null, capacity = 4)
        )
        var capturedEstimateReq: FareEstimateRequest? = null
        var capturedSchedulePayload: Map<String, Any>? = null

        val schedRes = RiderRepository.scheduleRideBookingInternal(
            pickup = RiderRepository.bookingDraft.value.pickupAddress,
            dest = RiderRepository.bookingDraft.value.destinationAddress,
            pickupTimeIso = "2026-12-03T07:30:00Z",
            categoriesProvider = { categories },
            categoriesFetcher = { Result.success(categories) },
            estimateFetcher = { req ->
                capturedEstimateReq = req
                Response.success(
                    FareEstimateDetailDto(
                        estimateId = "est-sched-1",
                        distanceKm = 12.5,
                        estimatedDurationMinutes = 30.0,
                        estimatedFareCents = 15000,
                        estimatedFareRupees = 150.0
                    )
                )
            },
            userIdProvider = { "rider-sched" },
            sessionStore = store
        ) { payload, _ ->
            capturedSchedulePayload = payload
            Response.success(mapOf("id" to "sched-ride-1", "status" to "SCHEDULED"))
        }

        assertTrue(schedRes.isSuccess)
        assertEquals(25.6200, capturedEstimateReq!!.pickupLatitude, 1e-6)
        assertEquals(85.1400, capturedEstimateReq!!.pickupLongitude, 1e-6)
        assertEquals(25.6200, capturedSchedulePayload!!["pickup_latitude"])
        assertEquals(85.1400, capturedSchedulePayload!!["pickup_longitude"])
        assertEquals("Selected Station Gate, Patna", capturedSchedulePayload!!["pickup_address"])

        // Guest booking uses the exact same selected pickup coordinates with bookingForSelf = false
        var capturedGuestReq: RideBookingRequest? = null
        val guestRes = RiderRepository.createRideBookingInternal(
            pickupAddress = RiderRepository.bookingDraft.value.pickupAddress,
            destinationAddress = RiderRepository.bookingDraft.value.destinationAddress,
            categoryId = "cat-std-id",
            pickupLat = RiderRepository.bookingDraft.value.pickupLat,
            pickupLng = RiderRepository.bookingDraft.value.pickupLng,
            destLat = RiderRepository.bookingDraft.value.destinationLat,
            destLng = RiderRepository.bookingDraft.value.destinationLng,
            bookingForSelf = false,
            passengerName = "Ramesh Kumar",
            passengerPhone = "+919876543210",
            userIdProvider = { "rider-sched" },
            sessionStore = store,
            onRideCreated = null
        ) { req, _ ->
            capturedGuestReq = req
            Response.success(
                ActiveRideDto(
                    id = "guest-ride-1",
                    status = "REQUESTED",
                    pickupAddress = req.pickupAddress,
                    destinationAddress = req.destinationAddress
                )
            )
        }
        assertTrue(guestRes.isSuccess)
        assertFalse(capturedGuestReq!!.bookingForSelf)
        assertEquals(25.6200, capturedGuestReq!!.pickupLatitude, 1e-6)
        assertEquals(85.1400, capturedGuestReq!!.pickupLongitude, 1e-6)
        assertEquals("Selected Station Gate, Patna", capturedGuestReq!!.pickupAddress)
    }
}
