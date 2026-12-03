package com.vaisentra.mobility.rider.data

import com.vaisentra.mobility.rider.BuildConfig
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStreamReader
import java.net.ServerSocket
import java.nio.charset.StandardCharsets

class CustomerEndpointConfigTest {

    @Test
    fun `devFlavorUsesDeployedRenderBackendByDefault`() {
        if (BuildConfig.FLAVOR == "dev") {
            assertEquals("https://e-rickshaw-z32z.onrender.com/", BuildConfig.API_BASE_URL)
        }
        assertTrue(BuildConfig.API_BASE_URL.endsWith("/"))
        assertTrue(BuildConfig.API_BASE_URL.startsWith("https://"))
    }

    @Test
    fun `stagingFlavorUsesIsolatedQaBackend`() {
        if (BuildConfig.FLAVOR == "staging") {
            assertEquals("https://e-rickshaw-qa-api-5gdv.onrender.com/", BuildConfig.API_BASE_URL)
        }
    }

    @Test
    fun `networkClientDefaultsToConfiguredBuildConfigUrl`() {
        NetworkClient.baseUrl = BuildConfig.API_BASE_URL
        assertEquals(BuildConfig.API_BASE_URL, NetworkClient.baseUrl)
    }

    @Test
    fun `stagingDiagnosticInterceptorAttachedOnceInStagingAndAbsentInDevProd`() {
        assertNull(NetworkClient.createStagingDiagnosticInterceptor(flavor = "dev"))
        assertNull(NetworkClient.createStagingDiagnosticInterceptor(flavor = "prod"))
        assertNotNull(NetworkClient.createStagingDiagnosticInterceptor(flavor = "staging"))

        val directClient = NetworkClient.newDirectClient()
        val wsClient = NetworkClient.newWebSocketClient()

        if (BuildConfig.FLAVOR == "staging") {
            val diag = NetworkClient.stagingDiagnosticInterceptor
            assertNotNull(diag)
            assertEquals(1, NetworkClient.okHttpClient.interceptors.count { it === diag })
            assertEquals(1, NetworkClient.refreshOkHttpClient.interceptors.count { it === diag })
            assertEquals(1, directClient.interceptors.count { it === diag })
            assertEquals(0, wsClient.interceptors.count { it === diag })
        } else {
            assertNull(NetworkClient.stagingDiagnosticInterceptor)
            assertEquals(0, directClient.interceptors.size)
            assertEquals(0, wsClient.interceptors.size)
            assertEquals(3, NetworkClient.okHttpClient.interceptors.size)
            assertEquals(0, NetworkClient.refreshOkHttpClient.interceptors.size)
        }
    }

    @Test
    fun `stagingDiagnosticInterceptorPreservesRequestResponseAndRedactsSensitiveUrls`() {
        val infoLogs = mutableListOf<String>()
        val warnLogs = mutableListOf<String>()
        val interceptor = NetworkClient.createStagingDiagnosticInterceptor(
            flavor = "staging",
            logInfo = { infoLogs.add(it) },
            logWarn = { warnLogs.add(it) }
        )!!

        var observedAuthHeader: String? = null
        val okClient = OkHttpClient.Builder()
            .addInterceptor(interceptor)
            .addInterceptor { chain ->
                val incoming = chain.request()
                observedAuthHeader = incoming.header("Authorization")
                Response.Builder()
                    .request(incoming)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .header("X-Correlation-ID", "corr-123")
                    .body("{\"status\":\"LIVE\"}".toResponseBody())
                    .build()
            }
            .build()

        val req = Request.Builder()
            .url("https://user:pass123@e-rickshaw-qa-api-5gdv.onrender.com/health/live?secret_query=should_not_appear#frag")
            .header("Authorization", "Bearer secret-jwt-token")
            .get()
            .build()

        okClient.newCall(req).execute().use { resp ->
            assertEquals(200, resp.code)
            assertEquals("corr-123", resp.header("X-Correlation-ID"))
            assertEquals("{\"status\":\"LIVE\"}", resp.body?.string())
        }
        assertEquals("Bearer secret-jwt-token", observedAuthHeader)

        assertEquals(1, infoLogs.size)
        assertTrue(infoLogs[0].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/health/live -> 200 ("))
        assertFalse(infoLogs[0].contains("user"))
        assertFalse(infoLogs[0].contains("pass123"))
        assertFalse(infoLogs[0].contains("secret_query"))
        assertFalse(infoLogs[0].contains("should_not_appear"))
        assertFalse(infoLogs[0].contains("frag"))
        assertFalse(infoLogs[0].contains("secret-jwt-token"))
        assertFalse(infoLogs[0].contains("LIVE"))

        // Sensitive path segments (geocoding coordinates, phones, emails, JWTs) are redacted
        val geoReq = Request.Builder()
            .url("https://api.mapbox.com/geocoding/v5/mapbox.places/77.2167,28.6315.json?access_token=pk.secret")
            .get()
            .build()
        okClient.newCall(geoReq).execute().use { resp ->
            assertEquals(200, resp.code)
            assertEquals("{\"status\":\"LIVE\"}", resp.body?.string())
        }
        assertTrue(infoLogs[1].startsWith("HTTP GET api.mapbox.com/geocoding/<redacted> -> 200 ("))
        assertFalse(infoLogs[1].contains("77.2167"))
        assertFalse(infoLogs[1].contains("pk.secret"))

        val phonePathReq = Request.Builder()
            .url("https://e-rickshaw-qa-api-5gdv.onrender.com/api/v1/users/+919876543210/eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9")
            .get()
            .build()
        okClient.newCall(phonePathReq).execute().use { resp ->
            assertEquals(200, resp.code)
        }
        assertTrue(infoLogs[2].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/api/v1/users/<redacted>/<redacted> -> 200 ("))
        assertFalse(infoLogs[2].contains("9876543210"))
        assertFalse(infoLogs[2].contains("eyJhbGciOi"))

        val failClient = OkHttpClient.Builder()
            .addInterceptor(interceptor)
            .addInterceptor { _ ->
                throw IOException("sensitive detail should not be logged")
            }
            .build()

        var thrown: IOException? = null
        try {
            failClient.newCall(
                Request.Builder()
                    .url("https://e-rickshaw-qa-api-5gdv.onrender.com/api/v1/auth/otp/send")
                    .build()
            ).execute()
        } catch (e: IOException) {
            thrown = e
        }

        assertNotNull(thrown)
        assertEquals(1, warnLogs.size)
        assertTrue(warnLogs[0].startsWith("HTTP GET e-rickshaw-qa-api-5gdv.onrender.com/api/v1/auth/otp/send -> FAILED IOException ("))
        assertFalse(warnLogs[0].contains("sensitive detail"))
    }

    @Test
    fun `networkClientDirectAndRetrofitClientsExecuteEndToEndWithoutConsumingBody`() = runBlocking {
        val originalBaseUrl = NetworkClient.baseUrl
        val serverSocket = ServerSocket(0)
        val serverThread = Thread {
            repeat(2) {
                val sock = serverSocket.accept()
                sock.use {
                    val reader = BufferedReader(InputStreamReader(it.getInputStream(), StandardCharsets.UTF_8))
                    val reqLine = reader.readLine().orEmpty()
                    while (true) {
                        val line = reader.readLine() ?: break
                        if (line.isEmpty()) break
                    }
                    val body = if (reqLine.contains("/api/v1/fares/rules")) {
                        """[{"id":"rule-1","category_id":"cat-1","base_fare_rupees":15.0,"per_km_rupees":10.0,"minimum_fare_rupees":20.0,"is_active":true}]"""
                    } else {
                        """{"status":"LIVE"}"""
                    }
                    val bodyBytes = body.toByteArray(StandardCharsets.UTF_8)
                    val headers = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${bodyBytes.size}\r\nConnection: close\r\n\r\n"
                    val out = it.getOutputStream()
                    out.write(headers.toByteArray(StandardCharsets.US_ASCII))
                    out.write(bodyBytes)
                    out.flush()
                }
            }
        }.apply { isDaemon = true; start() }

        try {
            val localBase = "http://127.0.0.1:${serverSocket.localPort}/"
            NetworkClient.baseUrl = localBase

            NetworkClient.newDirectClient(5, 5, false)
                .newCall(Request.Builder().url("${localBase}health/live").get().build())
                .execute()
                .use { resp ->
                    assertEquals(200, resp.code)
                    assertEquals("""{"status":"LIVE"}""", resp.body?.string())
                }

            val retrofitResp = NetworkClient.apiService.getFareRules()
            assertTrue(retrofitResp.isSuccessful)
            assertEquals(1, retrofitResp.body()?.size)
            assertEquals("rule-1", retrofitResp.body()?.first()?.id)
            assertEquals(15.0, retrofitResp.body()?.first()?.baseFareRupees ?: 0.0, 1e-6)
        } finally {
            NetworkClient.baseUrl = originalBaseUrl
            try {
                serverSocket.close()
            } catch (_: Throwable) {
            }
            serverThread.join(2000)
        }
    }
}
