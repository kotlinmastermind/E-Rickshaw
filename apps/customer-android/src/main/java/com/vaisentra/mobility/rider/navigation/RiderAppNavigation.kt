package com.vaisentra.mobility.rider.navigation

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.NetworkClient
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.feature.account.*
import com.vaisentra.mobility.rider.feature.booking.*
import com.vaisentra.mobility.rider.feature.giftcard.*
import com.vaisentra.mobility.rider.feature.onboarding.*
import com.vaisentra.mobility.rider.feature.pool.*
import com.vaisentra.mobility.rider.feature.posttrip.*
import com.vaisentra.mobility.rider.feature.preferences.*
import com.vaisentra.mobility.rider.feature.safety.*
import com.vaisentra.mobility.rider.feature.support.*
import com.vaisentra.mobility.rider.feature.trip.*
import com.vaisentra.mobility.rider.feature.wallet.*
import com.vaisentra.mobility.rider.fcm.RiderFcmManager
import com.vaisentra.mobility.rider.theme.*
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

private val AUTH_AND_LOCK_ROUTES = setOf(
    "splash",
    "app_lock",
    "auth_phone",
    "auth_otp",
    "auth_reset",
    "auth_kyc",
    "auth_biometric"
)

private val VERIFICATION_LOCKED_ROUTES = setOf(
    "auth_otp",
    "auth_kyc",
    "auth_biometric"
)

private val TOP_LEVEL_TAB_ROUTES = setOf(
    "map_home",
    "wallet_hub",
    "pilot_assigned",
    "emergency_sos",
    "account_hub"
)

sealed interface CustomerStartupState {
    data object Initializing : CustomerStartupState
    data object Unauthenticated : CustomerStartupState
    data class PendingOtp(val phone: String) : CustomerStartupState
    data class Authenticated(val requiresAppLock: Boolean) : CustomerStartupState
    data class RecoverableError(val message: String) : CustomerStartupState
}

internal fun resolveCustomerTargetRoute(state: CustomerStartupState): String? = when (state) {
    is CustomerStartupState.Initializing,
    is CustomerStartupState.RecoverableError -> null
    is CustomerStartupState.Unauthenticated -> "auth_phone"
    is CustomerStartupState.PendingOtp -> "auth_otp"
    is CustomerStartupState.Authenticated -> if (state.requiresAppLock) "app_lock" else "map_home"
}

internal suspend fun resolveCustomerStartupState(
    ensureInitialized: suspend () -> Unit,
    isAuthenticated: () -> Boolean,
    pendingOtpPhoneProvider: () -> String,
    fetchUserMe: suspend () -> RiderRepository.UserMeFetchResult,
    clearInvalidSession: () -> Unit,
    sessionCheckTimeoutMs: Long = 8_000L
): CustomerStartupState {
    try {
        ensureInitialized()
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        return CustomerStartupState.RecoverableError(
            e.message?.takeIf { it.isNotBlank() } ?: "Unable to initialize local session. Please retry."
        )
    }

    if (!isAuthenticated()) {
        val pendingPhone = pendingOtpPhoneProvider().trim()
        return if (pendingPhone.isNotBlank()) {
            CustomerStartupState.PendingOtp(pendingPhone)
        } else {
            CustomerStartupState.Unauthenticated
        }
    }

    val fetchResult = try {
        withTimeoutOrNull(sessionCheckTimeoutMs) {
            fetchUserMe()
        }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        RiderRepository.UserMeFetchResult.TransientError(
            e.message?.takeIf { it.isNotBlank() } ?: "Network error while checking session."
        )
    }

    return when (fetchResult) {
        null -> CustomerStartupState.RecoverableError(
            "Session verification timed out. Check your connection and try again."
        )
        is RiderRepository.UserMeFetchResult.Success -> {
            CustomerStartupState.Authenticated(requiresAppLock = fetchResult.user.hasPin)
        }
        is RiderRepository.UserMeFetchResult.Unauthorized -> {
            clearInvalidSession()
            CustomerStartupState.Unauthenticated
        }
        is RiderRepository.UserMeFetchResult.TransientError -> {
            CustomerStartupState.RecoverableError(
                fetchResult.message.ifBlank { "Unable to verify session. Check your connection and try again." }
            )
        }
    }
}

internal fun resolveCustomerStartDestination(): String = when {
    NetworkClient.isAuthenticated() -> "map_home"
    RiderRepository.pendingOtpPhone.isNotBlank() -> "auth_otp"
    else -> "splash"
}

private val RIDER_AUTH_GRAPH_DESTINATIONS = setOf(
    "auth_phone",
    "auth_otp",
    "auth_reset",
    "auth_kyc",
    "customer_kyc_documents",
    "auth_biometric"
)

@Composable
fun RiderAppNavigation() {
    val context = LocalContext.current
    val appContext = context.applicationContext
    var localSessionReady by remember { mutableStateOf(NetworkClient.isInitialized()) }
    if (!localSessionReady) {
        LaunchedEffect(Unit) {
            withContext(Dispatchers.IO) {
                NetworkClient.init(appContext)
                RiderRepository.restoreCheckoutStates()
            }
            localSessionReady = true
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(CanvasBlack)
        )
        return
    }

    var mainGraphUnlocked by rememberSaveable { mutableStateOf(NetworkClient.isAuthenticated()) }
    var authPhone by rememberSaveable {
        mutableStateOf(RiderRepository.pendingOtpPhone)
    }

    if (!mainGraphUnlocked) {
        val authNavController = rememberNavController()
        val authStart = remember {
            if (RiderRepository.pendingOtpPhone.isNotBlank()) "auth_otp" else "auth_phone"
        }
        val authBackStack by authNavController.currentBackStackEntryAsState()
        val currentAuthRoute = authBackStack?.destination?.route ?: authStart

        fun navigateAuth(target: String) {
            if (target == "map_home") {
                mainGraphUnlocked = true
                return
            }
            if (target == currentAuthRoute || target !in RIDER_AUTH_GRAPH_DESTINATIONS) return
            authNavController.navigate(target) {
                launchSingleTop = true
            }
        }

        BackHandler(enabled = currentAuthRoute in VERIFICATION_LOCKED_ROUTES) {
            // Intentionally consumed until verification completes.
        }

        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(CanvasBlack)
        ) {
            NavHost(
                navController = authNavController,
                startDestination = authStart,
                modifier = Modifier
                    .fillMaxSize()
                    .windowInsetsPadding(WindowInsets.safeDrawing)
            ) {
                composable("auth_phone") {
                    PhoneAuthScreen(
                        onNavigate = { navigateAuth(it) },
                        onOtpSent = { enteredPhone ->
                            authPhone = enteredPhone
                            navigateAuth("auth_otp")
                        }
                    )
                }
                composable("auth_otp") {
                    OtpVerifyScreen(
                        phone = authPhone,
                        onNavigate = { navigateAuth(it) }
                    )
                }
                composable("auth_reset") {
                    PasswordResetScreen { navigateAuth(it) }
                }
                composable("auth_kyc") {
                    CustomerKycScreen { navigateAuth(it) }
                }
                composable("customer_kyc_documents") {
                    CustomerKycDocumentsScreen { target ->
                        if (target == "map_home") {
                            mainGraphUnlocked = true
                        } else {
                            navigateAuth(target)
                        }
                    }
                }
                composable("auth_biometric") {
                    BiometricEnrolScreen { navigateAuth(it) }
                }
            }
            RiderGoDialogHost()
        }
        return
    }

    val navController = rememberNavController()
    val startDestination = remember { "splash" }
    var startupAttempt by rememberSaveable { mutableIntStateOf(0) }
    var startupHandledAttempt by rememberSaveable { mutableIntStateOf(-1) }
    var sessionChecked by rememberSaveable { mutableStateOf(false) }
    var startupState by remember {
        mutableStateOf<CustomerStartupState>(
            if (startupHandledAttempt >= 0) CustomerStartupState.Unauthenticated else CustomerStartupState.Initializing
        )
    }
    val pendingNotificationRoute by RiderFcmManager.pendingNotificationRoute.collectAsState()

    val backStackEntry by navController.currentBackStackEntryAsState()
    val currentRoute = backStackEntry?.destination?.route ?: startDestination
    var pendingGraphRoute by remember { mutableStateOf<String?>(null) }

    fun isRouteReadyInGraph(route: String): Boolean = try {
        navController.currentDestination != null && navController.graph.findNode(route) != null
    } catch (_: IllegalStateException) {
        false
    }

    fun navigateTo(route: String) {
        if (route == currentRoute) return
        if (!isRouteReadyInGraph(route)) {
            pendingGraphRoute = route
            return
        }

        when {
            currentRoute == "splash" && route in setOf("auth_phone", "auth_otp", "app_lock", "map_home") -> {
                navController.navigate(route) {
                    popUpTo("splash") { inclusive = true }
                    launchSingleTop = true
                }
            }
            route in setOf("splash", "auth_phone", "app_lock") -> {
                navController.navigate(route) {
                    popUpTo(0) { inclusive = true }
                    launchSingleTop = true
                }
            }
            route == "map_home" -> {
                val popped = navController.popBackStack("map_home", inclusive = false)
                if (!popped) {
                    navController.navigate("map_home") {
                        popUpTo(0) { inclusive = true }
                        launchSingleTop = true
                    }
                }
            }
            route == "pilot_assigned" && currentRoute == "dispatch_matching" -> {
                navController.navigate("pilot_assigned") {
                    popUpTo("dispatch_matching") { inclusive = true }
                    launchSingleTop = true
                }
            }
            route in TOP_LEVEL_TAB_ROUTES && currentRoute in TOP_LEVEL_TAB_ROUTES -> {
                navController.navigate(route) {
                    popUpTo("map_home") { saveState = true }
                    launchSingleTop = true
                    restoreState = true
                }
            }
            route in setOf("destination_search", "fare_matrix", "wallet_hub", "account_hub", "gift_cards_hub", "support_tickets") -> {
                val popped = navController.popBackStack(route, inclusive = false)
                if (!popped) {
                    navController.navigate(route) {
                        launchSingleTop = true
                    }
                }
            }
            else -> {
                navController.navigate(route) {
                    launchSingleTop = true
                }
            }
        }
    }

    fun navigateTab(tabRoute: String) {
        if (tabRoute == "map_home") {
            navigateTo("map_home")
            return
        }
        if (currentRoute == tabRoute) return
        navController.navigate(tabRoute) {
            popUpTo("map_home") { saveState = true }
            launchSingleTop = true
            restoreState = true
        }
    }

    fun navigateBack() {
        val popped = navController.popBackStack()
        if (!popped) {
            navigateTo(if (NetworkClient.isAuthenticated()) "map_home" else "auth_phone")
        }
    }

    // Flush any route requested before NavHost attached its graph
    LaunchedEffect(backStackEntry, pendingGraphRoute) {
        val queued = pendingGraphRoute ?: return@LaunchedEffect
        if (isRouteReadyInGraph(queued)) {
            pendingGraphRoute = null
            navigateTo(queued)
        }
    }

    // Apply a notification destination only after session validation and graph readiness.
    // Keep the route queued when NavHost has not attached its destination yet.
    LaunchedEffect(pendingNotificationRoute, currentRoute, sessionChecked, backStackEntry) {
        val target = pendingNotificationRoute ?: return@LaunchedEffect
        if (!sessionChecked || backStackEntry == null) return@LaunchedEffect
        if (NetworkClient.isAuthenticated() && currentRoute !in AUTH_AND_LOCK_ROUTES) {
            if (isRouteReadyInGraph(target)) {
                navigateTo(target)
                RiderFcmManager.consumePendingRoute()
            } else {
                pendingGraphRoute = target
                RiderFcmManager.consumePendingRoute()
            }
        }
    }

    // Resolve local session & auth state off the main thread once per startup/retry attempt
    LaunchedEffect(startupAttempt) {
        if (startupHandledAttempt == startupAttempt) return@LaunchedEffect
        startupState = CustomerStartupState.Initializing
        val resolved = resolveCustomerStartupState(
            ensureInitialized = {
                withContext(Dispatchers.IO) {
                    NetworkClient.init(context.applicationContext)
                    RiderRepository.restoreCheckoutStates()
                }
            },
            isAuthenticated = { NetworkClient.isAuthenticated() },
            pendingOtpPhoneProvider = { RiderRepository.pendingOtpPhone },
            fetchUserMe = {
                withContext(Dispatchers.IO) {
                    RiderRepository.fetchCurrentUserMeResult()
                }
            },
            clearInvalidSession = {
                RiderRepository.clearSessionState()
                NetworkClient.clearAuthToken()
            }
        )
        startupState = resolved
        val targetRoute = resolveCustomerTargetRoute(resolved)
        if (targetRoute != null) {
            if (resolved is CustomerStartupState.PendingOtp) {
                authPhone = resolved.phone
            }
            startupHandledAttempt = startupAttempt
            sessionChecked = true
            if (currentRoute == "splash" && targetRoute != "splash") {
                if (targetRoute in setOf("auth_phone", "auth_otp")) {
                    mainGraphUnlocked = false
                } else {
                    navigateTo(targetRoute)
                }
            }
        }
    }

    // Restore the locked OTP stage even if Navigation Compose restored an older phone-entry back stack.
    LaunchedEffect(currentRoute, sessionChecked, backStackEntry) {
        val pendingPhone = RiderRepository.pendingOtpPhone
        if (
            sessionChecked &&
            backStackEntry != null &&
            !NetworkClient.isAuthenticated() &&
            pendingPhone.isNotBlank() &&
            currentRoute != "splash" &&
            currentRoute != "auth_otp"
        ) {
            authPhone = pendingPhone
            navigateTo("auth_otp")
        }
    }

    // Prevent hardware Back from exiting OTP / KYC / Biometric verification.
    BackHandler(enabled = currentRoute in VERIFICATION_LOCKED_ROUTES) {
        // Intentionally consumed until the verification stage completes.
    }

    DisposableEffect(Unit) {
        NetworkClient.onAuthExpired = {
            mainGraphUnlocked = false
        }
        onDispose {
            NetworkClient.onAuthExpired = null
        }
    }

    val showBottomBar = currentRoute !in AUTH_AND_LOCK_ROUTES

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
    ) {
        Scaffold(
            containerColor = CanvasBlack,
            contentWindowInsets = WindowInsets.safeDrawing,
            bottomBar = {
                if (showBottomBar) {
                    RiderBottomBar(
                        currentRoute = currentRoute,
                        onNavigate = { navigateTab(it) }
                    )
                }
            }
        ) { innerPadding ->
            NavHost(
                navController = navController,
                startDestination = startDestination,
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding)
            ) {
                // Category 1: Onboarding
                composable("splash") {
                    BrandSplashScreen(
                        startupState = startupState,
                        onRetry = { startupAttempt += 1 },
                        onSignInAgain = {
                            RiderRepository.clearSessionState()
                            NetworkClient.clearAuthToken()
                            startupState = CustomerStartupState.Unauthenticated
                            startupHandledAttempt = startupAttempt
                            sessionChecked = true
                            navigateTo("auth_phone")
                        },
                        onNavigate = { navigateTo(it) }
                    )
                }
                composable("app_lock") {
                    AppLockScreen(
                        onUnlocked = {
                            navController.navigate("map_home") {
                                popUpTo(0) { inclusive = true }
                                launchSingleTop = true
                            }
                        },
                        onForgotPinLogout = {
                            RiderFcmManager.deactivateAndLogoutAsync()
                            navigateTo("auth_phone")
                        }
                    )
                }
                composable("auth_phone") {
                    PhoneAuthScreen(
                        onNavigate = { navigateTo(it) },
                        onOtpSent = { enteredPhone ->
                            authPhone = enteredPhone
                            navigateTo("auth_otp")
                        }
                    )
                }
                composable("auth_otp") {
                    OtpVerifyScreen(
                        phone = authPhone,
                        onNavigate = { target ->
                            if (target == "map_home") {
                                navController.navigate("map_home") {
                                    popUpTo(0) { inclusive = true }
                                    launchSingleTop = true
                                }
                            } else {
                                navigateTo(target)
                            }
                        }
                    )
                }
                composable("auth_reset") {
                    PasswordResetScreen { navigateTo(it) }
                }
                composable("auth_kyc") {
                    CustomerKycScreen { navigateTo(it) }
                }
                composable("customer_kyc_documents") {
                    CustomerKycDocumentsScreen { target ->
                        if (target == "map_home") navigateBack() else navigateTo(target)
                    }
                }
                composable("auth_biometric") {
                    BiometricEnrolScreen { target ->
                        if (target == "map_home") {
                            navController.navigate("map_home") {
                                popUpTo(0) { inclusive = true }
                                launchSingleTop = true
                            }
                        } else {
                            navigateTo(target)
                        }
                    }
                }

                // Category 2: Radar & Booking
                composable("map_home") {
                    MapHomeScreen { navigateTo(it) }
                }
                composable("pickup_picker") {
                    PickupSelectionScreen(
                        initialMode = "SEARCH",
                        onBack = { navigateBack() },
                        onNavigate = { navigateTo(it) }
                    )
                }
                composable("pickup_map_picker") {
                    PickupSelectionScreen(
                        initialMode = "MAP",
                        onBack = { navigateBack() },
                        onNavigate = { navigateTo(it) }
                    )
                }
                composable("destination_search") {
                    DestinationSearchScreen { navigateTo(it) }
                }
                composable("multi_stop") {
                    MultiStopRouteScreen(
                        onBack = { navigateBack() },
                        onNavigate = { navigateTo(it) }
                    )
                }
                composable("fare_matrix") {
                    VehicleFareMatrixScreen { navigateTo(it) }
                }
                composable("schedule_ride") {
                    ScheduleRideScreen { navigateTo(it) }
                }
                composable("book_guest") {
                    BookForGuestScreen { navigateTo(it) }
                }

                // Category 3: Preferences
                composable("cabin_comfort") {
                    CabinComfortScreen { navigateTo(it) }
                }
                composable("accessibility_filters") {
                    AccessibilityFilterScreen { navigateTo(it) }
                }
                composable("price_lock") {
                    PriceLockScreen { navigateTo(it) }
                }
                composable("promo_vouchers") {
                    PromoVouchersScreen { navigateTo(it) }
                }
                composable("corporate_profile") {
                    CorporateProfileScreen { navigateTo(it) }
                }

                // Category 4: Carpool & Shared Transit
                composable("eco_pool_booking") {
                    EcoPoolBookingScreen { navigateTo(it) }
                }
                composable("pool_chat") {
                    EcoPoolChatScreen { navigateTo(it) }
                }

                // Category 5: Wallet & Pay
                composable("payment_methods") {
                    PaymentMethodPickerScreen { navigateTo(it) }
                }
                composable("wallet_hub") {
                    CashlessWalletHubScreen { navigateTo(it) }
                }
                composable("wallet_auto_topup") {
                    WalletAutoTopupScreen { navigateTo(it) }
                }
                composable("split_fare") {
                    SplitFareScreen { navigateTo(it) }
                }
                composable("gift_cards_hub") {
                    GiftCardsHomeScreen { navigateTo(it) }
                }
                composable("gift_cards_buy") {
                    BuyGiftCardScreen { navigateTo(it) }
                }
                composable("gift_cards_redeem") {
                    RedeemGiftCardScreen { navigateTo(it) }
                }
                composable(
                    route = "gift_cards_detail/{cardId}",
                    arguments = listOf(navArgument("cardId") { type = NavType.StringType })
                ) { entry ->
                    val cardId = entry.arguments?.getString("cardId").orEmpty()
                    GiftCardDetailsScreen(giftCardId = cardId, onNavigate = { navigateTo(it) })
                }

                // Category 6: In-Trip HUD & Realtime
                composable("dispatch_matching") {
                    DispatchRadarScreen { navigateTo(it) }
                }
                composable("pilot_assigned") {
                    PilotAssignedScreen { navigateTo(it) }
                }
                composable("driver_rc") {
                    VehicleRcDocumentScreen { navigateTo(it) }
                }
                composable("pilot_arrived") {
                    PilotArrivedScreen { navigateTo(it) }
                }
                composable("boarding_otp") {
                    BoardingOtpScreen { navigateTo(it) }
                }
                composable("telemetry_hud") {
                    TelemetryHudScreen { navigateTo(it) }
                }
                composable("in_trip_chat") {
                    InTripChatScreen { navigateTo(it) }
                }

                // Category 7: Safety, Anomaly & SOS
                composable("safety_deviation") {
                    RouteDeviationScreen { navigateTo(it) }
                }
                composable("safety_audio") {
                    AudioSafetyScreen { navigateTo(it) }
                }
                composable("safety_share") {
                    ShareJourneyScreen { navigateTo(it) }
                }
                composable("emergency_sos") {
                    EmergencySosScreen(
                        onBack = { navigateBack() },
                        onNavigate = { navigateTo(it) }
                    )
                }
                composable("emergency_contacts") {
                    EmergencyContactsScreen { navigateTo(it) }
                }

                // Category 8: Post-Trip & Billing
                composable("ride_receipt") {
                    RideReceiptScreen { navigateTo(it) }
                }
                composable("rate_driver") {
                    DriverRatingScreen { navigateTo(it) }
                }
                composable("tip_driver") {
                    DriverTipScreen { navigateTo(it) }
                }
                composable("past_trips") {
                    PastTripsHistoryScreen { navigateTo(it) }
                }
                composable("gst_invoice") {
                    GstInvoiceScreen { navigateTo(it) }
                }

                // Category 9: Support & Concierge
                composable("fare_dispute") {
                    FareDisputeScreen { navigateTo(it) }
                }
                composable("lost_item") {
                    LostItemScreen { navigateTo(it) }
                }
                composable("support_tickets") {
                    SupportTicketsScreen { navigateTo(it) }
                }
                composable("support_chat") {
                    LiveSupportChatScreen { navigateTo(it) }
                }
                composable("safety_incident") {
                    SafetyIncidentReportScreen { navigateTo(it) }
                }

                // Category 10: Loyalty & Account
                composable("refer_earn") {
                    ReferEarnScreen { navigateTo(it) }
                }
                composable("green_club") {
                    GreenClubLoyaltyScreen { navigateTo(it) }
                }
                composable("notifications") {
                    NotificationInboxScreen { navigateTo(it) }
                }
                composable("saved_places") {
                    SavedPlacesScreen { navigateTo(it) }
                }
                composable("account_hub") {
                    AccountSettingsHubScreen { navigateTo(it) }
                }
            }
        }

        // Global Dialog and Monotonic Toast Layer
        RiderGoDialogHost()
    }
}

@Composable
fun RiderBottomBar(
    currentRoute: String,
    onNavigate: (String) -> Unit,
    modifier: Modifier = Modifier
) {
    val activeTab = when (currentRoute) {
        "wallet_hub", "payment_methods", "wallet_auto_topup", "split_fare",
        "gift_cards_hub", "gift_cards_buy", "gift_cards_redeem", "gift_cards_detail/{cardId}" -> "wallet_hub"
        "pilot_assigned", "dispatch_matching", "driver_rc", "pilot_arrived",
        "boarding_otp", "telemetry_hud", "in_trip_chat", "ride_receipt",
        "rate_driver", "tip_driver", "past_trips", "gst_invoice" -> "pilot_assigned"
        "emergency_sos", "safety_deviation", "safety_audio", "safety_share",
        "emergency_contacts", "fare_dispute", "lost_item", "support_tickets",
        "support_chat", "safety_incident" -> "emergency_sos"
        "account_hub", "refer_earn", "green_club", "notifications", "saved_places" -> "account_hub"
        else -> "map_home"
    }

    Box(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp))
            .background(SurfaceElevated)
            .border(1.dp, BorderSubtle, RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp))
            .padding(horizontal = 6.dp, vertical = 6.dp)
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            BottomNavItem("🗺️", "Explore", "map_home", activeTab, onNavigate, Modifier.weight(1f))
            BottomNavItem("💳", "Wallet", "wallet_hub", activeTab, onNavigate, Modifier.weight(1f))
            BottomNavItem("🚘", "Active", "pilot_assigned", activeTab, onNavigate, Modifier.weight(1f))
            BottomNavItem("🚨", "Safety", "emergency_sos", activeTab, onNavigate, Modifier.weight(1f), isWarning = true)
            BottomNavItem("👤", "Account", "account_hub", activeTab, onNavigate, Modifier.weight(1f))
        }
    }
}

@Composable
private fun BottomNavItem(
    icon: String,
    label: String,
    route: String,
    currentRoute: String,
    onNavigate: (String) -> Unit,
    modifier: Modifier = Modifier,
    isWarning: Boolean = false
) {
    val isSelected = currentRoute == route
    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .clickable { onNavigate(route) }
            .padding(horizontal = 4.dp, vertical = 4.dp)
    ) {
        Text(text = icon, fontSize = 18.sp, maxLines = 1, softWrap = false)
        Spacer(modifier = Modifier.height(2.dp))
        Text(
            text = label,
            fontSize = 10.sp,
            fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Medium,
            color = if (isSelected) {
                if (isWarning) CrimsonRed else ElectricCyan
            } else TextMuted,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis
        )
    }
}
