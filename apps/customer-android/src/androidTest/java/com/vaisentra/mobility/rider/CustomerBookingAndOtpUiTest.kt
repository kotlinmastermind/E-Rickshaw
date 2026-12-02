package com.vaisentra.mobility.rider

import android.content.res.Configuration
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.vaisentra.mobility.rider.data.NetworkClient
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.feature.booking.DestinationSearchScreen
import com.vaisentra.mobility.rider.feature.booking.VehicleFareMatrixScreen
import com.vaisentra.mobility.rider.feature.account.AccountSettingsHubScreen
import com.vaisentra.mobility.rider.feature.onboarding.OtpVerifyScreen
import com.vaisentra.mobility.rider.feature.onboarding.PhoneAuthScreen
import com.vaisentra.mobility.rider.navigation.resolveCustomerStartDestination
import com.vaisentra.mobility.rider.theme.RiderGoTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.ServerSocket
import java.nio.charset.StandardCharsets
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(AndroidJUnit4::class)
class CustomerBookingAndOtpUiTest {

    @get:Rule
    val composeRule = createComposeRule()

    private var serverSocket: ServerSocket? = null
    private var serverThread: Thread? = null
    private val running = AtomicBoolean(false)
    private val otpSendCalls = AtomicInteger(0)
    private val retrieveCalls = AtomicInteger(0)
    private var originalBaseUrl: String = ""
    private var originalMapboxToken: String = ""

    @Before
    fun setUp() {
        val ctx = InstrumentationRegistry.getInstrumentation().targetContext
        NetworkClient.init(ctx)
        originalBaseUrl = NetworkClient.baseUrl
        originalMapboxToken = NetworkClient.mapboxPublicToken
        // Keep UI layout tests deterministic without booting Mapbox native GL on software-rendered CI emulators.
        NetworkClient.mapboxPublicToken = ""
        RiderRepository.clearOtpCooldownStateForTesting()
        otpSendCalls.set(0)
        retrieveCalls.set(0)

        val ss = ServerSocket(0)
        serverSocket = ss
        running.set(true)
        serverThread = Thread {
            while (running.get()) {
                try {
                    val sock = ss.accept()
                    val reader = BufferedReader(InputStreamReader(sock.getInputStream(), StandardCharsets.UTF_8))
                    val reqLine = reader.readLine() ?: ""
                    var contentLength = 0
                    while (true) {
                        val h = reader.readLine() ?: break
                        if (h.isEmpty()) break
                        if (h.lowercase().startsWith("content-length:")) {
                            contentLength = h.substringAfter(":").trim().toIntOrNull() ?: 0
                        }
                    }
                    if (contentLength > 0) {
                        val buf = CharArray(contentLength)
                        var read = 0
                        while (read < contentLength) {
                            val r = reader.read(buf, read, contentLength - read)
                            if (r <= 0) break
                            read += r
                        }
                    }
                    val path = reqLine.split(" ").getOrNull(1) ?: "/"
                    val jsonBody = when {
                        path.contains("/api/v1/auth/otp/send") || path.contains("/api/v1/auth/otp/request") -> {
                            otpSendCalls.incrementAndGet()
                            """{"status":"OTP_SENT","message":"OTP sent","resend_cooldown_seconds":60}"""
                        }
                        path.contains("/api/v1/location/search/suggest") -> {
                            """{"results":[{"id":"vp_aiims_patna","mapbox_id":"mbx_aiims_1","name":"AIIMS Patna","full_address":"All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507","latitude":25.5615,"longitude":85.0441,"place_type":"HOSPITAL","category":"hospital","pincode":"801507","city":"Patna","provider":"verified_places","is_verified":true,"requires_retrieve":true,"distance_km":4.2}],"count":1,"session_token":"test-session"}"""
                        }
                        path.contains("/api/v1/location/search/retrieve") -> {
                            retrieveCalls.incrementAndGet()
                            """{"id":"vp_aiims_patna","mapbox_id":"mbx_aiims_1","name":"AIIMS Patna","full_address":"All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507","latitude":25.5615,"longitude":85.0441,"place_type":"HOSPITAL","category":"hospital","pincode":"801507","city":"Patna","provider":"mapbox_search_box","is_verified":true,"requires_retrieve":false}"""
                        }
                        path.contains("/api/v1/location/route-preview") -> {
                            """{"success":true,"distance_km":4.8,"duration_minutes":14.0,"points":[{"latitude":25.6093,"longitude":85.1376},{"latitude":25.5850,"longitude":85.0900},{"latitude":25.5615,"longitude":85.0441}],"polyline":"","provider":"mapbox"}"""
                        }
                        path.contains("/api/v1/fares/compare") -> {
                            """[
                                {"category_id":"cat_std","code":"E_RICKSHAW_STANDARD","name":"Standard E-Rickshaw","capacity":4,"description":"Zero-emission neighborhood ride","icon_url":"","estimate":{"estimate_id":"est_std","distance_km":4.8,"estimated_duration_minutes":14.0,"estimated_fare_cents":4500,"estimated_fare_rupees":45.0,"base_fare_rupees":15.0,"surge_multiplier":1.0,"currency":"INR"}},
                                {"category_id":"cat_share","code":"E_RICKSHAW_SHARE","name":"Shared E-Rickshaw","capacity":4,"description":"Budget shared seat","icon_url":"","estimate":{"estimate_id":"est_share","distance_km":4.8,"estimated_duration_minutes":18.0,"estimated_fare_cents":2500,"estimated_fare_rupees":25.0,"base_fare_rupees":10.0,"surge_multiplier":1.0,"currency":"INR"}},
                                {"category_id":"cat_auto","code":"E_AUTO","name":"High-Speed Electric Auto","capacity":3,"description":"Fast city auto","icon_url":"","estimate":{"estimate_id":"est_auto","distance_km":4.8,"estimated_duration_minutes":12.0,"estimated_fare_cents":6500,"estimated_fare_rupees":65.0,"base_fare_rupees":20.0,"surge_multiplier":1.0,"currency":"INR"}},
                                {"category_id":"cat_cargo","code":"E_CARGO_LOADER","name":"E-Loader Cargo","capacity":2,"description":"Heavy parcel carrier","icon_url":"","estimate":{"estimate_id":"est_cargo","distance_km":4.8,"estimated_duration_minutes":20.0,"estimated_fare_cents":9500,"estimated_fare_rupees":95.0,"base_fare_rupees":35.0,"surge_multiplier":1.0,"currency":"INR"}}
                            ]"""
                        }
                        path.contains("/api/v1/auth/me") -> {
                            """{"id":"user_test_1","phone_number":"+919876543210","email":null,"full_name":"Test Rider","role":"customer","has_pin":false,"has_passkey":false,"biometric_enabled":false}"""
                        }
                        path.contains("/api/v1/safety/contacts") -> """[]"""
                        path.contains("/api/v1/user/trusted-devices") -> """[]"""
                        path.contains("/api/v1/corporate/accounts/me") -> """{"status":"NONE"}"""
                        path.contains("/api/v1/location/config") -> """{"mapbox_public_token":""}"""
                        else -> """{}"""
                    }
                    val bytes = jsonBody.toByteArray(StandardCharsets.UTF_8)
                    val resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                    val out = sock.getOutputStream()
                    out.write(resp.toByteArray(StandardCharsets.US_ASCII))
                    out.write(bytes)
                    out.flush()
                    sock.close()
                } catch (_: Throwable) {
                }
            }
        }.apply { isDaemon = true; start() }
        NetworkClient.baseUrl = "http://127.0.0.1:${ss.localPort}/"
    }

    @After
    fun tearDown() {
        running.set(false)
        try { serverSocket?.close() } catch (_: Throwable) {}
        NetworkClient.baseUrl = originalBaseUrl
        NetworkClient.mapboxPublicToken = originalMapboxToken
        RiderRepository.clearOtpCooldownStateForTesting()
    }

    @Test
    fun otpFlow_locksVerificationScreenAndRestoresPersistedPhoneAfterProcessCacheReload() {
        NetworkClient.clearAuthToken()
        composeRule.setContent {
            RiderGoTheme {
                var step by remember { mutableStateOf("auth_phone") }
                var phone by remember { mutableStateOf("") }
                if (step == "auth_phone") {
                    PhoneAuthScreen(
                        onNavigate = { step = it },
                        onOtpSent = { entered ->
                            phone = entered
                            step = "auth_otp"
                        },
                        requestOtp = { enteredPhone ->
                            RiderRepository.pendingOtpPhone = enteredPhone
                            NetworkClient.savePendingOtpCooldownSeconds(enteredPhone, 60)
                            otpSendCalls.incrementAndGet()
                            Result.success(
                                com.vaisentra.mobility.rider.data.OtpResponse(
                                    message = "OTP sent",
                                    resendCooldownSeconds = 60
                                )
                            )
                        }
                    )
                } else {
                    OtpVerifyScreen(
                        phone = phone,
                        onNavigate = { step = it }
                    )
                }
            }
        }
        composeRule.onNodeWithText("+91 XXXXX XXXXX").performTextInput("9876543210")
        composeRule.onNodeWithText("Send 6-Digit OTP").performClick()
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Verification Code").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(1, otpSendCalls.get())
        NetworkClient.reloadPendingOtpStateForTesting()
        assertEquals("+919876543210", RiderRepository.pendingOtpPhone)
        assertEquals("auth_otp", resolveCustomerStartDestination())
        assertTrue(
            "OTP screen must not expose a Back control",
            composeRule.onAllNodesWithText("←").fetchSemanticsNodes().isEmpty()
        )
        composeRule.onNodeWithText("Change number").assertIsDisplayed().performClick()
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Send 6-Digit OTP").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals("", RiderRepository.pendingOtpPhone)
        assertEquals("auth_phone", resolveCustomerStartDestination())
    }

    @Test
    fun compactCustomerProfile_keepsContactRowsHorizontalAndWithinBounds() {
        composeRule.setContent {
            val compactConfiguration = Configuration(LocalConfiguration.current).apply {
                screenWidthDp = 320
                screenHeightDp = 720
            }
            CompositionLocalProvider(LocalConfiguration provides compactConfiguration) {
                RiderGoTheme {
                    Box(modifier = Modifier.width(320.dp).height(720.dp)) {
                        AccountSettingsHubScreen(onNavigate = {})
                    }
                }
            }
        }
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Email Address").fetchSemanticsNodes().isNotEmpty()
        }
        val labelBounds = composeRule.onNodeWithText("Email Address").getUnclippedBoundsInRoot()
        val valueBounds = composeRule.onNodeWithText("Not Linked").getUnclippedBoundsInRoot()
        assertTrue(valueBounds.left > labelBounds.left)
        assertTrue(labelBounds.top < valueBounds.bottom && valueBounds.top < labelBounds.bottom)
        assertTrue(valueBounds.right <= 321.dp)
    }

    @Test
    fun destinationSearch_opensBottomUpVehicleSelectionSheet_withHorizontalNonClippedText() {
        RiderRepository.updatePickupLocation(25.6093, 85.1376, "Patna Junction")
        composeRule.setContent {
            RiderGoTheme {
                Box(modifier = Modifier.fillMaxSize().testTag("fare_matrix_test_root")) {
                    var screen by remember { mutableStateOf("search") }
                    if (screen == "search") {
                        DestinationSearchScreen(onNavigate = { screen = it })
                    } else {
                        VehicleFareMatrixScreen(onNavigate = { screen = it })
                    }
                }
            }
        }

        composeRule.onNodeWithText("Enter drop landmark, village, hospital, pincode...").performTextInput("AIIMS Patna")
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507").onFirst().performClick()

        // Wait for retrieve + fare_matrix transition & bottom-up vehicle sheet items
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Standard E-Rickshaw").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(1, retrieveCalls.get())

        val rootBounds = composeRule.onNodeWithTag("fare_matrix_test_root").getUnclippedBoundsInRoot()
        listOf("Standard E-Rickshaw", "Shared E-Rickshaw", "LIVE FARE", "SELECTED", "Apply Promo →").forEach { label ->
            val node = composeRule.onAllNodesWithText(label).onFirst()
            node.assertIsDisplayed()
            val b = node.getUnclippedBoundsInRoot()
            assertTrue("$label left out of bounds: $b", b.left >= (-1).dp)
            assertTrue("$label right overflows screen (${rootBounds.right}): $b", b.right <= rootBounds.right + 1.dp)
            assertTrue("$label bottom overflows screen (${rootBounds.bottom}): $b", b.bottom <= rootBounds.bottom + 1.dp)
        }
    }
}
