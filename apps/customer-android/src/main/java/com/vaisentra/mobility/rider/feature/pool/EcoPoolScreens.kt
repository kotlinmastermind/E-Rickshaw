package com.vaisentra.mobility.rider.feature.pool

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.*
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

// Screen 21: Eco-Pool Shared Seat Booking (100% Live Backend Connected)
@Composable
fun EcoPoolBookingScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val categories by RiderRepository.categories.collectAsState()
    val bookingDraft by RiderRepository.bookingDraft.collectAsState()

    var seats by remember { mutableIntStateOf(1) }
    var poolEstimate by remember { mutableStateOf<SharedEstimateResponseDto?>(null) }
    var isLoadingEstimate by remember { mutableStateOf(true) }

    val poolCategory = remember(categories) {
        categories.firstOrNull { it.code.contains("POOL", ignoreCase = true) }
            ?: categories.firstOrNull { it.code.contains("RICKSHAW", ignoreCase = true) }
            ?: categories.firstOrNull()
    }
    val categoryId = poolCategory?.id ?: bookingDraft.selectedCategoryCode

    val pickupArea = remember(bookingDraft.pickupAddress) {
        bookingDraft.pickupAddress.split(",").firstOrNull()?.trim()?.ifBlank { "Pickup Zone" } ?: "Pickup Zone"
    }
    val destinationArea = remember(bookingDraft.destinationAddress) {
        bookingDraft.destinationAddress.split(",").firstOrNull()?.trim()?.ifBlank { "Destination Zone" } ?: "Destination Zone"
    }
    val corridorTitle = "$pickupArea ⇌ $destinationArea Corridor"

    LaunchedEffect(seats, categoryId, bookingDraft.pickupLat, bookingDraft.destinationLat) {
        isLoadingEstimate = true
        val res = RiderRepository.fetchSharedPoolEstimate(categoryId, seats)
        poolEstimate = res.getOrNull()
        isLoadingEstimate = false
    }

    val estimate = poolEstimate
    val totalSharedFare = estimate?.sharedFareRupees ?: 0.0
    val totalSavings = estimate?.savingsRupees ?: 0.0
    val detourKm = estimate?.distanceKm ?: 0.0
    val durationMin = estimate?.estimatedDurationMinutes?.toInt() ?: 0

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(
            title = "Eco-Pool Shared E-Rickshaw",
            subtitle = "Dynamic corridor seat sharing with guaranteed savings",
            onBack = { onNavigate("fare_matrix") }
        )
        Spacer(modifier = Modifier.height(14.dp))

        NeoCard {
            Text(text = corridorTitle, color = TextWhite, fontSize = 15.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(6.dp))
            NeoBadge(text = "LIVE ACTIVE FEEDER CORRIDOR", backgroundColor = EmeraldGlow, textColor = EmeraldGreen)
            Spacer(modifier = Modifier.height(14.dp))

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "Seats to Reserve:",
                    color = TextMuted,
                    fontSize = 14.sp,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    listOf(1, 2, 3).forEach { s ->
                        Box(
                            modifier = Modifier
                                .size(40.dp)
                                .clip(RoundedCornerShape(10.dp))
                                .background(if (seats == s) SapphirePrimary else SurfaceCard)
                                .border(1.dp, if (seats == s) BorderFocus else BorderSubtle, RoundedCornerShape(10.dp))
                                .clickable { seats = s }
                                .padding(4.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(text = "$s", color = TextWhite, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                        }
                    }
                }
            }
            Spacer(modifier = Modifier.height(14.dp))

            if (isLoadingEstimate) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth(), color = ElectricCyan)
            } else {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(text = "Total Shared Tariff:", color = TextWhite, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        Text(
                            text = "Save ₹${totalSavings.toInt()} (${estimate?.sharedDiscountPercentage?.toInt() ?: 25}% OFF solo fare)",
                            color = EmeraldGreen,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Text(
                        text = "₹${totalSharedFare.toInt()}.00",
                        color = ElectricCyan,
                        fontSize = 22.sp,
                        fontWeight = FontWeight.ExtraBold,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(14.dp))

        NeoCard(borderColor = SapphireGlow) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    text = "CORRIDOR DETOUR POLICY",
                    color = ElectricCyan,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                NeoBadge(text = "MAX 10 MIN DETOUR", backgroundColor = SurfaceDark, textColor = AmberGold)
            }
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = "Detour Constraint: Trip deviation strictly capped at ≤3.0 km. Est. duration: $durationMin mins (${String.format(Locale.US, "%.1f", detourKm)} km route).",
                color = TextMuted,
                fontSize = 11.sp
            )
            Spacer(modifier = Modifier.height(14.dp))

            val stops = listOf(
                Triple("🟢 Pickup Point", bookingDraft.pickupAddress.ifBlank { "Current Location" }, "Boarding"),
                Triple("🔴 Destination Drop", bookingDraft.destinationAddress.ifBlank { "Corridor Drop" }, "Arrival")
            )

            stops.forEachIndexed { idx, (title, loc, eta) ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    Box(
                        modifier = Modifier
                            .size(24.dp)
                            .clip(CircleShape)
                            .background(SurfaceElevated),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(text = "${idx + 1}", color = ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                    }
                    Column(modifier = Modifier.weight(1f)) {
                        Text(text = title, color = TextWhite, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        Text(text = loc, color = TextMuted, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    Text(text = eta, color = ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
                }
            }
        }

        Spacer(modifier = Modifier.height(16.dp))
        NeoButton(
            text = "Confirm Shared Pool Seat",
            onClick = {
                val pAddr = bookingDraft.pickupAddress.ifBlank { "Pickup Point" }
                val dAddr = bookingDraft.destinationAddress.ifBlank { "Destination Point" }
                val currentEstimateId = estimate?.estimateId
                if (currentEstimateId.isNullOrBlank()) {
                    DialogController.showToast("Loading pool fare estimate. Please wait.")
                    return@NeoButton
                }
                scope.launch {
                    val res = RiderRepository.bookSharedPool(
                        PoolBookingRequest(
                            categoryId = categoryId,
                            estimateId = currentEstimateId,
                            pickupAddress = pAddr,
                            destinationAddress = dAddr,
                            pickupLatitude = bookingDraft.pickupLat,
                            pickupLongitude = bookingDraft.pickupLng,
                            destinationLatitude = bookingDraft.destinationLat,
                            destinationLongitude = bookingDraft.destinationLng,
                            seatsReserved = seats
                        )
                    )
                    if (res.isSuccess) {
                        DialogController.showToast("$seats seat(s) reserved on $corridorTitle!")
                        val bookedRideId = res.getOrNull()?.rideId
                        if (!bookedRideId.isNullOrBlank()) {
                            onNavigate("dispatch_matching")
                        } else {
                            onNavigate("pool_chat")
                        }
                    } else {
                        DialogController.showToast("Booking Error: ${res.exceptionOrNull()?.message}")
                    }
                }
            },
            icon = "👥"
        )
    }
}

// Screen 22: Shared Pool Passenger Chat
@Composable
fun EcoPoolChatScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val activePoolTripId by RiderRepository.activePoolTripId.collectAsState()
    var resolvedPoolTripId by remember { mutableStateOf<String?>(null) }
    val effectivePoolTripId = activePoolTripId?.takeIf { it.isNotBlank() } ?: resolvedPoolTripId
    var inputMessage by remember { mutableStateOf("") }
    val messages = remember {
        mutableStateListOf<Triple<String, String, String>>()
    }

    LaunchedEffect(activePoolTripId) {
        if (activePoolTripId.isNullOrBlank()) {
            try {
                val res = withContext(Dispatchers.IO) { NetworkClient.apiService.getActivePool() }
                if (res.isSuccessful) {
                    resolvedPoolTripId = res.body()?.id?.takeIf { it.isNotBlank() && it != "pool-empty" }
                }
            } catch (_: Exception) {
            }
        }
    }

    LaunchedEffect(effectivePoolTripId) {
        val tripId = effectivePoolTripId?.takeIf { it.isNotBlank() && it != "pool-empty" } ?: return@LaunchedEffect
        try {
            val res = withContext(Dispatchers.IO) { NetworkClient.apiService.getPoolMessages(tripId) }
            val loaded = res.body().orEmpty()
            if (res.isSuccessful) {
                messages.clear()
                loaded.forEach { msg ->
                    messages.add(
                        Triple(
                            msg.senderName.ifBlank { "Co-Passenger" },
                            msg.message,
                            msg.timestamp.take(19).replace("T", " ").ifBlank { "Recent" }
                        )
                    )
                }
            }
        } catch (_: Exception) {
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(title = "Corridor Group Chat", subtitle = "Encrypted broadcast for verified co-riders", onBack = { onNavigate("eco_pool_booking") })
        Spacer(modifier = Modifier.height(12.dp))

        if (messages.isEmpty()) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth(),
                contentAlignment = Alignment.Center
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(text = "👥", fontSize = 36.sp)
                    Spacer(modifier = Modifier.height(8.dp))
                    Text(text = "No Messages Yet", color = TextWhite, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                    Spacer(modifier = Modifier.height(4.dp))
                    Text(
                        text = "You are connected to the pool chat. Send a message to co-riders.",
                        color = TextMuted,
                        fontSize = 12.sp,
                        textAlign = TextAlign.Center
                    )
                }
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                itemsIndexed(messages, key = { idx, item -> "${idx}_${item.first}_${item.second.hashCode()}" }) { _, (sender, msg, time) ->
                    NeoCard(
                        backgroundColor = if (sender.startsWith("Pilot")) Color(0xFF1E283D) else SurfaceCard,
                        cornerRadius = 14.dp
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = sender,
                                color = if (sender.startsWith("Pilot")) ElectricCyan else TextWhite,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.weight(1f),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                            Text(text = time, color = TextDim, fontSize = 10.sp, maxLines = 1, softWrap = false)
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Text(text = msg, color = TextWhite, fontSize = 13.sp)
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(10.dp))
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(modifier = Modifier.weight(1f)) {
                NeoTextField(
                    value = inputMessage,
                    onValueChange = { inputMessage = it },
                    placeholder = "Message co-passengers..."
                )
            }
            Spacer(modifier = Modifier.width(8.dp))
            Box(
                modifier = Modifier
                    .size(50.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(SapphirePrimary)
                    .clickable {
                        if (inputMessage.isNotBlank()) {
                            val poolTripId = effectivePoolTripId
                            if (poolTripId.isNullOrBlank()) {
                                DialogController.showToast("Book or join an active pool trip before sending messages.")
                            } else {
                                val text = inputMessage
                                messages.add(Triple("You", text, "Just now"))
                                inputMessage = ""
                                scope.launch(Dispatchers.IO) {
                                    RiderRepository.sendPoolChatMessage(poolTripId, text)
                                }
                            }
                        }
                    },
                contentAlignment = Alignment.Center
            ) {
                Text(text = "➤", color = TextWhite, fontSize = 18.sp)
            }
        }
    }
}
