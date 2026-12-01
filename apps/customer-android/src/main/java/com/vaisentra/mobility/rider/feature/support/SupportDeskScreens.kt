package com.vaisentra.mobility.rider.feature.support

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vaisentra.mobility.rider.components.*
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.theme.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Screen 41: Fare Dispute & Refund Claim
@Composable
fun FareDisputeScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var reason by remember { mutableStateOf("") }
    var isSubmitting by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Dispute Trip Fare", subtitle = "Automated audit & instant wallet credit", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard {
            Text(text = "Active / Recent Trip Fare Audit", color = TextWhite, fontSize = 14.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(12.dp))
            NeoTextField(value = reason, onValueChange = { reason = it }, placeholder = "Describe route or fare discrepancy...", label = "Dispute Reason")
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isSubmitting) "Submitting..." else "Submit Dispute for Review",
                enabled = !isSubmitting && reason.trim().isNotEmpty(),
                onClick = {
                    val rideId = RiderRepository.activeRide.value?.id
                    if (rideId.isNullOrBlank()) {
                        DialogController.showToast("Select a ride before submitting a dispute.")
                        return@NeoButton
                    }
                    isSubmitting = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.submitDispute(rideId, "FARE_DISPUTE", reason.trim())
                        }
                        isSubmitting = false
                        if (res.isSuccess && res.getOrNull() == true) {
                            DialogController.showToast("Dispute ticket logged! Under review.")
                            onNavigate("support_tickets")
                        } else {
                            DialogController.showToast("Failed to submit dispute. Please retry.")
                        }
                    }
                },
                backgroundColor = AmberGold,
                textColor = CanvasBlack
            )
        }
    }
}

// Screen 42: Lost Item Concierge Desk
@Composable
fun LostItemScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var itemDescription by remember { mutableStateOf("") }
    var seatLocation by remember { mutableStateOf("Rear right seat") }
    var isSubmitting by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Lost Item Concierge", subtitle = "Expedited pilot retrieval desk", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard {
            NeoTextField(value = itemDescription, onValueChange = { itemDescription = it }, placeholder = "e.g. Black leather wallet", label = "Lost Article Details")
            Spacer(modifier = Modifier.height(12.dp))
            NeoTextField(value = seatLocation, onValueChange = { seatLocation = it }, placeholder = "Where was it left?", label = "Vehicle Cabin Location")
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isSubmitting) "Reporting Item..." else "Report Lost Item to Concierge",
                enabled = !isSubmitting && itemDescription.trim().isNotEmpty(),
                onClick = {
                    val rideId = RiderRepository.activeRide.value?.id
                    if (rideId.isNullOrBlank()) {
                        DialogController.showToast("No active/recent ride found for lost property report.")
                        return@NeoButton
                    }
                    isSubmitting = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) {
                            RiderRepository.reportLostProperty(rideId, "CABIN_ITEM", "$itemDescription (Location: $seatLocation)")
                        }
                        isSubmitting = false
                        if (res.isSuccess && res.getOrNull() == true) {
                            DialogController.showToast("Lost item ticket logged with concierge.")
                            onNavigate("support_tickets")
                        } else {
                            DialogController.showToast("Could not report lost item. Please retry.")
                        }
                    }
                },
                icon = "🎒"
            )
        }
    }
}

// Screen 43: Support Ticket Helpdesk (Supabase: support_tickets)
@Composable
fun SupportTicketsScreen(onNavigate: (String) -> Unit) {
    val liveTickets by RiderRepository.supportTickets.collectAsState()

    LaunchedEffect(Unit) {
        RiderRepository.fetchSupportTickets()
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(title = "Support Helpdesk", subtitle = "Priority Tickets in Supabase", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(12.dp))

        LazyColumn(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            if (liveTickets.isNotEmpty()) {
                items(liveTickets, key = { it.id }) { tkt ->
                    NeoCard(cornerRadius = 14.dp) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = "${tkt.subject} (${tkt.category})",
                                color = TextWhite,
                                fontSize = 13.sp,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.weight(1f),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                            Text(
                                text = tkt.createdAt.take(10),
                                color = TextDim,
                                fontSize = 11.sp,
                                maxLines = 1,
                                softWrap = false
                            )
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Text(text = "STATUS: ${tkt.status}", color = ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                    }
                }
            } else {
                item(key = "empty_support_tickets") {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 48.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(text = "🎫", fontSize = 42.sp)
                            Spacer(modifier = Modifier.height(12.dp))
                            Text(text = "No Support Tickets Found", color = TextWhite, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                            Spacer(modifier = Modifier.height(6.dp))
                            Text(text = "You don't have any open or past support tickets.", color = TextMuted, fontSize = 13.sp, textAlign = TextAlign.Center)
                        }
                    }
                }
            }
        }
        Spacer(modifier = Modifier.height(12.dp))
        NeoButton(text = "Chat with Live Concierge", onClick = { onNavigate("support_chat") }, icon = "💬")
    }
}

// Screen 44: Live Support Executive Chat
@Composable
fun LiveSupportChatScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var msg by remember { mutableStateOf("") }
    val chats = remember {
        mutableStateListOf(
            Pair("Vaisentra Concierge", "Hello! Welcome to RiderGo 24/7 Operations. How can I assist your commute today?")
        )
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(title = "Support Operations Chat", subtitle = "SLA < 2 Mins • Live Executive", onBack = { onNavigate("support_tickets") })
        Spacer(modifier = Modifier.height(12.dp))

        LazyColumn(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            itemsIndexed(chats, key = { idx, item -> "${idx}_${item.first}_${item.second.hashCode()}" }) { _, (sender, text) ->
                val isMe = sender == "You"
                Column(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalAlignment = if (isMe) Alignment.End else Alignment.Start
                ) {
                    NeoCard(
                        backgroundColor = if (isMe) SapphirePrimary else SurfaceCard,
                        cornerRadius = 14.dp,
                        modifier = Modifier.widthIn(max = 280.dp)
                    ) {
                        Text(text = sender, color = if (isMe) TextWhite else ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                        Spacer(modifier = Modifier.height(2.dp))
                        Text(text = text, color = TextWhite, fontSize = 13.sp)
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(10.dp))
        Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Box(modifier = Modifier.weight(1f)) {
                NeoTextField(value = msg, onValueChange = { msg = it }, placeholder = "Type to concierge executive...")
            }
            Spacer(modifier = Modifier.width(8.dp))
            Box(
                modifier = Modifier
                    .size(50.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(SapphirePrimary)
                    .clickable {
                        if (msg.isNotBlank()) {
                            val msgText = msg
                            chats.add(Pair("You", msgText))
                            msg = ""
                            scope.launch(Dispatchers.IO) {
                                RiderRepository.sendTicketMessage("ticket-active", msgText)
                            }
                        }
                    },
                contentAlignment = Alignment.Center
            ) { Text(text = "➤", color = TextWhite, fontSize = 18.sp) }
        }
    }
}

// Screen 45: Safety Incident Formal Report
@Composable
fun SafetyIncidentReportScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var description by remember { mutableStateOf("") }
    val severity = "HIGH"
    var isSubmitting by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp)
    ) {
        NeoHeader(title = "Formal Incident Report", subtitle = "Legal & Fleet Safety Audit", onBack = { onNavigate("map_home") })
        Spacer(modifier = Modifier.height(16.dp))

        NeoCard(borderColor = CrimsonRed) {
            Text(text = "Severity Classification: $severity", color = CrimsonRed, fontSize = 13.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(12.dp))
            NeoTextField(value = description, onValueChange = { description = it }, placeholder = "Describe safety incident...", label = "Incident Statement")
            Spacer(modifier = Modifier.height(12.dp))
            NeoBadge(text = "PRIORITY SOC ESCALATION", backgroundColor = SapphireGlow, textColor = ElectricCyan)
            Spacer(modifier = Modifier.height(20.dp))
            NeoButton(
                text = if (isSubmitting) "Submitting Report..." else "Submit Formal Safety Complaint",
                enabled = !isSubmitting && description.trim().isNotEmpty(),
                onClick = {
                    val rideId = RiderRepository.activeRide.value?.id
                    isSubmitting = true
                    scope.launch {
                        val res = withContext(Dispatchers.IO) {
                            runCatching {
                                com.vaisentra.mobility.rider.data.NetworkClient.apiService.reportIncident(
                                    com.vaisentra.mobility.rider.data.IncidentReportRequest(
                                        rideId = rideId,
                                        category = "SAFETY_VIOLATION",
                                        severity = severity,
                                        description = description.trim()
                                    )
                                )
                            }
                        }
                        isSubmitting = false
                        if (res.isSuccess && res.getOrNull()?.isSuccessful == true) {
                            DialogController.showToast("Formal safety incident logged! SOC alerted.")
                            onNavigate("map_home")
                        } else {
                            DialogController.showToast("Failed to submit report. Please retry.")
                        }
                    }
                },
                backgroundColor = CrimsonRed
            )
        }
    }
}
