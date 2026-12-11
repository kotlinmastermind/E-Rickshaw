package com.vaisentra.mobility.rider.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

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
}
