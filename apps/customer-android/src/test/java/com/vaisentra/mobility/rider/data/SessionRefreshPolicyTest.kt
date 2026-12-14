package com.vaisentra.mobility.rider.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionRefreshPolicyTest {
    @Test
    fun `only explicit invalid credential responses clear the mobile session`() {
        assertTrue(isTerminalTokenRefreshStatus(400))
        assertTrue(isTerminalTokenRefreshStatus(401))
        assertTrue(isTerminalTokenRefreshStatus(403))
        assertFalse(isTerminalTokenRefreshStatus(408))
        assertFalse(isTerminalTokenRefreshStatus(409))
        assertFalse(isTerminalTokenRefreshStatus(429))
        assertFalse(isTerminalTokenRefreshStatus(500))
        assertFalse(isTerminalTokenRefreshStatus(503))
    }
}
