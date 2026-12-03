package com.vaisentra.mobility.rider.data

import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class DispatchSearchSyncTest {

    @Test
    fun `triggerDispatchSearchInternal_calls_search_endpoint_and_syncs_active_ride`() = runBlocking {
        var capturedRequest: DispatchSearchRequest? = null
        var syncCalled = false

        val result = RiderRepository.triggerDispatchSearchInternal(
            rideId = "ride-e2e-123",
            maxRings = 4,
            onSyncRide = {
                syncCalled = true
                Result.success(null)
            },
            sender = { req ->
                capturedRequest = req
                Response.success(
                    DispatchSearchResponseDto(
                        rideId = req.rideId,
                        assignmentId = "assign-1",
                        driverId = "drv-1",
                        status = "OFFERED"
                    )
                )
            }
        )

        assertTrue(result.isSuccess)
        assertTrue(syncCalled)
        assertEquals("ride-e2e-123", capturedRequest?.rideId)
        assertEquals(4, capturedRequest?.maxRings)
        assertEquals("OFFERED", result.getOrNull()?.status)
    }

    @Test
    fun `triggerDispatchSearchInternal_syncs_ride_and_surfaces_http_failure`() = runBlocking {
        var syncCalled = false
        val errorBody = """{"detail":"Ride has expired"}"""
            .toResponseBody("application/json".toMediaType())

        val result = RiderRepository.triggerDispatchSearchInternal(
            rideId = "ride-expired-1",
            onSyncRide = {
                syncCalled = true
                Result.success(null)
            },
            sender = { Response.error(409, errorBody) }
        )

        assertTrue(syncCalled)
        assertTrue(result.isFailure)
        assertTrue(result.exceptionOrNull()?.message?.contains("Ride has expired") == true)
    }

    @Test
    fun `triggerDispatchSearchInternal_rejects_blank_ride_id`() = runBlocking {
        val result = RiderRepository.triggerDispatchSearchInternal(
            rideId = "   ",
            sender = { error("Should not invoke sender for blank ride ID") }
        )

        assertTrue(result.isFailure)
    }
}
