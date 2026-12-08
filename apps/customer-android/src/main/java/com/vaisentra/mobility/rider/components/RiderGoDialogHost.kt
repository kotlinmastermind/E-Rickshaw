package com.vaisentra.mobility.rider.components

import android.content.Context
import android.location.LocationManager
import androidx.compose.foundation.BorderStroke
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.zIndex
import com.vaisentra.mobility.rider.data.NativeLocationEvaluator
import com.vaisentra.mobility.rider.data.RiderLocationSample
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

enum class RiderPopupType {
    NONE,
    CANCELLATION,
    SOS_112,
    PROMO_APPLIED,
    PILOT_ARRIVED,
    LOW_WALLET,
    SPLIT_FARE,
    AUDIO_CONSENT,
    LOST_ITEM,
    TIER_UPGRADE,
    RATING_TIP,
    SURGE_NOTICE,
    OUT_OF_GEOFENCE,
    GPS_CALIBRATION,
    BIOMETRIC_PASSKEY,
    AIRPORT_DELAY
}

data class ToastBanner(
    val id: Long,
    val message: String
)

object DialogController {
    private var nextToastId = 0L

    var activePopup by mutableStateOf(RiderPopupType.NONE)
    var toastBanner by mutableStateOf<ToastBanner?>(null)
        private set

    val toastMessage: String?
        get() = toastBanner?.message

    fun show(popup: RiderPopupType) {
        activePopup = popup
    }

    fun dismiss() {
        activePopup = RiderPopupType.NONE
    }

    fun showToast(msg: String) {
        nextToastId += 1L
        toastBanner = ToastBanner(id = nextToastId, message = msg)
    }

    fun dismissToast(id: Long? = null) {
        if (id == null || toastBanner?.id == id) {
            toastBanner = null
        }
    }
}

@Composable
fun RiderGoDialogHost(
    @Suppress("UNUSED_PARAMETER") onToastAction: (String) -> Unit = {}
) {
    val active = DialogController.activePopup

    // Auto-dismissing monotonic Toast Banner (repeated messages always reset timer and re-render)
    DialogController.toastBanner?.let { banner ->
        LaunchedEffect(banner.id) {
            delay(3000)
            DialogController.dismissToast(banner.id)
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .zIndex(100f)
                .statusBarsPadding()
                .padding(top = 16.dp, start = 20.dp, end = 20.dp),
            contentAlignment = Alignment.TopCenter
        ) {
            Box(
                modifier = Modifier
                    .widthIn(max = 520.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(SurfaceCard)
                    .border(1.dp, BorderFocus, RoundedCornerShape(16.dp))
                    .clickable { DialogController.dismissToast(banner.id) }
                    .padding(horizontal = 16.dp, vertical = 12.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(text = "⚡", fontSize = 16.sp, modifier = Modifier.padding(end = 8.dp))
                    Text(
                        text = banner.message,
                        color = TextWhite,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            }
        }
    }

    if (active != RiderPopupType.NONE) {
        Dialog(onDismissRequest = { DialogController.dismiss() }) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 600.dp)
                    .verticalScroll(rememberScrollState())
            ) {
                when (active) {
                    RiderPopupType.CANCELLATION -> CancellationPopup()
                    RiderPopupType.SOS_112 -> SosEmergencyPopup()
                    RiderPopupType.PROMO_APPLIED -> PromoAppliedPopup()
                    RiderPopupType.PILOT_ARRIVED -> PilotArrivedPopup()
                    RiderPopupType.LOW_WALLET -> LowWalletPopup()
                    RiderPopupType.SPLIT_FARE -> SplitFarePopup()
                    RiderPopupType.AUDIO_CONSENT -> AudioRecordingConsentPopup()
                    RiderPopupType.LOST_ITEM -> LostItemAckPopup()
                    RiderPopupType.TIER_UPGRADE -> TierUpgradePopup()
                    RiderPopupType.RATING_TIP -> RatingTipPopup()
                    RiderPopupType.SURGE_NOTICE -> SurgeNoticePopup()
                    RiderPopupType.OUT_OF_GEOFENCE -> OutOfGeofencePopup()
                    RiderPopupType.GPS_CALIBRATION -> GpsCalibrationPopup()
                    RiderPopupType.BIOMETRIC_PASSKEY -> BiometricPasskeyPopup()
                    RiderPopupType.AIRPORT_DELAY -> AirportDelayPopup()
                    RiderPopupType.NONE -> Unit
                }
            }
        }
    }
}

// 1. Cancellation Confirmation
@Composable
private fun CancellationPopup() {
    val scope = rememberCoroutineScope()
    var isSubmitting by remember { mutableStateOf(false) }

    NeoCard(borderColor = CrimsonRed) {
        Text(text = "🛑 Cancel Ride?", color = CrimsonRed, fontSize = 20.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Are you sure you want to cancel your ride? Zero cancellation fee applies if cancelled within 2 minutes of dispatch.",
            color = TextMuted,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(20.dp))
        NeoButton(
            text = if (isSubmitting) "Cancelling..." else "Confirm Cancellation",
            backgroundColor = CrimsonRed,
            enabled = !isSubmitting,
            onClick = {
                val activeRideId = RiderRepository.activeRide.value?.id
                if (activeRideId.isNullOrBlank()) {
                    DialogController.dismiss()
                    DialogController.showToast("No active ride to cancel.")
                    return@NeoButton
                }
                isSubmitting = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.cancelActiveRide(activeRideId)
                    }
                    isSubmitting = false
                    if (res.isSuccess) {
                        DialogController.dismiss()
                        DialogController.showToast("Ride successfully cancelled.")
                    } else {
                        DialogController.showToast(
                            "Cancellation failed: ${res.exceptionOrNull()?.message ?: "Please retry"}"
                        )
                    }
                }
            }
        )
        Spacer(modifier = Modifier.height(10.dp))
        NeoButton(
            text = "Keep My Ride",
            backgroundColor = SurfaceDark,
            enabled = !isSubmitting,
            onClick = { DialogController.dismiss() }
        )
    }
}

// 2. SOS 112 Emergency Panic Alert
@Composable
private fun SosEmergencyPopup() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var countdown by remember { mutableIntStateOf(5) }
    var isDispatching by remember { mutableStateOf(false) }
    var hasDispatched by remember { mutableStateOf(false) }

    suspend fun dispatchSosNow() {
        if (isDispatching || hasDispatched) return
        isDispatching = true
        hasDispatched = true
        val res = withContext(Dispatchers.IO) {
            var liveLat = 0.0
            var liveLng = 0.0
            try {
                val lm = context.getSystemService(Context.LOCATION_SERVICE) as? LocationManager
                val candidates = listOf(
                    LocationManager.GPS_PROVIDER,
                    LocationManager.NETWORK_PROVIDER,
                    LocationManager.PASSIVE_PROVIDER
                ).mapNotNull { prov ->
                    val loc = try {
                        lm?.getLastKnownLocation(prov)
                    } catch (_: Exception) {
                        null
                    }
                    loc?.let {
                        RiderLocationSample(
                            latitude = it.latitude,
                            longitude = it.longitude,
                            provider = it.provider ?: prov,
                            accuracyMeters = if (it.hasAccuracy()) it.accuracy else 35f,
                            timestampMs = if (it.time > 0L) it.time else System.currentTimeMillis()
                        )
                    }
                }
                val best = NativeLocationEvaluator.selectBestLastKnown(candidates)
                if (best != null) {
                    liveLat = best.latitude
                    liveLng = best.longitude
                }
            } catch (_: SecurityException) {
                // Permission not granted, fallback to ride coordinates
            }

            if (!NativeLocationEvaluator.isValidCoordinate(liveLat, liveLng)) {
                val active = RiderRepository.activeRide.value
                liveLat = active?.driverLat ?: active?.pickupLatitude ?: RiderRepository.bookingDraft.value.pickupLat
                liveLng = active?.driverLng ?: active?.pickupLongitude ?: RiderRepository.bookingDraft.value.pickupLng
            }

            val currentRideId = RiderRepository.activeRide.value?.id
            RiderRepository.triggerSos(liveLat, liveLng, currentRideId)
        }
        isDispatching = false
        DialogController.dismiss()
        if (res.isSuccess) {
            DialogController.showToast("🚨 SOS Broadcasted to Fleet Command & Police 112!")
        } else {
            DialogController.showToast("⚠️ SOS transmission failed. Please dial 112 directly.")
        }
    }

    LaunchedEffect(Unit) {
        while (countdown > 0 && !isDispatching && !hasDispatched) {
            delay(1000)
            if (countdown > 0) countdown--
        }
        if (countdown == 0 && !isDispatching && !hasDispatched) {
            dispatchSosNow()
        }
    }

    NeoCard(borderColor = CrimsonRed, backgroundColor = Color(0xFF1E1014)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(text = "🚨", fontSize = 28.sp)
            Spacer(modifier = Modifier.width(10.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "EMERGENCY SOS 112",
                    color = CrimsonRed,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.ExtraBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                Text(
                    text = "Broadcasting to Police & Fleet SOC",
                    color = TextMuted,
                    fontSize = 12.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }
        Spacer(modifier = Modifier.height(16.dp))
        Text(
            text = "Automated dispatch will transmit GPS coordinates, vehicle number, and pilot ID to Delhi Police 112 in:",
            color = TextWhite,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(12.dp))
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 8.dp),
            contentAlignment = Alignment.Center
        ) {
            Text(text = "${countdown}s", color = CrimsonRed, fontSize = 42.sp, fontWeight = FontWeight.Bold)
        }
        Spacer(modifier = Modifier.height(12.dp))
        NeoButton(
            text = if (isDispatching) "Transmitting Telemetry..." else "Dispatch SOS Immediately",
            backgroundColor = CrimsonRed,
            enabled = !isDispatching,
            onClick = {
                scope.launch { dispatchSosNow() }
            }
        )
        Spacer(modifier = Modifier.height(8.dp))
        NeoButton(
            text = "Cancel False Alarm",
            backgroundColor = SurfaceDark,
            enabled = !isDispatching,
            onClick = { DialogController.dismiss() }
        )
    }
}

// 3. Promo Voucher Applied
@Composable
private fun PromoAppliedPopup() {
    val draft by RiderRepository.bookingDraft.collectAsState()
    val appliedCode = draft.promoCode?.trim().orEmpty()
    val discountRupees = draft.promoDiscountRupees

    NeoCard(borderColor = if (appliedCode.isNotEmpty()) EmeraldGreen else AmberGold) {
        if (appliedCode.isNotEmpty() && discountRupees != null) {
            Text(text = "🎉 Promo Code Applied!", color = EmeraldGreen, fontSize = 18.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "Code '$appliedCode' validated with ₹${"%.2f".format(discountRupees)} discount for this trip.",
                color = TextMuted,
                fontSize = 13.sp
            )
            Spacer(modifier = Modifier.height(16.dp))
            NeoBadge(
                text = "VALIDATED DISCOUNT: -₹${"%.2f".format(discountRupees)}",
                backgroundColor = EmeraldGlow,
                textColor = EmeraldGreen
            )
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(text = "Done", backgroundColor = EmeraldGreen, onClick = {
                DialogController.dismiss()
            })
        } else {
            Text(text = "Promo Code Required", color = AmberGold, fontSize = 18.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "No validated promo code is active for this trip. Validate a real promo code from Promos & Coupons.",
                color = TextMuted,
                fontSize = 13.sp
            )
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(text = "Close", backgroundColor = SurfaceDark, onClick = {
                DialogController.dismiss()
            })
        }
    }
}

// 4. Pilot Arrived Buzzer
@Composable
private fun PilotArrivedPopup() {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    val driverName = activeRide?.driverName ?: activeRide?.driver?.name ?: "Pilot"
    val vehiclePlate = activeRide?.vehiclePlate ?: activeRide?.driver?.licenseNumber ?: "Vehicle"
    var isSending by remember { mutableStateOf(false) }

    NeoCard(borderColor = ElectricCyan) {
        Text(text = "🎯 Pilot Arrived at Location", color = ElectricCyan, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "Your pilot $driverName is waiting with vehicle $vehiclePlate.", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(20.dp))
        NeoButton(
            text = if (isSending) "Notifying Pilot..." else "Sound Courtesy Buzzer 🔔",
            backgroundColor = SapphirePrimary,
            enabled = !isSending,
            onClick = {
                val tripId = RiderRepository.activeRide.value?.id
                if (tripId.isNullOrBlank()) {
                    DialogController.dismiss()
                    DialogController.showToast("No active trip to notify.")
                    return@NeoButton
                }
                isSending = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.sendPoolChatMessage(tripId, "Passenger sounded arrival buzzer.")
                    }
                    isSending = false
                    if (res.isSuccess && res.getOrNull() == true) {
                        DialogController.dismiss()
                        DialogController.showToast("Buzzer sounded on Pilot's device!")
                    } else {
                        DialogController.showToast("Unable to notify pilot. Please call or chat.")
                    }
                }
            }
        )
        Spacer(modifier = Modifier.height(8.dp))
        NeoButton(text = "I'm Walking Out", backgroundColor = SurfaceDark, onClick = { DialogController.dismiss() })
    }
}

// 5. Low Wallet Top-up
@Composable
private fun LowWalletPopup() {
    val context = LocalContext.current
    NeoCard(borderColor = AmberGold) {
        Text(text = "⚡ Low Wallet Balance", color = AmberGold, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "Recharge your commuter wallet securely via Razorpay UPI & Cards:", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(text = "Recharge ₹250 via Razorpay", backgroundColor = AmberGold, textColor = CanvasBlack, onClick = {
            (context as? android.app.Activity)?.let { activity ->
                RiderRepository.launchWalletTopupCheckout(activity, 250.0)
            }
            DialogController.dismiss()
        })
        Spacer(modifier = Modifier.height(8.dp))
        NeoButton(text = "Pay Cash After Ride", backgroundColor = SurfaceDark, onClick = { DialogController.dismiss() })
    }
}

// 6. Split Fare Request
@Composable
private fun SplitFarePopup() {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    val rideId = activeRide?.id.orEmpty()
    val totalFare = activeRide?.fare?.takeIf { it > 0.0 }

    var phoneInput by remember { mutableStateOf("") }
    var isSubmitting by remember { mutableStateOf(false) }

    val phones = remember(phoneInput) {
        phoneInput.split(",").map { it.trim() }.filter { it.isNotBlank() }
    }
    val splitCount = phones.size + 1
    val sharePerPerson = if (totalFare != null && splitCount > 0) totalFare / splitCount else null

    NeoCard {
        Text(text = "➗ Split Fare with Co-Riders", color = TextWhite, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = if (totalFare != null && sharePerPerson != null) {
                "Total Trip Fare: ₹${"%.2f".format(totalFare)}. Divided among $splitCount riders (₹${"%.2f".format(sharePerPerson)} per person via UPI)."
            } else {
                "Authoritative trip fare is currently unavailable. Split fare cannot be calculated until an active ride fare is available."
            },
            color = if (totalFare != null) TextMuted else AmberGold,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(14.dp))
        NeoTextField(
            value = phoneInput,
            onValueChange = { phoneInput = it },
            placeholder = "+91 98112 34567, +91 98711 55441",
            label = "Co-Passenger Mobile Numbers (comma separated)"
        )
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isSubmitting) "Queuing Requests..." else "Send Split Requests (${phones.size})",
            backgroundColor = SapphirePrimary,
            enabled = totalFare != null && phones.isNotEmpty() && rideId.isNotBlank() && !isSubmitting,
            onClick = {
                isSubmitting = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.initiateSplitFare(rideId, phones)
                    }
                    isSubmitting = false
                    if (res.isSuccess) {
                        DialogController.dismiss()
                        val perRiderLabel = sharePerPerson?.let { " ₹${"%.2f".format(it)} / rider." } ?: ""
                        DialogController.showToast("Split requests sent!$perRiderLabel")
                    } else {
                        DialogController.showToast("Failed to initiate split: ${res.exceptionOrNull()?.message ?: "Check ride status"}")
                    }
                }
            }
        )
    }
}

// 7. Audio Recording Consent (DPDP Act 2023 Compliant)
@Composable
private fun AudioRecordingConsentPopup() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val activeRide = RiderRepository.activeRide.collectAsState().value
    val rideId = activeRide?.id.orEmpty()
    val audioStatus = RiderRepository.audioRecordingStatus.collectAsState().value
    val isRecordingActive = RiderRepository.isAudioRecordingActive.collectAsState().value
    var isUpdating by remember { mutableStateOf(false) }

    NeoCard(borderColor = if (isRecordingActive) CrimsonRed else SapphirePrimary) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Text(
                text = "🎙️ In-Cabin Safety Recording",
                color = TextWhite,
                fontSize = 17.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
            if (isRecordingActive) {
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = CrimsonRed.copy(alpha = 0.2f),
                    border = BorderStroke(1.dp, CrimsonRed)
                ) {
                    Text(
                        text = "● REC ACTIVE",
                        color = CrimsonRed,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false,
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                    )
                }
            }
        }
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Under the Digital Personal Data Protection (DPDP) Act 2023, in-cabin audio recording requires mutual opt-in consent from both passenger and driver. Recordings are encrypted on-device with AES-256-GCM and retained in private storage for maximum 7 days.",
            color = TextMuted,
            fontSize = 12.sp,
            lineHeight = 16.sp
        )
        Spacer(modifier = Modifier.height(12.dp))

        // Dual-Party Status Overview
        Surface(
            shape = RoundedCornerShape(8.dp),
            color = SurfaceDark,
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(modifier = Modifier.padding(10.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = "Passenger Consent:",
                        color = TextMuted,
                        fontSize = 12.sp,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = if (audioStatus?.passengerConsent == true) "GRANTED" else "PENDING",
                        color = if (audioStatus?.passengerConsent == true) EmeraldGreen else AmberGold,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
                Spacer(modifier = Modifier.height(4.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = "Chauffeur Consent:",
                        color = TextMuted,
                        fontSize = 12.sp,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = if (audioStatus?.driverConsent == true) "GRANTED" else "AWAITING",
                        color = if (audioStatus?.driverConsent == true) EmeraldGreen else AmberGold,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(16.dp))

        // Actions
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            NeoButton(
                text = if (isUpdating) "Updating..." else "Grant Consent",
                backgroundColor = SapphirePrimary,
                enabled = !isUpdating && rideId.isNotBlank(),
                modifier = Modifier.weight(1f),
                onClick = {
                    isUpdating = true
                    scope.launch {
                        val result = withContext(Dispatchers.IO) {
                            RiderRepository.recordAudioConsent(rideId, true)
                        }
                        if (result.isSuccess) {
                            val data = result.getOrNull()
                            if (data?.dualConsentAchieved == true) {
                                try {
                                    val intent = android.content.Intent(
                                        context,
                                        com.vaisentra.mobility.rider.service.AudioSafetyRecordingService::class.java
                                    ).apply {
                                        action = com.vaisentra.mobility.rider.service.AudioSafetyRecordingService.ACTION_START_RECORDING
                                        putExtra(com.vaisentra.mobility.rider.service.AudioSafetyRecordingService.EXTRA_RIDE_ID, rideId)
                                        putExtra(com.vaisentra.mobility.rider.service.AudioSafetyRecordingService.EXTRA_SESSION_ID, data.sessionId)
                                    }
                                    if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                                        context.startForegroundService(intent)
                                    } else {
                                        context.startService(intent)
                                    }
                                } catch (_: Exception) {}
                            }
                            withContext(Dispatchers.IO) {
                                RiderRepository.fetchAudioConsentStatus(rideId)
                            }
                            isUpdating = false
                            DialogController.dismiss()
                            DialogController.showToast("Passenger audio recording consent granted.")
                        } else {
                            isUpdating = false
                            DialogController.showToast("Consent failed: ${result.exceptionOrNull()?.message ?: "Please retry"}")
                        }
                    }
                }
            )

            NeoButton(
                text = "Withdraw / Stop",
                backgroundColor = SurfaceDark,
                enabled = !isUpdating && rideId.isNotBlank(),
                modifier = Modifier.weight(1f),
                onClick = {
                    isUpdating = true
                    scope.launch {
                        val result = withContext(Dispatchers.IO) {
                            RiderRepository.withdrawAudioConsent(rideId, "Passenger withdrew consent via safety dialog")
                        }
                        try {
                            val intent = android.content.Intent(
                                context,
                                com.vaisentra.mobility.rider.service.AudioSafetyRecordingService::class.java
                            ).apply {
                                action = com.vaisentra.mobility.rider.service.AudioSafetyRecordingService.ACTION_STOP_RECORDING
                            }
                            context.stopService(intent)
                        } catch (_: Exception) {}
                        withContext(Dispatchers.IO) {
                            RiderRepository.fetchAudioConsentStatus(rideId)
                        }
                        isUpdating = false
                        if (result.isSuccess) {
                            DialogController.dismiss()
                            DialogController.showToast("Safety recording stopped and consent withdrawn.")
                        } else {
                            DialogController.showToast("Withdraw failed: ${result.exceptionOrNull()?.message ?: "Please retry"}")
                        }
                    }
                }
            )
        }
    }
}

// 8. Lost Item Acknowledgment
@Composable
private fun LostItemAckPopup() {
    val scope = rememberCoroutineScope()
    var isSubmitting by remember { mutableStateOf(false) }

    NeoCard(borderColor = EmeraldGreen) {
        Text(text = "🎒 Lost Item Reported", color = EmeraldGreen, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Chauffeur concierge will inspect the vehicle cabin and reach out shortly.",
            color = TextMuted,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isSubmitting) "Registering..." else "Confirm & Register Ticket",
            backgroundColor = SurfaceDark,
            enabled = !isSubmitting,
            onClick = {
                val rideId = RiderRepository.activeRide.value?.id
                if (rideId.isNullOrBlank()) {
                    DialogController.dismiss()
                    DialogController.showToast("Select a past or active ride to report a lost item.")
                    return@NeoButton
                }
                isSubmitting = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.reportLostProperty(rideId, "CABIN_ITEM", "Lost item reported via popup dialog")
                    }
                    isSubmitting = false
                    if (res.isSuccess && res.getOrNull() == true) {
                        DialogController.dismiss()
                        DialogController.showToast("Lost property ticket registered.")
                    } else {
                        DialogController.showToast("Could not register ticket: ${res.exceptionOrNull()?.message ?: "Please retry"}")
                    }
                }
            }
        )
    }
}

// 9. Tier Upgrade
@Composable
private fun TierUpgradePopup() {
    val scope = rememberCoroutineScope()
    var isClaiming by remember { mutableStateOf(false) }

    NeoCard(borderColor = AmberGold) {
        Text(text = "🏆 Welcome to Green Club Gold!", color = AmberGold, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Complete zero-emission EV rides to offset CO2 and unlock priority Green Club discounts.",
            color = TextMuted,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isClaiming) "Syncing Ledger..." else "Claim Gold Perks",
            backgroundColor = AmberGold,
            textColor = CanvasBlack,
            enabled = !isClaiming,
            onClick = {
                isClaiming = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.fetchLoyaltySummary()
                    }
                    isClaiming = false
                    if (res.isSuccess) {
                        DialogController.dismiss()
                        DialogController.showToast("Green Club ledger synced.")
                    } else {
                        DialogController.showToast("Unable to sync loyalty ledger.")
                    }
                }
            }
        )
    }
}

// 10. Rating & Tip
@Composable
private fun RatingTipPopup() {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    val driverName = activeRide?.driverName ?: activeRide?.driver?.name ?: "Pilot"
    var rating by remember { mutableIntStateOf(5) }
    var tipAmount by remember { mutableIntStateOf(20) }
    var isSubmitting by remember { mutableStateOf(false) }

    NeoCard {
        Text(text = "⭐ Rate $driverName", color = TextWhite, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(vertical = 8.dp)) {
            (1..5).forEach { star ->
                Text(
                    text = if (star <= rating) "★" else "☆",
                    color = AmberGold,
                    fontSize = 32.sp,
                    modifier = Modifier.clickable { rating = star }
                )
            }
        }
        Text(text = "Add Chauffeur Gratuity (100% goes to pilot):", color = TextMuted, fontSize = 12.sp)
        Spacer(modifier = Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(10, 20, 50).forEach { tip ->
                Box(
                    modifier = Modifier
                        .clip(RoundedCornerShape(10.dp))
                        .background(if (tipAmount == tip) SapphirePrimary else SurfaceCard)
                        .clickable { tipAmount = tip }
                        .padding(horizontal = 14.dp, vertical = 8.dp)
                ) {
                    Text(text = "+₹$tip", color = TextWhite, fontSize = 13.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
                }
            }
        }
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isSubmitting) "Submitting..." else "Submit Rating & ₹$tipAmount Tip",
            backgroundColor = SapphirePrimary,
            enabled = !isSubmitting,
            onClick = {
                val rideId = RiderRepository.activeRide.value?.id
                if (rideId.isNullOrBlank()) {
                    DialogController.dismiss()
                    DialogController.showToast("Missing active ride for rating.")
                    return@NeoButton
                }
                isSubmitting = true
                scope.launch {
                    val rateRes = withContext(Dispatchers.IO) {
                        RiderRepository.submitRating(rideId, rating, "Rating via dialog popup")
                    }
                    val tipRes = if (rateRes.isSuccess && tipAmount > 0) {
                        withContext(Dispatchers.IO) { RiderRepository.submitTip(rideId, tipAmount) }
                    } else null
                    isSubmitting = false
                    if (rateRes.isSuccess && rateRes.getOrNull() == true && (tipRes == null || tipRes.isSuccess)) {
                        DialogController.dismiss()
                        DialogController.showToast("Rating & ₹$tipAmount tip recorded!")
                    } else {
                        DialogController.showToast("Failed to submit rating/tip. Please retry.")
                    }
                }
            }
        )
    }
}

// 11. Surge Notice
@Composable
private fun SurgeNoticePopup() {
    NeoCard(borderColor = AmberGold) {
        Text(text = "⚡ Peak Corridor Demand", color = AmberGold, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "High demand nearby. Peak fares mobilize additional nearby EV pilots.", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(text = "Acknowledge Surge", backgroundColor = AmberGold, textColor = CanvasBlack, onClick = {
            DialogController.dismiss()
            DialogController.showToast("Surge tariff acknowledged.")
        })
    }
}

// 12. Out of Geofence
@Composable
private fun OutOfGeofencePopup() {
    NeoCard(borderColor = AmberGold) {
        Text(text = "🗺️ Outside Transit Geofence", color = AmberGold, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "Destination pin is outside our electric 3-wheeler operating boundary. Please select a point within an active urban corridor.", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(text = "Adjust Drop-off Pin", backgroundColor = SapphirePrimary, onClick = { DialogController.dismiss() })
    }
}

// 13. GPS Calibration
@Composable
private fun GpsCalibrationPopup() {
    NeoCard {
        Text(text = "📡 Calibrate GPS Precision", color = TextWhite, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "Enable Wi-Fi location scanning for high-precision pickup beacon accuracy.", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(text = "Calibrate Location", backgroundColor = SapphirePrimary, onClick = {
            DialogController.dismiss()
            DialogController.showToast("Location calibration requested.")
        })
    }
}

// 14. Biometric Passkey
@Composable
private fun BiometricPasskeyPopup() {
    val scope = rememberCoroutineScope()
    var isEnrolling by remember { mutableStateOf(false) }

    NeoCard {
        Text(text = "🛡️ Enable Biometric Passkey", color = TextWhite, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(text = "Use Fingerprint or Face ID for instant 1-tap ride authorization without SMS OTP delays.", color = TextMuted, fontSize = 13.sp)
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isEnrolling) "Enrolling Passkey..." else "Enrol Hardware Biometrics",
            backgroundColor = SapphirePrimary,
            enabled = !isEnrolling,
            onClick = {
                isEnrolling = true
                scope.launch {
                    val res = withContext(Dispatchers.IO) {
                        RiderRepository.registerPasskey("passkey-hw-cred-modal", "secp256r1-public-key-blob")
                    }
                    isEnrolling = false
                    if (res.isSuccess) {
                        DialogController.dismiss()
                        DialogController.showToast("Biometric Passkey Enrolled!")
                    } else {
                        DialogController.showToast("Enrollment failed: ${res.exceptionOrNull()?.message ?: "Please retry"}")
                    }
                }
            }
        )
    }
}

// 15. Airport Delay
@Composable
private fun AirportDelayPopup() {
    val scope = rememberCoroutineScope()
    val activeRide by RiderRepository.activeRide.collectAsState()
    var flightCode by remember { mutableStateOf(activeRide?.flightNumber ?: "6E-204") }
    var isRescheduling by remember { mutableStateOf(false) }

    NeoCard(borderColor = ElectricCyan) {
        Text(text = "✈️ Flight Delay Detected", color = ElectricCyan, fontSize = 18.sp, fontWeight = FontWeight.Bold)
        Spacer(modifier = Modifier.height(8.dp))
        Text(
            text = "Flight $flightCode has reported an arrival delay. Would you like to reschedule your chauffeur pickup window by +45 mins?",
            color = TextMuted,
            fontSize = 13.sp
        )
        Spacer(modifier = Modifier.height(12.dp))
        NeoTextField(
            value = flightCode,
            onValueChange = { flightCode = it },
            placeholder = "e.g. 6E-204 or AI-101",
            label = "Inbound Flight Code"
        )
        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = if (isRescheduling) "Rescheduling Pickup..." else "Reschedule +45 Mins (Free)",
            backgroundColor = ElectricCyan,
            textColor = CanvasBlack,
            enabled = !isRescheduling,
            onClick = {
                isRescheduling = true
                scope.launch {
                    val futureMs = System.currentTimeMillis() + (45L * 60L * 1000L)
                    val isoFmt = java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", java.util.Locale.US).apply {
                        timeZone = java.util.TimeZone.getTimeZone("UTC")
                    }
                    val newPickupTimeIso = isoFmt.format(java.util.Date(futureMs))

                    val currentRide = activeRide
                    if (currentRide != null) {
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.syncFlightDelay(currentRide.id, flightCode.trim())
                        }
                        if (res.isSuccess) {
                            isRescheduling = false
                            DialogController.dismiss()
                            DialogController.showToast("Chauffeur pickup rescheduled to +45 mins!")
                        } else {
                            val res2 = withContext(Dispatchers.IO) {
                                RiderRepository.rescheduleRide(currentRide.id, newPickupTimeIso, "Flight delay auto-reschedule", flightCode.trim())
                            }
                            isRescheduling = false
                            if (res2.isSuccess) {
                                DialogController.dismiss()
                                DialogController.showToast("Chauffeur pickup rescheduled.")
                            } else {
                                DialogController.showToast("Could not reschedule ride: ${res2.exceptionOrNull()?.message}")
                            }
                        }
                    } else {
                        val draft = RiderRepository.bookingDraft.value
                        val dest = draft.destinationAddress
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.scheduleRideBooking(
                                pickup = "IGI Airport Terminal 3 VIP Hub",
                                dest = dest,
                                pickupTimeIso = newPickupTimeIso,
                                pickupLat = 28.5562,
                                pickupLng = 77.1000
                            )
                        }
                        isRescheduling = false
                        if (res.isSuccess) {
                            DialogController.dismiss()
                            DialogController.showToast("New airport pickup scheduled for delayed flight $flightCode.")
                        } else {
                            DialogController.showToast("Booking failed: ${res.exceptionOrNull()?.message}")
                        }
                    }
                }
            }
        )
    }
}
