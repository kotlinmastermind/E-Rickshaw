package com.vaisentra.mobility.rider.feature.wallet

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Screen 15: Payment Method & UPI Picker
@Composable
fun PaymentMethodPickerScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()
    var selectedMethod by remember(bookingDraft.paymentMethod) {
        mutableStateOf(bookingDraft.paymentMethod.ifBlank { "UPI" })
    }
    var isSaving by remember { mutableStateOf(false) }

    val methods = listOf(
        Triple("UPI", "Instant UPI (Google Pay, PhonePe, Paytm)", "⚡"),
        Triple("WALLET", "RiderGo Cashless Wallet (live balance checked at checkout)", "👛"),
        Triple("CARD", "Credit / Debit Card (secure payment checkout)", "💳"),
        Triple("CASH", "Cash to Pilot upon Arrival", "💵")
    )

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Payment Methods", subtitle = "Razorpay & Cashless Settlement", onBack = { onNavigate("fare_matrix") })
        Spacer(modifier = Modifier.height(16.dp))

        methods.forEach { (code, label, icon) ->
            val isSelected = selectedMethod == code
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(vertical = 6.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(if (isSelected) SurfaceCard else SurfaceElevated)
                    .border(1.5.dp, if (isSelected) BorderFocus else BorderSubtle, RoundedCornerShape(16.dp))
                    .clickable { selectedMethod = code }
                    .padding(16.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    Text(text = icon, fontSize = 24.sp)
                    Text(
                        text = label,
                        color = TextWhite,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.weight(1f),
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis
                    )
                    if (isSelected) {
                        NeoBadge(text = "PRIMARY", backgroundColor = SapphireGlow, textColor = ElectricCyan)
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(20.dp))
        NeoButton(
            text = if (isSaving) "Updating Method..." else "Confirm Payment Method",
            enabled = !isSaving,
            onClick = {
                isSaving = true
                RiderRepository.setPaymentMethod(selectedMethod)
                scope.launch {
                    withContext(Dispatchers.IO) {
                        RiderRepository.saveCustomerPreferences(preferredPaymentMethod = selectedMethod)
                    }
                    isSaving = false
                    DialogController.showToast("Primary payment method updated to $selectedMethod")
                    onNavigate("fare_matrix")
                }
            }
        )
    }
}

// Screen 16: Cashless Wallet Hub
@Composable
fun CashlessWalletHubScreen(onNavigate: (String) -> Unit) {
    val wallet by RiderRepository.wallet.collectAsState()
    val topupState by RiderRepository.topupState.collectAsState()
    val historicalSessions by RiderRepository.historicalRecoverableTopups.collectAsState()
    val pendingBackendTopups by RiderRepository.pendingBackendTopups.collectAsState()
    val context = LocalContext.current
    val activity = context as? android.app.Activity
    val refreshScope = rememberCoroutineScope()
    var walletLoading by remember { mutableStateOf(false) }
    var walletLoadError by remember { mutableStateOf<String?>(null) }
    var manualOrderIdInput by remember { mutableStateOf("") }

    LaunchedEffect(Unit) {
        try {
            com.razorpay.Checkout.preload(context.applicationContext)
        } catch (_: Throwable) {
        }
        RiderRepository.restoreCheckoutStates()
        val restoredState = RiderRepository.topupState.value
        if (restoredState is RiderRepository.TopupState.ReconciliationRequired ||
            restoredState is RiderRepository.TopupState.AuthorizedPending
        ) {
            RiderRepository.reconcilePendingWalletTopup()
        }
        walletLoading = true
        RiderRepository.fetchPendingWalletTopups()
        val result = RiderRepository.fetchWalletBalance()
        walletLoadError = result.exceptionOrNull()?.message
        walletLoading = false
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "RiderGo Wallet", subtitle = "Zero-commission commuter balance", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard(borderColor = BorderFocus, backgroundColor = SurfaceCard) {
            Text(text = "Available Wallet Balance", color = TextMuted, fontSize = 12.sp)
            Spacer(modifier = Modifier.height(6.dp))
            if (wallet != null) {
                Text(
                    text = "₹${String.format(java.util.Locale.US, "%.2f", wallet!!.displayBalanceRupees)}",
                    color = ElectricCyan,
                    fontSize = 38.sp,
                    fontWeight = FontWeight.ExtraBold
                )
                Spacer(modifier = Modifier.height(14.dp))
                NeoBadge(text = "SERVER-VERIFIED WALLET LEDGER", backgroundColor = EmeraldGlow, textColor = EmeraldGreen)
            } else {
                Text(
                    text = if (walletLoading) "Loading balance..." else "Balance unavailable",
                    color = AmberGold,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Bold
                )
                walletLoadError?.let {
                    Spacer(modifier = Modifier.height(6.dp))
                    Text(text = it, color = CrimsonRed, fontSize = 11.sp)
                }
                Spacer(modifier = Modifier.height(10.dp))
                NeoButton(
                    text = if (walletLoading) "Refreshing..." else "Refresh Balance",
                    onClick = {
                        if (!walletLoading) {
                            refreshScope.launch {
                                walletLoading = true
                                val result = RiderRepository.fetchWalletBalance()
                                walletLoadError = result.exceptionOrNull()?.message
                                walletLoading = false
                            }
                        }
                    },
                    backgroundColor = AmberGold,
                    textColor = CanvasBlack
                )
            }
        }

        Spacer(modifier = Modifier.height(20.dp))
        Text(text = "Recharge Wallet via Razorpay", color = TextWhite, fontSize = 14.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(10.dp))

        when (val state = topupState) {
            is RiderRepository.TopupState.CreatingOrder -> {
                Text("Creating official Razorpay order...", color = AmberGold, fontSize = 12.sp)
            }
            is RiderRepository.TopupState.Verifying -> {
                Text("Cryptographically verifying payment with backend...", color = ElectricCyan, fontSize = 12.sp)
            }
            is RiderRepository.TopupState.AuthorizedPending -> {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("⏳ ${state.message}", color = AmberGold, fontSize = 12.sp)
                    NeoButton(
                        text = "Check Payment Status",
                        onClick = { RiderRepository.reconcilePendingWalletTopup() },
                        backgroundColor = AmberGold,
                        textColor = CanvasBlack
                    )
                }
            }
            is RiderRepository.TopupState.ReconciliationRequired -> {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("⚠️ ${state.message}", color = AmberGold, fontSize = 12.sp)
                    NeoButton(
                        text = "Verify & Refresh Wallet Status",
                        onClick = { RiderRepository.reconcilePendingWalletTopup() },
                        backgroundColor = AmberGold,
                        textColor = CanvasBlack
                    )
                }
            }
            is RiderRepository.TopupState.Success -> {
                Text("✓ Wallet successfully credited: ₹${state.balanceRupees}", color = EmeraldGreen, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            }
            is RiderRepository.TopupState.Error -> {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("⚠️ ${state.message}", color = CrimsonRed, fontSize = 12.sp)
                    if (RiderRepository.hasPendingVerification(com.vaisentra.mobility.rider.data.CheckoutFlowType.WALLET_TOPUP)) {
                        NeoButton(
                            text = "Retry Verification",
                            onClick = { RiderRepository.retryPendingVerification(com.vaisentra.mobility.rider.data.CheckoutFlowType.WALLET_TOPUP) },
                            backgroundColor = AmberGold,
                            textColor = CanvasBlack
                        )
                    }
                }
            }
            else -> {}
        }

        Spacer(modifier = Modifier.height(10.dp))

        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            listOf(250.0, 500.0, 1000.0).forEach { amt ->
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(14.dp))
                        .background(SurfaceElevated)
                        .clickable(
                            enabled = topupState !is RiderRepository.TopupState.CreatingOrder &&
                                topupState !is RiderRepository.TopupState.CheckoutOpen &&
                                topupState !is RiderRepository.TopupState.Verifying
                        ) {
                            if (activity != null) {
                                RiderRepository.launchWalletTopupCheckout(activity, amt)
                            }
                        }
                        .padding(vertical = 14.dp, horizontal = 4.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = "+₹${amt.toInt()}",
                        color = TextWhite,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(18.dp))

        val recoverableOrderRows = remember(historicalSessions, pendingBackendTopups) {
            val merged = linkedMapOf<String, Triple<String, Double, String>>()
            historicalSessions.forEach { sess ->
                merged[sess.orderId] = Triple(
                    sess.orderId,
                    sess.amountCents / 100.0,
                    sess.state.name
                )
            }
            pendingBackendTopups.forEach { dto ->
                merged.putIfAbsent(
                    dto.orderId,
                    Triple(dto.orderId, dto.amountRupees, dto.status)
                )
            }
            merged.values.toList()
        }

        if (recoverableOrderRows.isNotEmpty()) {
            NeoCard(borderColor = AmberGold, backgroundColor = SurfaceCard) {
                Text(
                    text = "Pending / Unverified Wallet Top-ups",
                    color = TextWhite,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(6.dp))
                Text(
                    text = "Tap Check Payment Status to verify against Razorpay and credit any captured transaction.",
                    color = TextMuted,
                    fontSize = 11.sp
                )
                Spacer(modifier = Modifier.height(10.dp))
                recoverableOrderRows.forEach { (ordId, amtRupees, stLabel) ->
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 6.dp)
                            .clip(RoundedCornerShape(12.dp))
                            .background(SurfaceElevated)
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = "$ordId • ₹${String.format(java.util.Locale.US, "%.2f", amtRupees)}",
                                color = TextWhite,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f)
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            NeoBadge(text = stLabel, backgroundColor = SurfaceDark, textColor = AmberGold)
                        }
                        NeoButton(
                            text = "Check Payment Status",
                            enabled = topupState !is RiderRepository.TopupState.Verifying,
                            onClick = { RiderRepository.reconcileWalletTopupByOrderId(ordId) },
                            backgroundColor = AmberGold,
                            textColor = CanvasBlack
                        )
                    }
                }
            }
            Spacer(modifier = Modifier.height(14.dp))
        }

        NeoCard(borderColor = BorderSubtle, backgroundColor = SurfaceElevated) {
            Text(
                text = "Check Historical Razorpay Order",
                color = TextWhite,
                fontSize = 13.sp,
                fontWeight = FontWeight.Bold
            )
            Spacer(modifier = Modifier.height(8.dp))
            NeoTextField(
                value = manualOrderIdInput,
                onValueChange = { manualOrderIdInput = it },
                placeholder = "order_...",
                label = "Razorpay Order ID"
            )
            Spacer(modifier = Modifier.height(10.dp))
            NeoButton(
                text = if (topupState is RiderRepository.TopupState.Verifying) "Checking Status..." else "Check Payment Status",
                enabled = manualOrderIdInput.trim().isNotEmpty() && topupState !is RiderRepository.TopupState.Verifying,
                onClick = { RiderRepository.reconcileWalletTopupByOrderId(manualOrderIdInput.trim()) },
                backgroundColor = SurfaceCard
            )
        }

        Spacer(modifier = Modifier.height(18.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            NeoButton(
                text = "Auto-Topup",
                onClick = { onNavigate("wallet_auto_topup") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "⚙️"
            )
            NeoButton(
                text = "Gift Cards",
                onClick = { onNavigate("gift_cards_hub") },
                modifier = Modifier.weight(1f),
                backgroundColor = SurfaceElevated,
                icon = "🎁"
            )
        }
    }
}

// Screen 17: Wallet Auto-Topup Rules
@Composable
fun WalletAutoTopupScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var threshold by remember { mutableStateOf("100") }
    var rechargeAmount by remember { mutableStateOf("500") }
    var isEnabled by remember { mutableStateOf(true) }
    var isSaving by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Auto-Topup Rules", subtitle = "Bank recurring UPI instruction", onBack = { onNavigate("wallet_hub") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "Enable Auto-Reload",
                    color = TextWhite,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f)
                )
                Switch(checked = isEnabled, onCheckedChange = { isEnabled = it })
            }
            Spacer(modifier = Modifier.height(16.dp))
            NeoTextField(value = threshold, onValueChange = { threshold = it }, placeholder = "₹100", label = "Trigger When Balance Falls Below (₹)")
            Spacer(modifier = Modifier.height(12.dp))
            NeoTextField(value = rechargeAmount, onValueChange = { rechargeAmount = it }, placeholder = "₹500", label = "Automatic Reload Amount (₹)")
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isSaving) "Saving Mandate..." else "Save Auto-Topup Mandate",
                enabled = !isSaving,
                onClick = {
                    val t = threshold.toIntOrNull() ?: 100
                    val a = rechargeAmount.toIntOrNull() ?: 500
                    isSaving = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.configureAutoTopup(isEnabled, t, a)
                        }
                        isSaving = false
                        if (res.isSuccess && res.getOrNull() == true) {
                            DialogController.showToast("Auto-topup mandate saved!")
                            onNavigate("wallet_hub")
                        } else {
                            DialogController.showToast("Failed to save mandate: ${res.exceptionOrNull()?.message ?: "Retry"}")
                        }
                    }
                }
            )
        }
    }
}

// Screen 35: Split Fare with Co-Riders
@Composable
fun SplitFareScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    var phone1 by remember { mutableStateOf("") }
    var phone2 by remember { mutableStateOf("") }
    var isDispatched by remember { mutableStateOf(false) }

    val totalFare = activeRide?.fare?.takeIf { it > 0.0 }
    val phonesEntered = listOf(phone1.trim(), phone2.trim()).filter { it.isNotBlank() }
    val splitCount = (phonesEntered.size + 1).coerceAtLeast(2)
    val perRiderText = totalFare?.let { "₹${"%.2f".format(it / splitCount)} / passenger" } ?: "Divided equally via UPI"

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Split Ride Invoice", subtitle = "Automated UPI share request", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(14.dp))

        NeoCard {
            Text(
                text = totalFare?.let { "Trip Total: ₹${"%.2f".format(it)}" } ?: "Trip Total: Active Ride Fare",
                color = ElectricCyan,
                fontSize = 20.sp,
                fontWeight = FontWeight.Bold
            )
            Spacer(modifier = Modifier.height(4.dp))
            Text(text = "Splitting $splitCount ways • $perRiderText", color = TextMuted, fontSize = 13.sp)
            Spacer(modifier = Modifier.height(14.dp))
            NeoTextField(value = phone1, onValueChange = { phone1 = it }, placeholder = "+91 98765 43210", label = "Co-Passenger 1")
            Spacer(modifier = Modifier.height(8.dp))
            NeoTextField(value = phone2, onValueChange = { phone2 = it }, placeholder = "+91 99887 76655 (Optional)", label = "Co-Passenger 2")
            Spacer(modifier = Modifier.height(16.dp))
            NeoButton(
                text = if (isDispatched) "Dispatching Links..." else "Dispatch Split Payment Link",
                enabled = !isDispatched && phonesEntered.isNotEmpty() && !activeRide?.id.isNullOrBlank(),
                onClick = {
                    val rideId = activeRide?.id.orEmpty()
                    if (rideId.isBlank() || phonesEntered.isEmpty()) {
                        DialogController.showToast("Active ride and at least one co-passenger number required.")
                        return@NeoButton
                    }
                    isDispatched = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.initiateSplitFare(rideId, phonesEntered)
                        }
                        isDispatched = false
                        if (res.isSuccess) {
                            DialogController.showToast("Split payment requests sent!")
                        } else {
                            DialogController.showToast("Split failed: ${res.exceptionOrNull()?.message ?: "Retry"}")
                        }
                    }
                },
                backgroundColor = SapphirePrimary
            )
        }

        Spacer(modifier = Modifier.height(14.dp))

        NeoCard(borderColor = SapphireGlow) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "CO-PASSENGER SPLIT DETAILS",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                NeoBadge(text = "UPI SETTLEMENT", backgroundColor = SurfaceDark, textColor = EmeraldGreen)
            }
            Spacer(modifier = Modifier.height(10.dp))
            Text(
                text = "Each co-passenger receives a secure UPI payment link for their equal share once the trip fare is finalized.",
                color = TextMuted,
                fontSize = 12.sp
            )
        }
    }
}
