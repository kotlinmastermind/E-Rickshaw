package com.vaisentra.mobility.driver

import android.app.Application
import android.util.Log
import com.mapbox.common.MapboxOptions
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

        // Restore a saved custom endpoint in debug builds, or retain BuildConfig.API_BASE_URL.
        DriverNetworkClient.init(this)
        DriverLocationManager.init(this)
        DriverFcmManager.init(this)

        // Seed build-time Mapbox token if present before first map render.
        val buildTimeMapboxToken = getString(R.string.mapbox_access_token).trim()
        if (buildTimeMapboxToken.isNotBlank()) {
            MapboxOptions.accessToken = buildTimeMapboxToken
            DriverRepository.setMapboxToken(buildTimeMapboxToken)
        }

        // Defer non-critical disk/Firebase/network startup off pre-first-frame UI thread.
        appScope.launch {
            DriverRepository.initProfilePhoto()
            DriverFcmManager.syncTokenIfAuthenticated(this@DriverApplication)
            DriverRepository.fetchMapConfig()
        }

        // Retrofit and WebSocket clients both read DriverNetworkClient.baseUrl.
        warmupAndKeepAliveBackend()
    }

    private fun warmupAndKeepAliveBackend() {
        appScope.launch {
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
