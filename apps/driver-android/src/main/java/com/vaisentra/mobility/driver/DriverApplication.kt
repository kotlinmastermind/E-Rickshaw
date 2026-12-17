package com.vaisentra.mobility.driver

import android.app.Application
import android.util.Log
import com.vaisentra.mobility.driver.data.DriverLocationManager
import com.vaisentra.mobility.driver.data.DriverNetworkClient
import com.vaisentra.mobility.driver.data.DriverRepository
import com.vaisentra.mobility.driver.fcm.DriverFcmManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.Request

/**
 * DriverGo Application entry point.
 * Initializes base URLs, repositories, telemetry broadcasters and Supabase connection configs.
 */
class DriverApplication : Application() {

    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    companion object {
        lateinit var instance: DriverApplication
            private set
    }

    override fun onCreate() {
        super.onCreate()
        instance = this

        // Defer SharedPreferences/Keystore disk I/O, FCM setup, Mapbox native init, and keep-alive off Frame 1 & main thread.
        appScope.launch {
            DriverNetworkClient.init(this@DriverApplication)
            DriverRepository.seedConfiguredMapboxToken(DriverNetworkClient.mapboxPublicToken)
            DriverLocationManager.init(this@DriverApplication)
            DriverFcmManager.init(this@DriverApplication)
            DriverRepository.initProfilePhoto()
            // Re-register the canonical FCM token after every process start. The server may
            // have deactivated a token after an earlier FCM UNREGISTERED response.
            DriverFcmManager.syncTokenIfAuthenticated(this@DriverApplication, force = true)
            delay(2_000L)
            if (DriverNetworkClient.isAuthenticated()) {
                DriverRepository.ensureMapboxTokenReady(context = this@DriverApplication)
            }
        }

        // Retrofit and WebSocket clients both read DriverNetworkClient.baseUrl.
        warmupAndKeepAliveBackend()
    }

    private fun warmupAndKeepAliveBackend() {
        appScope.launch {
            delay(2_500L)
            val client = DriverNetworkClient.newRawHttpClient(timeoutSeconds = 45L)
            while (true) {
                val pingUrl = "${DriverNetworkClient.baseUrl.trimEnd('/')}/health/live"
                try {
                    val request = Request.Builder()
                        .url(pingUrl)
                        .header("Accept", "application/json")
                        .header("User-Agent", "DriverGo-Warmup-Ping")
                        .build()
                    val response = client.newCall(request).execute()
                    response.close()
                    Log.d("DriverApp", "Backend keep-alive ping success: ${response.code}")
                } catch (e: Exception) {
                    Log.w("DriverApp", "Backend warmup ping pending or retry: ${e.message}")
                }
                // Ping every 9 minutes (Render free tier spins down after 15 minutes of inactivity).
                delay(9 * 60 * 1000L)
            }
        }
    }
}
