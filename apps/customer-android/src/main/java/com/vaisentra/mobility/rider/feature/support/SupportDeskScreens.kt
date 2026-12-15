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

// Screen 44: Live Support Executive Chat (real ticket + message thread)
@Composable
fun LiveSupportChatScreen(onNavigate: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val tickets by RiderRepository.supportTickets.collectAsState()
    var selectedTicketId by remember { mutableStateOf("") }
    var messages by remember { mutableStateOf<List<Map<String, Any>>>(emptyList()) }
    var messageInput by remember { mutableStateOf("") }
    var subject by remember { mutableStateOf("") }
    var description by remember { mutableStateOf("") }
    var showNewTicket by remember { mutableStateOf(false) }
    var isSending by remember { mutableStateOf(false) }
    var loadError by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(Unit) {
        withContext(Dispatchers.IO) { RiderRepository.fetchSupportTickets() }
            .onFailure { loadError = it.message ?: "Could not load support tickets." }
    }

    LaunchedEffect(selectedTicketId) {
        if (selectedTicketId.isBlank()) {
            messages = emptyList()
        } else {
            while (true) {
                val result = withContext(Dispatchers.IO) {
                    RiderRepository.getSupportTicketMessages(selectedTicketId)
                }
                result.onSuccess { rows -> messages = rows }
                    .onFailure { loadError = it.message ?: "Could not refresh messages." }
                kotlinx.coroutines.delay(2500L)
            }
        }
    }

    val selectedTicket = tickets.firstOrNull { it.id == selectedTicketId }
    val ticketClosed = selectedTicket?.status?.uppercase()?.let { it == "RESOLVED" || it == "CLOSED" } == true

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(CanvasBlack)
            .imePadding()
            .padding(16.dp)
    ) {
        NeoHeader(
            title = if (selectedTicketId.isBlank()) "Support Operations Chat" else "Ticket Conversation",
            subtitle = if (selectedTicketId.isBlank()) "Customer care • Admin Desk" else selectedTicket?.ticketNumber?.ifBlank { selectedTicket.subject } ?: "Secure support thread",
            onBack = {
                if (selectedTicketId.isNotBlank()) {
                    selectedTicketId = ""
                    messageInput = ""
                } else {
                    onNavigate("support_tickets")
                }
            }
        )
        Spacer(modifier = Modifier.height(10.dp))

        if (selectedTicketId.isBlank()) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                NeoButton(
                    text = if (showNewTicket) "Cancel" else "New Support Chat",
                    onClick = { showNewTicket = !showNewTicket },
                    modifier = Modifier.weight(1f),
                    icon = "✉️"
                )
                NeoButton(
                    text = "Refresh",
                    onClick = { scope.launch(Dispatchers.IO) { RiderRepository.fetchSupportTickets() } },
                    modifier = Modifier.weight(1f),
                    backgroundColor = SurfaceElevated,
                    icon = "↻"
                )
            }
            Spacer(modifier = Modifier.height(10.dp))

            if (showNewTicket) {
                NeoCard(cornerRadius = 14.dp) {
                    Text("START A SUPPORT CONVERSATION", color = ElectricCyan, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                    Spacer(modifier = Modifier.height(8.dp))
                    NeoTextField(value = subject, onValueChange = { subject = it }, placeholder = "What do you need help with?", label = "Subject")
                    Spacer(modifier = Modifier.height(8.dp))
                    NeoTextField(value = description, onValueChange = { description = it }, placeholder = "Describe your issue. Our admin team will reply here.", label = "Message")
                    Spacer(modifier = Modifier.height(10.dp))
                    NeoButton(
                        text = if (isSending) "Creating..." else "Create Support Chat",
                        enabled = !isSending && subject.trim().length >= 4 && description.trim().length >= 10,
                        onClick = {
                            isSending = true
                            scope.launch {
                                val result = withContext(Dispatchers.IO) {
                                    RiderRepository.createSupportTicket(subject, "RIDE_INQUIRY", description)
                                }
                                isSending = false
                                result.onSuccess { body ->
                                    subject = ""
                                    description = ""
                                    showNewTicket = false
                                    val id = body["ticket_id"]?.toString().orEmpty()
                                    withContext(Dispatchers.IO) { RiderRepository.fetchSupportTickets() }
                                    if (id.isNotBlank()) selectedTicketId = id
                                    else loadError = "Ticket was created but the conversation ID was not returned."
                                }.onFailure {
                                    loadError = it.message ?: "Could not create support ticket."
                                }
                            }
                        },
                        modifier = Modifier.fillMaxWidth()
                    )
                }
                Spacer(modifier = Modifier.height(10.dp))
            }

            if (!loadError.isNullOrBlank()) {
                Text(loadError.orEmpty(), color = CrimsonRed, fontSize = 11.sp)
            }
            Text("YOUR SUPPORT TICKETS", color = TextMuted, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            Spacer(modifier = Modifier.height(6.dp))
            if (tickets.isEmpty()) {
                Box(modifier = Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("💬", fontSize = 36.sp)
                        Spacer(modifier = Modifier.height(8.dp))
                        Text("No conversations yet", color = TextWhite, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                        Text("Create a support chat and Admin/Super Admin replies will appear here.", color = TextMuted, fontSize = 12.sp, textAlign = TextAlign.Center)
                    }
                }
            } else {
                LazyColumn(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    items(tickets, key = { it.id }) { ticket ->
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(14.dp))
                                .background(SurfaceCard)
                                .clickable { selectedTicketId = ticket.id; loadError = null }
                                .padding(14.dp)
                        ) {
                            Column {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(ticket.subject, color = TextWhite, fontSize = 13.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    Text(ticket.status, color = if (ticket.status.uppercase() in setOf("RESOLVED", "CLOSED")) EmeraldGreen else ElectricCyan, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                                }
                                Spacer(modifier = Modifier.height(4.dp))
                                Text(ticket.ticketNumber.ifBlank { ticket.id.take(8) } + " • " + ticket.category, color = TextMuted, fontSize = 10.sp)
                                Text("Tap to view messages and replies", color = TextMuted, fontSize = 10.sp)
                            }
                        }
                    }
                }
            }
        } else {
            Text(
                text = if (ticketClosed) "This ticket is closed. Create a new support conversation for further help." else "Messages refresh automatically. Admin and Super Admin replies appear here.",
                color = TextMuted,
                fontSize = 11.sp
            )
            Spacer(modifier = Modifier.height(8.dp))
            if (messages.isEmpty()) {
                Box(modifier = Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    Text("No messages yet. Send your first message to the admin desk.", color = TextMuted, fontSize = 12.sp, textAlign = TextAlign.Center)
                }
            } else {
                LazyColumn(
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    itemsIndexed(messages, key = { index, row -> row["id"]?.toString() ?: "message-" + index }) { _, row ->
                        val role = row["sender_role"]?.toString()?.uppercase().orEmpty()
                        val body = row["message_text"]?.toString() ?: row["message"]?.toString().orEmpty()
                        val isMe = role == "CUSTOMER"
                        Column(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalAlignment = if (isMe) Alignment.End else Alignment.Start
                        ) {
                            NeoCard(backgroundColor = if (isMe) SapphirePrimary else SurfaceCard, cornerRadius = 12.dp, modifier = Modifier.widthIn(max = 300.dp)) {
                                Text(if (isMe) "YOU" else if (role == "ADMIN") "VAISENTRA ADMIN DESK" else role, color = if (isMe) TextWhite else ElectricCyan, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                                Spacer(modifier = Modifier.height(3.dp))
                                Text(body, color = TextWhite, fontSize = 13.sp)
                            }
                        }
                    }
                }
            }
            Spacer(modifier = Modifier.height(8.dp))
            Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Box(modifier = Modifier.weight(1f)) {
                    NeoTextField(value = messageInput, onValueChange = { messageInput = it.take(4000) }, placeholder = "Write a message to support...")
                }
                Spacer(modifier = Modifier.width(8.dp))
                NeoButton(
                    text = if (isSending) "..." else "Send",
                    enabled = !isSending && !ticketClosed && messageInput.isNotBlank(),
                    onClick = {
                        val body = messageInput.trim()
                        isSending = true
                        scope.launch {
                            val result = withContext(Dispatchers.IO) {
                                RiderRepository.sendTicketMessage(selectedTicketId, body)
                            }
                            isSending = false
                            if (result.getOrNull() == true) {
                                messageInput = ""
                                val refreshed = withContext(Dispatchers.IO) { RiderRepository.getSupportTicketMessages(selectedTicketId) }
                                refreshed.onSuccess { messages = it }
                            } else {
                                loadError = result.exceptionOrNull()?.message ?: "Message was not sent."
                            }
                        }
                    }
                )
            }
            if (!loadError.isNullOrBlank()) {
                Text(loadError.orEmpty(), color = CrimsonRed, fontSize = 11.sp)
            }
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
