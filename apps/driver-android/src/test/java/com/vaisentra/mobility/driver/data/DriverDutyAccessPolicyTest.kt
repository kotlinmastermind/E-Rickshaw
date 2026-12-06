package com.vaisentra.mobility.driver.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverDutyAccessPolicyTest {

    @Test
    fun approvedStatusAllowsDutyCaseInsensitively() {
        assertTrue(DriverDutyAccessPolicy.isApprovedForDuty("APPROVED"))
        assertTrue(DriverDutyAccessPolicy.isApprovedForDuty(" approved "))
    }

    @Test
    fun pendingAndUnknownStatusesFailClosed() {
        listOf<String?>(null, "", " ", "PENDING", "PENDING_VERIFICATION", "REJECTED", "SUSPENDED")
            .forEach { status ->
                assertFalse("Expected $status to remain locked", DriverDutyAccessPolicy.isApprovedForDuty(status))
            }
    }

    @Test
    fun lockedMessageExplainsTheCurrentStatus() {
        assertEquals(
            "Driver KYC status is PENDING. Duty remains locked until Admin approval.",
            DriverDutyAccessPolicy.lockedMessage(" pending ")
        )
        assertTrue(DriverDutyAccessPolicy.lockedMessage(null).contains("UNVERIFIED"))
    }
}
