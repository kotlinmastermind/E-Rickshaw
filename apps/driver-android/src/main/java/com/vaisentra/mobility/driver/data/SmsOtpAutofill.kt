package com.vaisentra.mobility.driver.data

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.util.Base64
import androidx.core.content.ContextCompat
import com.google.android.gms.auth.api.phone.SmsRetriever
import com.google.android.gms.common.api.CommonStatusCodes
import com.google.android.gms.common.api.Status
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.security.MessageDigest
import kotlin.coroutines.resume

/**
 * Receives only the app-addressed OTP delivered by Google Play services SMS Retriever.
 * No READ_SMS/RECEIVE_SMS permission is required. OTP values are memory-only.
 */
object SmsOtpAutofill {
    private val lock = Any()
    private val mutableCode = MutableStateFlow<String?>(null)
    val capturedCode: StateFlow<String?> = mutableCode.asStateFlow()

    private var receiverContext: Context? = null
    private var receiver: BroadcastReceiver? = null

    /**
     * Starts the five-minute SMS Retriever window and waits for Play services to
     * confirm that listening is active before returning the app hash to Twilio.
     * A null result means SMS Retriever is unavailable; manual input remains usable.
     */
    suspend fun start(context: Context): String? {
        val appContext = context.applicationContext
        mutableCode.value = null
        synchronized(lock) {
            unregisterLocked()
        }
        val appHash = calculateAppHash(appContext) ?: return null

        synchronized(lock) {
            val newReceiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) {
                    if (intent.action != SmsRetriever.SMS_RETRIEVED_ACTION) return

                    @Suppress("DEPRECATION")
                    val status = intent.getParcelableExtra<Status>(SmsRetriever.EXTRA_STATUS)
                    when (status?.statusCode) {
                        CommonStatusCodes.SUCCESS -> {
                            val message = intent.getStringExtra(SmsRetriever.EXTRA_SMS_MESSAGE).orEmpty()
                            mutableCode.value = parseOtpFromSms(message)
                            unregister()
                        }
                        CommonStatusCodes.TIMEOUT -> unregister()
                        else -> unregister()
                    }
                }
            }

            try {
                receiverContext = appContext
                receiver = newReceiver
                ContextCompat.registerReceiver(
                    appContext,
                    newReceiver,
                    IntentFilter(SmsRetriever.SMS_RETRIEVED_ACTION),
                    SmsRetriever.SEND_PERMISSION,
                    null,
                    ContextCompat.RECEIVER_EXPORTED
                )
            } catch (_: Exception) {
                unregisterLocked()
                return null
            }
        }

        val started = withTimeoutOrNull(5_000L) {
            suspendCancellableCoroutine { continuation ->
                try {
                    SmsRetriever.getClient(appContext)
                        .startSmsRetriever()
                        .addOnSuccessListener {
                            if (continuation.isActive) continuation.resume(true)
                        }
                        .addOnFailureListener {
                            if (continuation.isActive) continuation.resume(false)
                        }
                    continuation.invokeOnCancellation { unregister() }
                } catch (_: Exception) {
                    if (continuation.isActive) continuation.resume(false)
                }
            }
        } == true

        if (!started) {
            unregister()
            return null
        }
        return appHash
    }

    fun consumeCode() {
        mutableCode.value = null
    }

    fun stop() {
        mutableCode.value = null
        unregister()
    }

    private fun unregister() {
        synchronized(lock) {
            unregisterLocked()
        }
    }

    private fun unregisterLocked() {
        val context = receiverContext
        val registeredReceiver = receiver
        if (context != null && registeredReceiver != null) {
            runCatching { context.unregisterReceiver(registeredReceiver) }
        }
        receiverContext = null
        receiver = null
    }

    private fun calculateAppHash(context: Context): String? {
        return runCatching {
            val packageName = context.packageName
            val packageInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                context.packageManager.getPackageInfo(
                    packageName,
                    PackageManager.GET_SIGNING_CERTIFICATES
                )
            } else {
                @Suppress("DEPRECATION")
                context.packageManager.getPackageInfo(packageName, PackageManager.GET_SIGNATURES)
            }

            val signatures = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                packageInfo.signingInfo?.apkContentsSigners
            } else {
                @Suppress("DEPRECATION")
                packageInfo.signatures
            }

            // The SMS Retriever app hash is tied to the installed app signing identity.
            signatures
                ?.takeIf { it.size == 1 }
                ?.singleOrNull()
                ?.toCharsString()
                ?.let { signature -> calculateAppHash(packageName, signature) }
        }.getOrNull()
    }

    internal fun calculateAppHash(packageName: String, signatureChars: String): String? {
        if (packageName.isBlank() || signatureChars.isBlank()) return null
        return runCatching {
            val digest = MessageDigest.getInstance("SHA-256")
                .digest("$packageName $signatureChars".toByteArray(Charsets.UTF_8))
            val firstNineBytes = digest.copyOfRange(0, 9)
            Base64.encodeToString(firstNineBytes, Base64.NO_PADDING or Base64.NO_WRAP)
                .take(11)
                .takeIf { it.length == 11 }
        }.getOrNull()
    }

    internal fun parseOtpFromSms(message: String): String? {
        val matches = Regex("(?<!\\d)\\d{6}(?!\\d)")
            .findAll(message)
            .map { it.value }
            .distinct()
            .toList()
        return matches.singleOrNull()
    }
}
