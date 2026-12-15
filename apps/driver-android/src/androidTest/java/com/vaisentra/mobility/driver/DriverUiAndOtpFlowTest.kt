package com.vaisentra.mobility.driver

import android.content.res.Configuration
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.vaisentra.mobility.driver.BuildConfig
import com.vaisentra.mobility.driver.components.DriverMapboxLiveView
import com.vaisentra.mobility.driver.data.DriverMapboxTokenAndErrorEvaluator
import com.vaisentra.mobility.driver.data.DriverNetworkClient
import com.vaisentra.mobility.driver.data.DriverRepository
import kotlinx.coroutines.runBlocking
import com.vaisentra.mobility.driver.feature.auth.DriverGoLoginScreen
import com.vaisentra.mobility.driver.feature.auth.PilotLoginScreen
import com.vaisentra.mobility.driver.feature.auth.PilotProfileScreen
import com.vaisentra.mobility.driver.feature.auth.PilotOtpScreen
import com.vaisentra.mobility.driver.navigation.DriverScreen
import com.vaisentra.mobility.driver.navigation.resolveStartRoute
import com.vaisentra.mobility.driver.feature.duty.ShiftStartScreen
import com.vaisentra.mobility.driver.theme.DriverGoTheme
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
class DriverUiAndOtpFlowTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private var serverSocket: ServerSocket? = null
    private var serverThread: Thread? = null
    private val running = AtomicBoolean(false)
    private val otpSendCalls = AtomicInteger(0)
    @Volatile private var mockDriverApprovalStatus = "APPROVED"
    private var originalBaseUrl: String = ""

    @Before
    fun setUp() {
        val ctx = InstrumentationRegistry.getInstrumentation().targetContext
        DriverNetworkClient.init(ctx)
        originalBaseUrl = DriverNetworkClient.baseUrl
        DriverRepository.clearOtpCooldownsForTests()
        DriverRepository.setShiftActive(false)
        otpSendCalls.set(0)
        mockDriverApprovalStatus = "APPROVED"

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
                        path.contains("/api/v1/drivers/profile") ->
                            """{"approval_status":"$mockDriverApprovalStatus"}"""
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
        DriverNetworkClient.baseUrl = "http://127.0.0.1:${ss.localPort}/"
    }

    @After
    fun tearDown() {
        running.set(false)
        try { serverSocket?.close() } catch (_: Throwable) {}
        DriverNetworkClient.baseUrl = originalBaseUrl
        DriverRepository.clearOtpCooldownsForTests()
    }

    @Test
    fun driverLogin_horizontalTextFitsWithinScreenBounds() {
        composeRule.setContent {
            DriverGoTheme {
                DriverGoLoginScreen(
                    onNextClick = {},
                    onPasswordLoginClick = { _, _ -> },
                    onForgotPasswordClick = {},
                    onRegisterClick = {}
                )
            }
        }
        val nextLabel = InstrumentationRegistry.getInstrumentation().targetContext
            .getString(com.vaisentra.mobility.driver.R.string.next_button_text)
        val rootBounds = composeRule.onRoot().getUnclippedBoundsInRoot()
        listOf("DriverGo", nextLabel, "Login with Password", "Forgot PIN / Password?", "New Pilot? Register with Vehicle Category →").forEach { text ->
            val node = composeRule.onNodeWithText(text)
            node.assertIsDisplayed()
            val b = node.getUnclippedBoundsInRoot()
            assertTrue("$text overflows horizontally: $b vs $rootBounds", b.right <= rootBounds.right + 1.dp)
        }
    }

    @Test
    fun driverOtpFlow_locksVerificationScreenAndRestoresPersistedPhoneAfterProcessCacheReload() {
        DriverNetworkClient.clearAuthToken()
        composeRule.setContent {
            DriverGoTheme {
                var screen by remember { mutableStateOf("auth_login") }
                if (screen == "auth_login") PilotLoginScreen(onNavigate = { screen = it })
                else PilotOtpScreen(onNavigate = { screen = it })
            }
        }
        val nextLabel = InstrumentationRegistry.getInstrumentation().targetContext
            .getString(com.vaisentra.mobility.driver.R.string.next_button_text)
        composeRule.onNodeWithText("98765 43210").performTextInput("9876543210")
        composeRule.onNodeWithText(nextLabel).performClick()
        composeRule.waitUntil(45000) {
            otpSendCalls.get() == 1
        }
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Verification code").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("Verification code").assertIsDisplayed()
        assertEquals(1, otpSendCalls.get())
        DriverRepository.pendingAuthPhone = ""
        DriverNetworkClient.reloadPendingOtpStateForTesting()
        assertEquals("+919876543210", DriverRepository.pendingOtpPhone)
        assertEquals(DriverScreen.PILOT_OTP, resolveStartRoute())
        assertTrue(composeRule.onAllNodesWithText("←").fetchSemanticsNodes().isEmpty())
        composeRule.onNodeWithText("Change number").assertIsDisplayed().performClick()
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("DriverGo").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals("", DriverRepository.pendingOtpPhone)
        assertEquals(DriverScreen.PILOT_LOGIN, resolveStartRoute())
    }

    @Test
    fun shiftStart_hasNoVirtualBackButtonAndDoesNotMutateShift() {
        var navigatedTo: String? = null
        composeRule.setContent {
            DriverGoTheme { ShiftStartScreen(onNavigate = { navigatedTo = it }) }
        }
        assertTrue(composeRule.onAllNodesWithText("←").fetchSemanticsNodes().isEmpty())
        assertEquals(null, navigatedTo)
        assertFalse("Back button must not activate shift!", DriverRepository.isShiftActive.value)
    }

    @Test
    fun shiftStart_pendingKycNavigatesToDashboardWithoutMutatingShift() {
        mockDriverApprovalStatus = "PENDING"
        var navigatedTo: String? = null
        composeRule.setContent {
            DriverGoTheme { ShiftStartScreen(onNavigate = { navigatedTo = it }) }
        }
        composeRule.waitUntil(45000) { navigatedTo == "duty_dashboard" }
        assertEquals("duty_dashboard", navigatedTo)
        assertFalse("Pending KYC must never activate a shift!", DriverRepository.isShiftActive.value)
    }

    @Test
    fun compactDriverProfile_keepsLongDetailRowsHorizontal() {
        composeRule.setContent {
            val compactConfiguration = Configuration(LocalConfiguration.current).apply {
                screenWidthDp = 320
                screenHeightDp = 720
            }
            CompositionLocalProvider(LocalConfiguration provides compactConfiguration) {
                DriverGoTheme {
                    Box(modifier = Modifier.width(320.dp).height(720.dp)) {
                        PilotProfileScreen(onNavigate = {})
                    }
                }
            }
        }
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Commercial Driving License").fetchSemanticsNodes().isNotEmpty()
        }
        val labelBounds = composeRule.onNodeWithText("Commercial Driving License").getUnclippedBoundsInRoot()
        val valueBounds = composeRule.onNodeWithText("Pending verification").getUnclippedBoundsInRoot()
        assertTrue(valueBounds.left > labelBounds.left)
        assertTrue(labelBounds.top < valueBounds.bottom && valueBounds.top < labelBounds.bottom)
        assertTrue(valueBounds.right <= 321.dp)
    }

    @Test
    fun driverMapboxLiveView_rendersStyleAndVectorTilesWithHttp200OnDevice() {
        val token = BuildConfig.MAPBOX_PUBLIC_TOKEN.trim()
        assertFalse(DriverMapboxTokenAndErrorEvaluator.isSecretToken(token))
        assertTrue(DriverMapboxTokenAndErrorEvaluator.isValidPublicToken(token))

        val liveCheck = runBlocking {
            DriverRepository.verifyMapboxAccess(styleUri = "mapbox://styles/mapbox/dark-v11", forceRefresh = false)
        }
        assertTrue("Driver style & vector tile check must succeed (200), got: $liveCheck", liveCheck.isReady)
        assertEquals(200, liveCheck.styleHttpCode)
        assertEquals(200, liveCheck.tileHttpCode)

        val beforeRenderCount = DriverRepository.mapboxTilesRenderedCount.value
        composeRule.setContent {
            DriverGoTheme {
                Box(modifier = Modifier.fillMaxSize()) {
                    DriverMapboxLiveView(
                        driverLat = 25.6093,
                        driverLng = 85.1376,
                        targetLat = 25.5615,
                        targetLng = 85.0441,
                        targetLabel = "AIIMS Patna",
                        isNavigating = false
                    )
                }
            }
        }

        composeRule.waitUntil(35000) {
            DriverRepository.mapboxTilesRenderedCount.value > beforeRenderCount
        }
        assertTrue(
            "Driver Retry Map error overlay must not be displayed after live MapLoaded event",
            composeRule.onAllNodesWithText("Retry Map").fetchSemanticsNodes().isEmpty()
        )
    }

}
