package com.vaisentra.mobility.driver.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverOfferSyncTest {

    private fun sampleOffer(rideId: String = "ride-offer-1"): DispatchOfferDto {
        return DispatchOfferDto(
            rideId = rideId,
            assignmentId = "assign-$rideId",
            passengerName = "Aarav",
            pickupAddress = "Connaught Place",
            destinationAddress = "India Gate",
            vehicleCategory = "Standard E-Rickshaw",
            distanceKm = 2.4,
            estimatedFareCents = 4500L,
            estimatedDriverEarningsCents = 4000L,
            paymentMode = "CASH",
            expiresAt = "2026-12-03T12:00:00Z",
            timeoutSeconds = 20
        )
    }

    @Test
    fun `resolveOffersPollState_preserves_live_ws_offer_across_transient_poll_error`() {
        val liveOffer = sampleOffer("ride-live-ws")
        val resolved = DriverRepository.resolveOffersPollState(
            currentOffer = liveOffer,
            isSuccess = false,
            body = null
        )
        assertEquals(liveOffer, resolved)
    }

    @Test
    fun `resolveOffersPollState_updates_or_clears_when_authoritative_poll_succeeds`() {
        val liveOffer = sampleOffer("ride-old")
        val emptyPoll = DriverRepository.resolveOffersPollState(
            currentOffer = liveOffer,
            isSuccess = true,
            body = emptyList()
        )
        assertNull(emptyPoll)

        val newerOffer = sampleOffer("ride-new")
        val updatedPoll = DriverRepository.resolveOffersPollState(
            currentOffer = liveOffer,
            isSuccess = true,
            body = listOf(newerOffer)
        )
        assertEquals(newerOffer, updatedPoll)
    }

    @Test
    fun `resolveOfferExpiryState_clears_only_the_matching_expired_assignment`() {
        val current = sampleOffer("ride-current")

        assertNull(
            DriverRepository.resolveOfferExpiryState(
                currentOffer = current,
                expiredRideId = "ride-current",
                expiredAssignmentId = "assign-ride-current"
            )
        )
        assertEquals(
            current,
            DriverRepository.resolveOfferExpiryState(
                currentOffer = current,
                expiredRideId = "ride-current",
                expiredAssignmentId = "different-assignment"
            )
        )
        assertEquals(
            current,
            DriverRepository.resolveOfferExpiryState(
                currentOffer = current,
                expiredRideId = "another-ride",
                expiredAssignmentId = "assign-another-ride"
            )
        )
    }

    @Test
    fun `shouldClearOfferOnAcceptFailure_only_clears_terminal_offer_errors`() {
        assertTrue(DriverRepository.shouldClearOfferOnAcceptFailure(404))
        assertTrue(DriverRepository.shouldClearOfferOnAcceptFailure(409))
        assertTrue(DriverRepository.shouldClearOfferOnAcceptFailure(410))
        assertFalse(DriverRepository.shouldClearOfferOnAcceptFailure(500))
        assertFalse(DriverRepository.shouldClearOfferOnAcceptFailure(503))
    }
}
