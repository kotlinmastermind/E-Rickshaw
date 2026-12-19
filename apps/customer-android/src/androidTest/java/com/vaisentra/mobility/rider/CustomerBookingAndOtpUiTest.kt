package com.vaisentra.mobility.rider

import android.Manifest
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Build
import androidx.core.content.ContextCompat
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.compose.ui.test.swipeUp
import androidx.compose.ui.unit.dp
import androidx.test.espresso.Espresso
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.vaisentra.mobility.rider.components.MapboxLiveView
import com.vaisentra.mobility.rider.data.MapboxErrorKind
import com.vaisentra.mobility.rider.data.MapboxTokenAndErrorEvaluator
import com.vaisentra.mobility.rider.data.NetworkClient
import com.vaisentra.mobility.rider.data.PickupSource
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.feature.booking.DestinationSearchScreen
import com.vaisentra.mobility.rider.feature.booking.MapHomeScreen
import com.vaisentra.mobility.rider.feature.booking.PickupSelectionScreen
import com.vaisentra.mobility.rider.feature.booking.VehicleFareMatrixScreen
import kotlinx.coroutines.runBlocking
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
import java.net.Socket
import java.nio.charset.StandardCharsets
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(AndroidJUnit4::class)
class CustomerBookingAndOtpUiTest {

    @get:Rule
    val composeRule = createComposeRule()

    private var serverSocket: ServerSocket? = null
    private var serverThread: Thread? = null
    private var requestExecutor: ExecutorService? = null
    private val running = AtomicBoolean(false)
    private val otpSendCalls = AtomicInteger(0)
    private val retrieveCalls = AtomicInteger(0)
    private val vehicleCategoryFetchCalls = AtomicInteger(0)
    private val routePreviewCalls = AtomicInteger(0)
    private val fareCompareCalls = AtomicInteger(0)
    private var originalBaseUrl: String = ""
    private var originalMapboxToken: String = ""

    @Before
    fun setUp() {
        val ctx = InstrumentationRegistry.getInstrumentation().targetContext
        grantLocationPermissions(ctx)
        NetworkClient.init(ctx)
        originalBaseUrl = NetworkClient.baseUrl
        originalMapboxToken = NetworkClient.mapboxPublicToken
        // Keep UI layout tests deterministic without booting Mapbox native GL on software-rendered CI emulators.
        NetworkClient.mapboxPublicToken = ""
        RiderRepository.clearOtpCooldownStateForTesting()
        otpSendCalls.set(0)
        retrieveCalls.set(0)
        vehicleCategoryFetchCalls.set(0)
        routePreviewCalls.set(0)
        fareCompareCalls.set(0)

        val ss = ServerSocket(0)
        serverSocket = ss
        val executor = Executors.newCachedThreadPool()
        requestExecutor = executor
        running.set(true)
        serverThread = Thread {
            while (running.get()) {
                try {
                    val sock: Socket = ss.accept()
                    executor.execute {
                        try {
                            sock.soTimeout = 5000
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
                                path.contains("/api/v1/vehicles/categories") -> {
                                    vehicleCategoryFetchCalls.incrementAndGet()
                                    """[{"id":"cat_std","code":"E_RICKSHAW_STANDARD","name":"Standard E-Rickshaw","description":"Standard local passenger vehicle","capacity":4,"is_electric":true,"icon_url":null}]"""
                                }
                                path.contains("/api/v1/fares/rules") -> """[]"""
                                path.contains("/api/v1/location/search/suggest") -> {
                                    """{"results":[{"id":"vp_aiims_patna","mapbox_id":"mbx_aiims_1","name":"AIIMS Patna","full_address":"All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507","latitude":25.5615,"longitude":85.0441,"place_type":"HOSPITAL","category":"hospital","pincode":"801507","city":"Patna","provider":"verified_places","is_verified":true,"requires_retrieve":true,"distance_km":4.2}],"count":1,"session_token":"test-session"}"""
                                }
                                path.contains("/api/v1/location/search/retrieve") -> {
                                    retrieveCalls.incrementAndGet()
                                    """{"id":"vp_aiims_patna","mapbox_id":"mbx_aiims_1","name":"AIIMS Patna","full_address":"All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507","latitude":25.5615,"longitude":85.0441,"place_type":"HOSPITAL","category":"hospital","pincode":"801507","city":"Patna","provider":"mapbox_search_box","is_verified":true,"requires_retrieve":false}"""
                                }
                                path.contains("/api/v1/location/route-preview") -> {
                                    routePreviewCalls.incrementAndGet()
                                    """{"success":true,"distance_km":4.8,"duration_minutes":14.0,"points":[{"latitude":25.6093,"longitude":85.1376},{"latitude":25.5850,"longitude":85.0900},{"latitude":25.5615,"longitude":85.0441}],"polyline":"","provider":"mapbox"}"""
                                }
                                path.contains("/api/v1/fares/compare") -> {
                                    fareCompareCalls.incrementAndGet()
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
                                path.contains("/api/v1/location/reverse") -> """{"address":"All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507"}"""
                                path.contains("/api/v1/vehicles/nearby") -> """{"vehicles":[],"serviceable":true,"count":0}"""
                                path.contains("/styles/v1/") -> """{"version":8,"name":"Dark","sources":{},"layers":[]}"""
                                else -> """{}"""
                            }
                            val isTileForbidden = path.contains("/v4/")
                            val statusLine = if (isTileForbidden) "HTTP/1.1 403 Forbidden" else "HTTP/1.1 200 OK"
                            val payload = if (isTileForbidden) """{"message":"Forbidden"}""" else jsonBody
                            val bytes = payload.toByteArray(StandardCharsets.UTF_8)
                            val resp = "$statusLine\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                            val out = sock.getOutputStream()
                            out.write(resp.toByteArray(StandardCharsets.US_ASCII))
                            out.write(bytes)
                            out.flush()
                            sock.close()
                        } catch (_: Throwable) {
                            try { sock.close() } catch (_: Throwable) {}
                        }
                    }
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
        try { requestExecutor?.shutdownNow() } catch (_: Throwable) {}
        NetworkClient.baseUrl = originalBaseUrl
        NetworkClient.mapboxPublicToken = originalMapboxToken
        RiderRepository.clearOtpCooldownStateForTesting()
    }

    private fun grantLocationPermissions(ctx: android.content.Context) {
        val permissions = listOf(
            Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION
        )
        val uiAutomation = InstrumentationRegistry.getInstrumentation().uiAutomation
        permissions.forEach { permission ->
            if (ContextCompat.checkSelfPermission(ctx, permission) != PackageManager.PERMISSION_GRANTED) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    uiAutomation.grantRuntimePermission(ctx.packageName, permission)
                } else {
                    uiAutomation.executeShellCommand("pm grant ${ctx.packageName} $permission").use { }
                }
            }
        }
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
                        requestOtp = { enteredPhone, _ ->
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
        composeRule.onNodeWithText("10-digit mobile number").performTextInput("9876543210")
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
        assertEquals("splash", resolveCustomerStartDestination())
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
        RiderRepository.resetBookingDraftForTesting()
        RiderRepository.updatePickupLocation(25.6093, 85.1376, "Patna Junction")
        composeRule.setContent {
            RiderGoTheme {
                Box(modifier = Modifier.fillMaxSize().testTag("fare_matrix_test_root")) {
                    var screen by remember { mutableStateOf("search") }
                    // Give each destination a distinct composition identity. The test
                    // host swaps two screens containing LazyColumn; without a key,
                    // Compose 1.6's reusable lazy-item groups can leak across the
                    // conditional branch during navigation.
                    key(screen) {
                        if (screen == "search") {
                            DestinationSearchScreen(onNavigate = { screen = it })
                        } else {
                            // This test is scoped to fare-sheet layout and selection.
                            // Native Mapbox rendering and endpoint access are covered by
                            // customerMapHome_verifiesLiveMapboxEndpointsAndPreservesManualPickupLock.
                            CompositionLocalProvider(LocalInspectionMode provides true) {
                                VehicleFareMatrixScreen(onNavigate = { screen = it })
                            }
                        }
                    }
                }
            }
        }

        composeRule.onNodeWithText("Search shop, chowk, street, lane, mohalla, landmark...").performTextInput("AIIMS Patna")
        Espresso.closeSoftKeyboard()
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507")
            .onFirst()
            .performScrollTo()
            .performClick()

        // Wait for retrieve + fare_matrix transition & bottom-up vehicle sheet items
        composeRule.waitUntil(45000) {
            retrieveCalls.get() >= 1 &&
                fareCompareCalls.get() >= 1 &&
                composeRule.onAllNodesWithText("Standard E-Rickshaw").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(1, retrieveCalls.get())
        composeRule.onAllNodesWithText("Road distance: 4.8 km", substring = true).onFirst().assertIsDisplayed()
        composeRule.onAllNodesWithText("Capacity: 4 passengers", substring = true).onFirst().assertIsDisplayed()
        composeRule.onAllNodesWithText("₹45", substring = true).onFirst().assertIsDisplayed()

        val rootBounds = composeRule.onNodeWithTag("fare_matrix_test_root").getUnclippedBoundsInRoot()
        listOf("Standard E-Rickshaw", "Shared E-Rickshaw", "LIVE FARE", "SELECTED", "Apply Promo →").forEach { label ->
            val node = composeRule.onAllNodesWithText(label).onFirst()
            node.assertIsDisplayed()
            val b = node.getUnclippedBoundsInRoot()
            assertTrue("$label left out of bounds: $b", b.left >= (-1).dp)
            assertTrue("$label right overflows screen (${rootBounds.right}): $b", b.right <= rootBounds.right + 1.dp)
            assertTrue("$label bottom overflows screen (${rootBounds.bottom}): $b", b.bottom <= rootBounds.bottom + 1.dp)
        }

        // First upward swipe expands the compact fare sheet.
        composeRule.onNodeWithContentDescription("Expand fare sheet")
            .performTouchInput { swipeUp() }
        val expandedHandle = composeRule.onNodeWithContentDescription("Collapse fare sheet")
        expandedHandle.assertIsDisplayed()

        // First downward swipe collapses the sheet; it must remain visible.
        expandedHandle.performTouchInput { swipeDown() }
        val compactHandle = composeRule.onNodeWithContentDescription("Expand fare sheet")
        compactHandle.assertIsDisplayed()
        assertTrue(
            "The restore pill must not appear after only one downward swipe",
            composeRule.onAllNodesWithContentDescription("Show vehicle and fares")
                .fetchSemanticsNodes().isEmpty()
        )

        // Second downward swipe hides the compact sheet and exposes the restore pill.
        compactHandle.performTouchInput { swipeDown() }
        val restoreSheet = composeRule.onNodeWithContentDescription("Show vehicle and fares")
        restoreSheet.assertIsDisplayed()

        // Swiping the restore pill upward reopens the sheet expanded.
        restoreSheet.performTouchInput { swipeUp() }
        val expandedAfterSwipeRestore =
            composeRule.onNodeWithContentDescription("Collapse fare sheet")
        expandedAfterSwipeRestore.assertIsDisplayed()

        // The same two-step downward sequence works after swipe-to-restore.
        expandedAfterSwipeRestore.performTouchInput { swipeDown() }
        val compactAfterSwipeRestore =
            composeRule.onNodeWithContentDescription("Expand fare sheet")
        compactAfterSwipeRestore.assertIsDisplayed()
        compactAfterSwipeRestore.performTouchInput { swipeDown() }
        val restoreAfterSecondHide =
            composeRule.onNodeWithContentDescription("Show vehicle and fares")
        restoreAfterSecondHide.assertIsDisplayed()

        // Tapping the restore pill reopens compactly; tapping the handle expands it.
        restoreAfterSecondHide.performClick()
        val compactAfterTapRestore =
            composeRule.onNodeWithContentDescription("Expand fare sheet")
        compactAfterTapRestore.assertIsDisplayed()
        compactAfterTapRestore.performClick()
        composeRule.onNodeWithContentDescription("Collapse fare sheet").assertIsDisplayed()
    }

    @Test
    fun pickupSearch_previewsOnMapAndRequiresConfirmBeforeSaving() {
        RiderRepository.updatePickupLocation(25.6093, 85.1376, "Patna Junction", PickupSource.CURRENT_LOCATION)
        var exitedPicker = false
        composeRule.setContent {
            RiderGoTheme {
                PickupSelectionScreen(
                    initialMode = "SEARCH",
                    onBack = { exitedPicker = true },
                    onNavigate = {}
                )
            }
        }

        composeRule.onNodeWithText("Search pickup address, landmark, road, village, city...")
            .performTextInput("AIIMS Patna")
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507")
                .fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onAllNodesWithText("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507")
            .onFirst()
            .performClick()

        // Must enter confirmation preview first without mutating confirmed pickup before Confirm Pickup click
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("Confirm Pickup").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(PickupSource.CURRENT_LOCATION, RiderRepository.bookingDraft.value.pickupSource)
        assertEquals("Patna Junction", RiderRepository.bookingDraft.value.pickupAddress)

        composeRule.onNodeWithText("Confirm Pickup").performClick()
        composeRule.waitUntil(45000) { exitedPicker }

        val updated = RiderRepository.bookingDraft.value
        assertEquals(PickupSource.SEARCH_RESULT, updated.pickupSource)
        assertEquals("All India Institute of Medical Sciences, Phulwari Sharif, Patna 801507", updated.pickupAddress)
        assertEquals(25.5615, updated.pickupLat, 0.0001)
        assertEquals(85.0441, updated.pickupLng, 0.0001)
    }

    @Test
    fun mapboxRuntimeConfig_neverUsesSecretTokenAndClassifies403TilesFailure() {
        assertTrue(
            "Bundled Mapbox token must never use sk. secret prefix",
            !MapboxTokenAndErrorEvaluator.isSecretToken(originalMapboxToken)
        )
        if (originalMapboxToken.isNotBlank()) {
            assertTrue(
                "Bundled Mapbox token must be a public pk. token",
                MapboxTokenAndErrorEvaluator.isValidPublicToken(originalMapboxToken)
            )
        }
        val state = MapboxTokenAndErrorEvaluator.verifyEndpointAccess(
            token = "pk.runtime_probe_token_valid_prefix"
        ) { targetUrl ->
            val localPath = java.net.URI(targetUrl).let { uri ->
                val q = uri.rawQuery?.let { "?$it" } ?: ""
                "${uri.rawPath}$q"
            }
            val conn = java.net.URL("${NetworkClient.baseUrl.trimEnd('/')}$localPath")
                .openConnection() as java.net.HttpURLConnection
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            val code = conn.responseCode
            val msg = if (code >= 400) conn.errorStream?.bufferedReader()?.readText() else null
            conn.disconnect()
            code to msg
        }
        assertEquals(false, state.isReady)
        assertEquals(200, state.styleHttpCode)
        assertEquals(403, state.tileHttpCode)
        assertEquals(MapboxErrorKind.FORBIDDEN_403, state.classification?.kind)
        assertEquals(403, state.classification?.httpStatusCode)
    }

    @Test
    fun mapHome_hidesVehicleCategoriesUntilPickupAndDestinationAreConfirmed() {
        // RiderRepository is a process-wide singleton; clear prior tests' destination and fare state.
        RiderRepository.resetBookingDraftForTesting()
        RiderRepository.updatePickupLocation(25.6093, 85.1376, "Patna Junction", PickupSource.MAP_PIN)
        var requestedRoute: String? = null
        composeRule.setContent {
            CompositionLocalProvider(LocalInspectionMode provides true) {
                RiderGoTheme {
                    MapHomeScreen(onNavigate = { requestedRoute = it })
                }
            }
        }

        composeRule.waitUntil(45000) {
            vehicleCategoryFetchCalls.get() > 0 &&
                RiderRepository.categories.value.any { it.code == "E_RICKSHAW_STANDARD" }
        }
        composeRule.waitForIdle()
        assertTrue(
            "Vehicle categories must stay hidden until a destination is selected",
            composeRule.onAllNodesWithText("Standard E-Rickshaw").fetchSemanticsNodes().isEmpty()
        )
        composeRule.onNodeWithText("Search Destination").assertIsDisplayed()

        RiderRepository.updateDestination("AIIMS Patna", 25.5615, 85.0441)
        composeRule.waitUntil(45000) {
            composeRule.onAllNodesWithText("View Distance & Fares").fetchSemanticsNodes().isNotEmpty()
        }
        composeRule.onNodeWithText("View Distance & Fares").assertIsDisplayed().performClick()
        assertEquals("fare_matrix", requestedRoute)
        assertTrue(
            "Map Home must not show unpriced category cards",
            composeRule.onAllNodesWithText("Standard E-Rickshaw").fetchSemanticsNodes().isEmpty()
        )
    }

    @Test
    fun customerMapHome_verifiesLiveMapboxEndpointsAndPreservesManualPickupLock() {
        NetworkClient.mapboxPublicToken = originalMapboxToken
        assertTrue(
            "BuildConfig MAPBOX_PUBLIC_TOKEN must be a valid public pk. token",
            MapboxTokenAndErrorEvaluator.isValidPublicToken(originalMapboxToken)
        )
        val liveCheck = runBlocking {
            RiderRepository.verifyMapboxAccess(styleUri = "mapbox://styles/mapbox/dark-v11", forceRefresh = false)
        }
        assertTrue("Expected style=200 & vector tile=200, got: $liveCheck", liveCheck.isReady)
        assertEquals(200, liveCheck.styleHttpCode)
        assertEquals(200, liveCheck.tileHttpCode)

        // Start from CURRENT_LOCATION GPS pickup, then switch to manual MAP_PIN and confirm GPS tick does not overwrite it
        RiderRepository.updatePickupLocation(25.6093, 85.1376, "Patna Junction GPS", PickupSource.CURRENT_LOCATION)
        assertEquals(PickupSource.CURRENT_LOCATION, RiderRepository.bookingDraft.value.pickupSource)

        // The CI emulator uses software rendering and Compose's test recomposer may
        // execute on a DefaultDispatcher worker. Mapbox's native GesturesPlugin creates
        // Android Handlers and must only be instantiated on the main Looper. Keep this
        // test focused on the real HTTP style/tile checks above and pickup-state behavior;
        // native MapView rendering is verified on a real Android device.
        composeRule.setContent {
            CompositionLocalProvider(LocalInspectionMode provides true) {
                RiderGoTheme {
                    Box(modifier = Modifier.fillMaxSize()) {
                        MapHomeScreen(onNavigate = {})
                    }
                }
            }
        }

        assertTrue(
            "Retry Map / HTTP 403 overlay must not be shown when vector tiles load cleanly",
            composeRule.onAllNodesWithText("Retry Map").fetchSemanticsNodes().isEmpty()
        )
        composeRule.onAllNodesWithText("Choose on Map").onFirst().assertIsDisplayed()
        composeRule.onAllNodesWithText("Search Pickup").onFirst().assertIsDisplayed()

        // Confirm manual pickup lock stays intact when subsequent background GPS sync fires
        RiderRepository.updatePickupLocation(25.5615, 85.0441, "AIIMS Patna Gate 2", PickupSource.MAP_PIN)
        runBlocking {
            RiderRepository.syncLiveLocationAndVehicles(25.6200, 85.1500, forceUseAsPickup = false)
        }
        assertEquals(PickupSource.MAP_PIN, RiderRepository.bookingDraft.value.pickupSource)
        assertEquals("AIIMS Patna Gate 2", RiderRepository.bookingDraft.value.pickupAddress)
        assertEquals(25.5615, RiderRepository.bookingDraft.value.pickupLat, 0.0001)
        assertEquals(85.0441, RiderRepository.bookingDraft.value.pickupLng, 0.0001)
    }
}
