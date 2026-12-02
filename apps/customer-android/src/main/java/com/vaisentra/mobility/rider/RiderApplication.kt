package com.vaisentra.mobility.rider

import android.app.Application
import android.util.Log
import com.vaisentra.mobility.rider.data.NetworkClient
import com.vaisentra.mobility.rider.data.RiderRepository
import com.vaisentra.mobility.rider.fcm.RiderFcmManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.Request

class RiderApplication : Application() {

    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onCreate() {
        super.onCreate()
        Log.i("RiderGo", "RiderGo Application initialized with Material 3 & FastAPI network client.")

        // Load persisted auth and Mapbox configuration before any startup UI composition.
        NetworkClient.init(this)

        // Defer FCM initialization, Mapbox SDK token registration, and keep-alive warmup off the main thread.
        appScope.launch {
            RiderFcmManager.init(this@RiderApplication)
            RiderFcmManager.syncTokenIfAuthenticated(this@RiderApplication)
            RiderRepository.ensureMapboxTokenReady()
        }

        warmupAndKeepAliveBackend(NetworkClient.baseUrl)
    }

    private fun warmupAndKeepAliveBackend(targetUrl: String) {
        appScope.launch {
            val client = NetworkClient.newDirectClient(
                connectTimeoutSeconds = 45,
                readTimeoutSeconds = 45,
                retryOnConnectionFailure = true
            )

            val pingUrl = "${targetUrl.trimEnd('/')}/health/live"
            while (true) {
                try {
                    val request = Request.Builder()
                        .url(pingUrl)
                        .header("Accept", "application/json")
                        .header("User-Agent", "RiderGo-Warmup-Ping")
                        .build()
                    val response = client.newCall(request).execute()
                    response.close()
                    Log.d("RiderApp", "Backend keep-alive ping success: ${response.code}")
                } catch (e: Exception) {
                    Log.w("RiderApp", "Backend warmup ping pending or retry: ${e.message}")
                }
                // Ping every 9 minutes while the app process is alive.
                delay(9 * 60 * 1000L)
            }
        }
    }
}
