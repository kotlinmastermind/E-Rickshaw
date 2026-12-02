package com.vaisentra.mobility.rider.data

import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Response

class RazorpayContractTest {

    private val gson = Gson()

    @Test
    fun ridePaymentOrderResponse_decodesAmountAndAmountCentsAlternates() {
        val legacyJson = """{"order_id":"order_abc123","amount":18500,"currency":"INR","key_id":"rzp_test_123"}"""
        val modernJson = """{"order_id":"order_xyz789","amount_cents":24500,"currency":"INR","key_id":"rzp_live_123"}"""

        val legacyParsed = gson.fromJson(legacyJson, RidePaymentOrderResponse::class.java)
        val modernParsed = gson.fromJson(modernJson, RidePaymentOrderResponse::class.java)

        assertEquals(18500, legacyParsed.amountCents)
        assertEquals("order_abc123", legacyParsed.effectiveOrderId)
        assertEquals(24500, modernParsed.amountCents)
        assertEquals("order_xyz789", modernParsed.effectiveOrderId)
    }

    @Test
    fun topupAndRideRequests_serializeIdempotencyKeyWithoutClientFareOverride() {
        val topupReq = TopupCreateOrderRequest(amountCents = 25000, idempotencyKey = "idem_topup_001")
        val rideReq = RidePaymentOrderRequest(rideId = "ride-uuid-1", idempotencyKey = "idem_ride_001")

        val topupJson = gson.toJson(topupReq)
        val rideJson = gson.toJson(rideReq)

        assertTrue(topupJson.contains("idem_topup_001"))
        assertTrue(rideJson.contains("idem_ride_001"))
        assertNull(rideReq.amountCents)
        assertNull(rideReq.amountRupees)
    }

    @Test
    fun checkoutSessionStore_isolatesRideAndWalletAcrossProcessRecreationAndBlocksDuplicates() {
        val backingStorage = InMemoryCheckoutStorage()
        val storeBeforeRecreation = CheckoutSessionStore(backingStorage)

        storeBeforeRecreation.saveSession(
            CheckoutSession(
                orderId = "order_ride_100",
                backendPaymentId = "pay_backend_ride_100",
                checkoutType = CheckoutFlowType.RIDE_FARE,
                rideId = "ride_uuid_100",
                userId = "user_alpha",
                amountCents = 14500,
                currency = "INR",
                idempotencyKey = "idem_ride_100",
                state = CheckoutSessionState.ORDER_CREATED
            )
        )
        storeBeforeRecreation.markCheckoutOpen("order_ride_100")

        storeBeforeRecreation.saveSession(
            CheckoutSession(
                orderId = "order_topup_200",
                backendPaymentId = "pay_backend_topup_200",
                checkoutType = CheckoutFlowType.WALLET_TOPUP,
                rideId = null,
                userId = "user_alpha",
                amountCents = 50000,
                currency = "INR",
                idempotencyKey = "idem_topup_200",
                state = CheckoutSessionState.ORDER_CREATED
            )
        )
        storeBeforeRecreation.markCheckoutOpen("order_topup_200")

        // Simulate Activity / process death recreation
        val restoredStore = CheckoutSessionStore(backingStorage)
        assertTrue(restoredStore.resolveSuccessCallback("order_unknown_999", "pay_gw_1", "sig_1", "user_alpha") is CallbackResolutionResult.UnknownOrder)
        assertTrue(restoredStore.resolveSuccessCallback("", "pay_gw_1", "sig_1", "user_alpha") is CallbackResolutionResult.MissingIdentity)

        // Ride callback resolves strictly by orderId to RIDE_FARE + user_alpha
        val rideBegin = restoredStore.tryBeginVerification("order_ride_100", "pay_gw_ride_1", "sig_ride_1", "user_alpha")
        assertNotNull(rideBegin)
        assertEquals(CheckoutSessionState.VERIFICATION_PENDING, rideBegin!!.state)
        assertEquals(CheckoutFlowType.RIDE_FARE, rideBegin.checkoutType)
        assertEquals("ride_uuid_100", rideBegin.rideId)

        // Duplicate callback while VERIFICATION_PENDING is suppressed
        assertNull(restoredStore.tryBeginVerification("order_ride_100", "pay_gw_ride_1", "sig_ride_1", "user_alpha"))

        restoredStore.markVerifiedAndClearIntentKey("order_ride_100", "RIDE_FARE_user_alpha_ride_uuid_100")
        assertEquals(CheckoutSessionState.VERIFIED, restoredStore.getSessionByOrderId("order_ride_100")?.state)

        // Wallet Top-up session remains isolated and transitions across retryable -> verified
        val walletBegin = restoredStore.tryBeginVerification("order_topup_200", "pay_gw_topup_1", "sig_topup_1", "user_alpha")
        assertNotNull(walletBegin)
        restoredStore.markRetryableFailure("order_topup_200", "Temporary network timeout")
        val retryable = restoredStore.getRetryableSession(CheckoutFlowType.WALLET_TOPUP, "user_alpha")
        assertNotNull(retryable)
        assertEquals(CheckoutSessionState.VERIFICATION_RETRYABLE, retryable!!.state)
        assertNull(restoredStore.getRetryableSession(CheckoutFlowType.RIDE_FARE, "user_alpha"))
    }

    @Test
    fun terminal4xxFailuresNeverAppearInRetryAndOldSupersededOrdersAreRejected() {
        val storage = InMemoryCheckoutStorage()
        val store = CheckoutSessionStore(storage)

        store.saveSession(
            CheckoutSession(
                orderId = "order_ride_old",
                backendPaymentId = "pay_1",
                checkoutType = CheckoutFlowType.RIDE_FARE,
                rideId = "ride_77",
                userId = "user_alpha",
                amountCents = 12000,
                currency = "INR",
                idempotencyKey = "idem_old",
                state = CheckoutSessionState.ORDER_CREATED
            ),
            nowMs = 1000L
        )
        // New checkout order for the same ride supersedes the older open order
        store.saveSession(
            CheckoutSession(
                orderId = "order_ride_new",
                backendPaymentId = "pay_1",
                checkoutType = CheckoutFlowType.RIDE_FARE,
                rideId = "ride_77",
                userId = "user_alpha",
                amountCents = 12000,
                currency = "INR",
                idempotencyKey = "idem_new",
                state = CheckoutSessionState.ORDER_CREATED
            ),
            nowMs = 2000L
        )

        assertEquals(CheckoutSessionState.EXPIRED, store.getSessionByOrderId("order_ride_old")?.state)
        assertTrue(store.resolveSuccessCallback("order_ride_old", "pay_gw", "sig", "user_alpha") is CallbackResolutionResult.OldOrderSuperseded)

        // Start verification on new order and fail it terminally (e.g., HTTP 400 invalid signature)
        val started = store.tryBeginVerification("order_ride_new", "pay_gw_2", "bad_sig", "user_alpha", nowMs = 2500L)
        assertNotNull(started)
        store.markTerminalAndClearIntentKey("order_ride_new", "RIDE_FARE_user_alpha_ride_77", CheckoutSessionState.TERMINAL_FAILURE, "Invalid signature")
        assertNull(store.getRetryableSession(CheckoutFlowType.RIDE_FARE, "user_alpha"))
        assertTrue(store.resolveSuccessCallback("order_ride_new", "pay_gw_2", "bad_sig", "user_alpha") is CallbackResolutionResult.TerminalState)
    }

    @Test
    fun missingOrderIdAndWrongUserCallbacksEnterSafeNonContaminatingStates() {
        val storage = InMemoryCheckoutStorage()
        val store = CheckoutSessionStore(storage)

        store.saveSession(
            CheckoutSession(
                orderId = "order_wallet_open",
                backendPaymentId = "pay_w1",
                checkoutType = CheckoutFlowType.WALLET_TOPUP,
                rideId = null,
                userId = "user_owner",
                amountCents = 25000,
                currency = "INR",
                idempotencyKey = "idem_w1",
                state = CheckoutSessionState.ORDER_CREATED
            )
        )
        store.saveSession(
            CheckoutSession(
                orderId = "order_ride_waiting",
                backendPaymentId = "pay_r1",
                checkoutType = CheckoutFlowType.RIDE_FARE,
                rideId = "ride_99",
                userId = "user_owner",
                amountCents = 18000,
                currency = "INR",
                idempotencyKey = "idem_r1",
                state = CheckoutSessionState.ORDER_CREATED
            )
        )
        // Only wallet checkout was actually opened
        store.markCheckoutOpen("order_wallet_open")

        // Callback without orderId affects ONLY CHECKOUT_OPEN session -> RECONCILIATION_REQUIRED, leaving RIDE_FARE untouched
        val affected = store.markOpenCheckoutReconciliationRequired("Missing order_id", "user_owner")
        assertEquals(1, affected.size)
        assertEquals("order_wallet_open", affected.first().orderId)
        assertEquals(CheckoutSessionState.RECONCILIATION_REQUIRED, store.getSessionByOrderId("order_wallet_open")?.state)
        assertEquals(CheckoutSessionState.ORDER_CREATED, store.getSessionByOrderId("order_ride_waiting")?.state)

        // Wrong user attempting callback on user_owner's ride order becomes TERMINAL_FAILURE
        val wrongUserRes = store.resolveSuccessCallback("order_ride_waiting", "pay_gw_9", "sig_9", "attacker_user")
        assertTrue(wrongUserRes is CallbackResolutionResult.OwnershipMismatch)
        assertEquals(CheckoutSessionState.TERMINAL_FAILURE, store.getSessionByOrderId("order_ride_waiting")?.state)
        assertNull(store.getRetryableSession(CheckoutFlowType.RIDE_FARE, "user_owner"))
    }

    @Test
    fun razorpayPublicKeyValidator_rejectsMissingAndPlaceholderKeys() {
        assertFalse(CheckoutSessionStore.isValidRazorpayPublicKey(null))
        assertFalse(CheckoutSessionStore.isValidRazorpayPublicKey(""))
        assertFalse(CheckoutSessionStore.isValidRazorpayPublicKey("rzp_test_placeholder"))
        assertFalse(CheckoutSessionStore.isValidRazorpayPublicKey("rzp_short"))
        assertTrue(CheckoutSessionStore.isValidRazorpayPublicKey("rzp_test_ValidKey1234"))
        assertTrue(CheckoutSessionStore.isValidRazorpayPublicKey("rzp_live_ValidKey1234"))
    }

    @Test
    fun walletTopupReconciliation_preservesIdentityAcrossRetriesAndDeserializesBalance() {
        val storage = InMemoryCheckoutStorage()
        val store = CheckoutSessionStore(storage)

        store.saveSession(
            CheckoutSession(
                orderId = "order_U76ScIGBuZoVTV",
                backendPaymentId = "86f4d523-b1c3-4d1d-858a-1f1e81a517c1",
                checkoutType = CheckoutFlowType.WALLET_TOPUP,
                rideId = null,
                userId = "rider_250",
                amountCents = 25000,
                currency = "INR",
                idempotencyKey = "topup_idem_250",
                keyId = "rzp_live_U4I27pgOa04qca",
                state = CheckoutSessionState.CHECKOUT_OPEN
            )
        )

        // Signature failure / callback verification rejection marks RECONCILIATION_REQUIRED while preserving identity
        val marked = store.markReconciliationRequired(
            orderId = "order_U76ScIGBuZoVTV",
            reason = "Cryptographic verification failed: Invalid Razorpay signature.",
            paymentId = "pay_U76TWjnghrrGbv",
            signature = "deadbeef"
        )
        assertNotNull(marked)
        assertEquals(CheckoutSessionState.RECONCILIATION_REQUIRED, marked!!.state)
        assertEquals("pay_U76TWjnghrrGbv", marked.paymentId)
        assertEquals("rzp_live_U4I27pgOa04qca", marked.keyId)

        // Restorable / reconcilable lookup retains the exact order + payment identity for recovery
        val reconcilable = store.getReconcilableSession(CheckoutFlowType.WALLET_TOPUP, "rider_250")
        assertNotNull(reconcilable)
        assertEquals("order_U76ScIGBuZoVTV", reconcilable!!.orderId)
        assertEquals("pay_U76TWjnghrrGbv", reconcilable.paymentId)

        // Reconcile response payload parses balance_rupees and balance_cents cleanly
        val reconcileJson = """
            {
              "status": "ALREADY_PROCESSED",
              "message": "Payment was already verified and credited.",
              "payment_id": "pay_U76TWjnghrrGbv",
              "order_id": "order_U76ScIGBuZoVTV",
              "amount_rupees": 250.0,
              "balance_cents": 25000,
              "balance_rupees": 250.0
            }
        """.trimIndent()
        val parsed = gson.fromJson(reconcileJson, TopupVerifyResponse::class.java)
        assertEquals("ALREADY_PROCESSED", parsed.status)
        assertEquals(25000, parsed.balanceCents)
        assertEquals(250.0, parsed.balanceRupees, 0.01)

        // Completing reconciliation clears intent key & transitions session to VERIFIED
        store.markVerifiedAndClearIntentKey("order_U76ScIGBuZoVTV", "WALLET_TOPUP_rider_250_25000")
        assertEquals(CheckoutSessionState.VERIFIED, store.getSessionByOrderId("order_U76ScIGBuZoVTV")?.state)
        assertNull(store.getReconcilableSession(CheckoutFlowType.WALLET_TOPUP, "rider_250"))
    }

    @Test
    fun historicalTerminalFailureSession_promotesToReconciliationWithoutLosingIdentityAndChecksAllGatewayOutcomes() = runBlocking {
        val store = CheckoutSessionStore(InMemoryCheckoutStorage())
        store.saveSession(
            CheckoutSession(
                orderId = "order_U750IqirjornfD",
                backendPaymentId = "b0e09cf5-b758-4810-8227-0c713e3376f4",
                checkoutType = CheckoutFlowType.WALLET_TOPUP,
                rideId = null,
                userId = "rider_owner_1",
                amountCents = 25000,
                currency = "INR",
                idempotencyKey = "wtop_hist_01",
                keyId = "rzp_live_U4I27pgOa04qca",
                paymentId = "pay_hist_preserved_1",
                signature = "sig_hist_preserved_1",
                failureReason = "Cryptographic verification failed: Invalid Razorpay signature.",
                state = CheckoutSessionState.TERMINAL_FAILURE
            )
        )

        // Wrong user cannot promote owner's historical TERMINAL_FAILURE session
        assertNull(store.promoteTerminalSessionForReconciliation("order_U750IqirjornfD", currentUserId = "attacker_user"))
        assertEquals(CheckoutSessionState.TERMINAL_FAILURE, store.getSessionByOrderId("order_U750IqirjornfD")?.state)

        // Historical recoverable list includes TERMINAL_FAILURE for owner only
        val histList = store.getHistoricalRecoverableSessions(CheckoutFlowType.WALLET_TOPUP, "rider_owner_1")
        assertEquals(1, histList.size)
        assertEquals("order_U750IqirjornfD", histList.first().orderId)

        var walletRefreshCalls = 0
        var pendingRefreshCalls = 0
        var capturedPayload: TopupReconcileRequest? = null

        // 1. UNPAID -> stays in RECONCILIATION_REQUIRED with preserved identity, zero balance forgery
        RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U750IqirjornfD",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = { req ->
                capturedPayload = req
                Response.success(
                    TopupVerifyResponse(
                        status = "UNPAID",
                        message = "No completed payment found on Razorpay for this order yet.",
                        orderId = req.razorpayOrderId,
                        balanceCents = 0,
                        balanceRupees = 0.0
                    )
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 0, balanceRupees = 0.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        assertEquals("order_U750IqirjornfD", capturedPayload?.razorpayOrderId)
        assertEquals("pay_hist_preserved_1", capturedPayload?.razorpayPaymentId)
        val afterUnpaid = store.getSessionByOrderId("order_U750IqirjornfD")!!
        assertEquals(CheckoutSessionState.RECONCILIATION_REQUIRED, afterUnpaid.state)
        assertEquals("pay_hist_preserved_1", afterUnpaid.paymentId)
        assertEquals("sig_hist_preserved_1", afterUnpaid.signature)
        assertTrue(RiderRepository.topupState.value is RiderRepository.TopupState.ReconciliationRequired)

        // 2. AUTHORIZED -> AuthorizedPending, awaits capture
        RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U750IqirjornfD",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = { req ->
                Response.success(
                    TopupVerifyResponse(
                        status = "AUTHORIZED",
                        message = "Payment is authorized by Razorpay and awaiting capture.",
                        orderId = req.razorpayOrderId,
                        balanceCents = 0,
                        balanceRupees = 0.0
                    )
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 0, balanceRupees = 0.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        assertEquals(CheckoutSessionState.PAYMENT_AUTHORIZED, store.getSessionByOrderId("order_U750IqirjornfD")?.state)
        assertTrue(RiderRepository.topupState.value is RiderRepository.TopupState.AuthorizedPending)

        // 3. FAILED -> TERMINAL_FAILURE while still preserving identity for any future check
        RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U750IqirjornfD",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = { req ->
                Response.success(
                    TopupVerifyResponse(
                        status = "FAILED",
                        message = "Gateway reported failure.",
                        orderId = req.razorpayOrderId,
                        balanceCents = 0,
                        balanceRupees = 0.0
                    )
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 0, balanceRupees = 0.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        val afterFailed = store.getSessionByOrderId("order_U750IqirjornfD")!!
        assertEquals(CheckoutSessionState.TERMINAL_FAILURE, afterFailed.state)
        assertEquals("pay_hist_preserved_1", afterFailed.paymentId)
        assertTrue(RiderRepository.topupState.value is RiderRepository.TopupState.Error)

        // 4. Wrong owner HTTP 403 -> Error returned without crediting
        val wrongOwnerRes = RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U750IqirjornfD",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = {
                Response.error(
                    403,
                    """{"detail":"Access denied: You do not own this payment order."}""".toResponseBody("application/json".toMediaType())
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 0, balanceRupees = 0.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        assertTrue(wrongOwnerRes.isFailure)
        assertTrue(RiderRepository.topupState.value is RiderRepository.TopupState.Error)

        // 5. CAPTURED -> promoted cleanly from TERMINAL_FAILURE, reconciled to VERIFIED, wallet refreshed
        RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U750IqirjornfD",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = { req ->
                Response.success(
                    TopupVerifyResponse(
                        status = "SUCCESS",
                        message = "Captured gateway payment reconciled and credited to commuter wallet.",
                        paymentId = "pay_live_cap_250",
                        orderId = req.razorpayOrderId,
                        amountRupees = 250.0,
                        balanceCents = 25000,
                        balanceRupees = 250.0
                    )
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 25000, balanceRupees = 250.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        assertEquals(CheckoutSessionState.VERIFIED, store.getSessionByOrderId("order_U750IqirjornfD")?.state)
        val successState = RiderRepository.topupState.value as RiderRepository.TopupState.Success
        assertEquals(250.0, successState.balanceRupees, 0.01)

        // 6. Duplicate/historical server-only orderId without local session -> ALREADY_PROCESSED works via backend
        val dupRes = RiderRepository.reconcileWalletTopupByOrderIdInternal(
            orderId = "order_U76ScIGBuZoVTV",
            store = store,
            currentUserId = "rider_owner_1",
            reconcileCall = { req ->
                assertNull(req.razorpayPaymentId)
                Response.success(
                    TopupVerifyResponse(
                        status = "ALREADY_PROCESSED",
                        message = "Payment was already verified and credited.",
                        paymentId = "pay_U76TWjnghrrGbv",
                        orderId = req.razorpayOrderId,
                        amountRupees = 250.0,
                        balanceCents = 25000,
                        balanceRupees = 250.0
                    )
                )
            },
            refreshWalletCall = {
                walletRefreshCalls++
                Result.success(WalletBalanceDto(walletId = "w1", balanceCents = 25000, balanceRupees = 250.0))
            },
            refreshPendingCall = {
                pendingRefreshCalls++
                Result.success(emptyList())
            }
        )
        assertTrue(dupRes.isSuccess)
        assertEquals(6, walletRefreshCalls)
        assertEquals(5, pendingRefreshCalls)

        // Verify PendingWalletTopupOrderDto serialization
        val pendingJson = """{"payment_id":"b0e09cf5","order_id":"order_U750IqirjornfD","amount_cents":25000,"amount_rupees":250.0,"currency":"INR","status":"CREATED"}"""
        val pendingDto = gson.fromJson(pendingJson, PendingWalletTopupOrderDto::class.java)
        assertEquals("order_U750IqirjornfD", pendingDto.orderId)
        assertEquals(25000, pendingDto.amountCents)
    }
}
