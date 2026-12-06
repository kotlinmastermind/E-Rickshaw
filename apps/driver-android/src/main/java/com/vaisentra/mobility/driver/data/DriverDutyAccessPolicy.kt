package com.vaisentra.mobility.driver.data

/**
 * Keeps shift operations restricted to drivers whose current server profile is approved.
 * Missing, blank, and non-approved statuses must fail closed.
 */
internal object DriverDutyAccessPolicy {
    fun isApprovedForDuty(approvalStatus: String?): Boolean =
        approvalStatus?.trim()?.equals("APPROVED", ignoreCase = true) == true

    fun lockedMessage(approvalStatus: String?): String {
        val status = approvalStatus?.trim()?.uppercase()?.ifBlank { "UNVERIFIED" } ?: "UNVERIFIED"
        return "Driver KYC status is $status. Duty remains locked until Admin approval."
    }
}
