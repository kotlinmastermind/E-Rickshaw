package com.vaisentra.mobility.rider.data

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class NoFakeFallbackDataTest {

    @Test
    fun `loyaltySummaryDtoDefaultsHaveNoFabricatedStatsOrPromo`() {
        val dto = LoyaltySummaryDto()
        assertEquals("", dto.tierName)
        assertEquals(0, dto.pointsBalance)
        assertEquals(0.0, dto.co2OffsetKg, 1e-6)
        assertEquals("", dto.referralCode)
    }

    @Test
    fun `validatePromoRejectsNonPositiveFareWithoutCallingBackend`() = runBlocking {
        val zeroResult = RiderRepository.validatePromo("TESTCODE", 0)
        assertTrue(zeroResult.isFailure)

        val negativeResult = RiderRepository.validatePromo("TESTCODE", -50)
        assertTrue(negativeResult.isFailure)
    }

    @Test
    fun `applyValidatedPromoStoresNormalizedCodeAndForwardsInBookingRequest`() = runBlocking {
        RiderRepository.clearPromo()
        RiderRepository.updateQuotedFare(85.0)
        RiderRepository.applyValidatedPromo("  save20 ", 20.0)

        val draft = RiderRepository.bookingDraft.value
        assertEquals("SAVE20", draft.promoCode)
        assertEquals(20.0, draft.promoDiscountRupees ?: 0.0, 1e-6)
        assertEquals(85.0, draft.quotedFareRupees ?: 0.0, 1e-6)

        var capturedReq: RideBookingRequest? = null
        val store = CheckoutSessionStore(object : CheckoutStorage {
            private val map = mutableMapOf<String, String>()
            override fun readString(key: String): String? = map[key]
            override fun writeString(key: String, value: String?) {
                if (value == null) map.remove(key) else map[key] = value
            }
        })

        val res = RiderRepository.createRideBookingInternal(
            pickupAddress = "Patna Junction",
            destinationAddress = "Gandhi Maidan",
            categoryId = "cat-1",
            estimateId = "est-1",
            pickupLat = 25.6039,
            pickupLng = 85.1376,
            destLat = 25.6207,
            destLng = 85.1419,
            userIdProvider = { "cust-1" },
            sessionStore = store,
            onRideCreated = null,
            sender = { req, _ ->
                capturedReq = req
                Response.success(
                    ActiveRideDto(
                        id = "ride-1",
                        status = "REQUESTED",
                        pickupAddress = req.pickupAddress,
                        destinationAddress = req.destinationAddress,
                        totalFareCents = 6500
                    )
                )
            }
        )

        assertTrue(res.isSuccess)
        assertEquals("SAVE20", capturedReq?.promoCode)

        RiderRepository.clearPromo()
        RiderRepository.updateQuotedFare(null)
        assertNull(RiderRepository.bookingDraft.value.promoCode)
        assertNull(RiderRepository.bookingDraft.value.promoDiscountRupees)
    }
}
