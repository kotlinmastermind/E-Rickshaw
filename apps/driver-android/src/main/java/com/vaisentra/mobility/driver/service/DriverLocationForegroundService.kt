package com.vaisentra.mobility.driver.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.vaisentra.mobility.driver.MainActivity
import com.vaisentra.mobility.driver.data.DriverLocationManager
import com.vaisentra.mobility.driver.data.DriverNetworkClient
import com.vaisentra.mobility.driver.data.DriverRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Keeps native driver GPS and the backend heartbeat alive while the driver has
 * explicitly enabled duty. The persistent notification makes location sharing
 * visible and provides a direct route back to the app.
 */
class DriverLocationForegroundService : Service() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var restoreJob: Job? = null
    @Volatile private var dutyVerificationGeneration = 0

    companion object {
        private const val TAG = "DriverLocationService"
        private const val CHANNEL_ID = "driver_location_tracking"
        private const val NOTIFICATION_ID = 9184
        private const val ACTION_START = "com.vaisentra.mobility.driver.action.START_LOCATION"

        fun start(context: Context) {
            val appContext = context.applicationContext
            if (!DriverLocationManager.hasLocationPermission(appContext)) {
                Log.w(TAG, "Location foreground service not started: location permission is missing.")
                return
            }
            val intent = Intent(appContext, DriverLocationForegroundService::class.java).setAction(ACTION_START)
            try {
                ContextCompat.startForegroundService(appContext, intent)
            } catch (error: Exception) {
                Log.e(TAG, "Unable to start the driver location foreground service.", error)
            }
        }

        fun stop(context: Context) {
            val appContext = context.applicationContext
            appContext.stopService(Intent(appContext, DriverLocationForegroundService::class.java))
        }
    }

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            startForeground(NOTIFICATION_ID, buildNotification())
            if (!DriverLocationManager.hasLocationPermission(this)) {
                Log.w(TAG, "Location service stopped because location permission is unavailable.")
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelfResult(startId)
                return START_NOT_STICKY
            }

            DriverLocationManager.init(applicationContext)

            // Verify committed backend duty on every start, including fresh on-duty transitions.
            // This also prevents a redelivered sticky intent from resuming GPS after duty was disabled.
            restoreBackendDutyState(startId)
        } catch (error: SecurityException) {
            Log.e(TAG, "Location foreground service could not access device location.", error)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelfResult(startId)
            return START_NOT_STICKY
        } catch (error: Exception) {
            Log.e(TAG, "Location foreground service startup failed.", error)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelfResult(startId)
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    private fun restoreBackendDutyState(startId: Int) {
        // A new start command represents a newer committed duty transition. Cancel any
        // older verification so an earlier offline result cannot stop the newer session.
        val generation = ++dutyVerificationGeneration
        restoreJob?.cancel()
        restoreJob = serviceScope.launch {
            repeat(10) {
                if (generation != dutyVerificationGeneration) return@launch
                if (DriverNetworkClient.isAuthenticated()) {
                    val result = DriverRepository.fetchDriverAvailability(syncLocationService = false)
                    if (generation != dutyVerificationGeneration) return@launch
                    val availability = result.getOrNull()
                    if (availability != null) {
                        if (availability.isOnline) {
                            DriverLocationManager.startTracking(this@DriverLocationForegroundService)
                            updateNotification(
                                title = "Vaisentra driver duty is active",
                                content = "Live location is shared while you are on duty for ride dispatch."
                            )
                            Log.i(TAG, "Backend confirmed on-duty; live location tracking started.")
                        } else {
                            Log.i(TAG, "Backend duty is offline; removing the restored location service.")
                            stopForeground(STOP_FOREGROUND_REMOVE)
                            stopSelfResult(startId)
                        }
                        return@launch
                    }
                }
                delay(1_500L)
            }

            // Do not keep an unverified location-sharing session running indefinitely.
            Log.w(TAG, "Could not verify backend duty after process recreation; stopping location service.")
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelfResult(startId)
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Driver live location sharing",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Visible while the driver is on duty and sharing live location for dispatch."
            }
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .createNotificationChannel(channel)
        }
    }

    private fun updateNotification(title: String, content: String) {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.notify(NOTIFICATION_ID, buildNotification(title, content))
    }

    private fun buildNotification(
        title: String = "Verifying driver duty status",
        content: String = "Checking server status before sharing live location."
    ): Notification {
        val openApp = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            NOTIFICATION_ID,
            openApp,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(title)
            .setContentText(content)
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentIntent(pendingIntent)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        dutyVerificationGeneration++
        restoreJob?.cancel()
        serviceScope.cancel()
        DriverLocationManager.onDriverOnlineStatusChanged(false)
        DriverLocationManager.stopTracking()
        super.onDestroy()
    }
}
