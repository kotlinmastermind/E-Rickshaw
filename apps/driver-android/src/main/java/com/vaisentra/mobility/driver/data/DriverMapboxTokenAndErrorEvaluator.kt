package com.vaisentra.mobility.driver.data

enum class DriverMapboxErrorKind {
    NONE,
    INVALID_TOKEN,
    UNAUTHORIZED_401,
    FORBIDDEN_403,
    INVALID_STYLE,
    NETWORK_ERROR,
    TILE_LOAD_ERROR,
    UNKNOWN
}

data class DriverMapboxErrorClassification(
    val kind: DriverMapboxErrorKind,
    val title: String,
    val userMessage: String,
    val httpStatusCode: Int? = null,
    val canRetry: Boolean = true
)

data class DriverMapboxAccessCheckResult(
    val isReady: Boolean,
    val styleHttpCode: Int? = null,
    val tileHttpCode: Int? = null,
    val classification: DriverMapboxErrorClassification? = null
)

/**
 * Pure Kotlin Mapbox token validation, style/tile URL construction, and error classification
 * matching Customer Android so both apps enforce identical public-token guardrails.
 */
object DriverMapboxTokenAndErrorEvaluator {

    private val PLACEHOLDER_FRAGMENTS = listOf(
        "placeholder",
        "changeme",
        "your_token",
        "your-token",
        "your_mapbox",
        "<mapbox",
        "example"
    )

    fun sanitizePublicToken(raw: String?): String {
        val trimmed = raw?.trim().orEmpty()
        return if (isValidPublicToken(trimmed)) trimmed else ""
    }

    fun isSecretToken(raw: String?): Boolean {
        val trimmed = raw?.trim().orEmpty()
        return trimmed.startsWith("sk.", ignoreCase = true)
    }

    fun isValidPublicToken(raw: String?): Boolean {
        val trimmed = raw?.trim().orEmpty()
        if (trimmed.length < 20) return false
        if (!trimmed.startsWith("pk.")) return false
        if (trimmed.any { it.isWhitespace() }) return false
        val lower = trimmed.lowercase()
        if (PLACEHOLDER_FRAGMENTS.any { lower.contains(it) }) return false
        return true
    }

    fun extractHttpStatusCode(rawMessage: String?): Int? {
        if (rawMessage.isNullOrBlank()) return null
        val match = Regex("""\b(401|403|404|429|500|502|503|504)\b""").find(rawMessage)
        return match?.groupValues?.getOrNull(1)?.toIntOrNull()
    }

    fun classifyMapError(
        rawMessage: String?,
        statusCode: Int? = extractHttpStatusCode(rawMessage),
        token: String? = null
    ): DriverMapboxErrorClassification {
        val cleanToken = token?.trim()
        if (isSecretToken(cleanToken)) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.INVALID_TOKEN,
                title = "Invalid Mapbox Token Type",
                userMessage = "A secret Mapbox sk. token was provided; mobile apps require a public pk. token.",
                httpStatusCode = statusCode
            )
        }
        if (cleanToken != null && !isValidPublicToken(cleanToken)) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.INVALID_TOKEN,
                title = "Map Token Unavailable",
                userMessage = "Mapbox public pk. token is missing or malformed.",
                httpStatusCode = statusCode
            )
        }

        val msg = rawMessage?.trim().orEmpty()
        val lower = msg.lowercase()

        if (statusCode == 403 || lower.contains("403") || lower.contains("forbidden")) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.FORBIDDEN_403,
                title = "Map Tiles Blocked (HTTP 403)",
                userMessage = "HTTP 403 Forbidden from Mapbox tiles/styles. Ensure the shared public pk. token allows mobile SDK requests without URL Referer restrictions.",
                httpStatusCode = 403
            )
        }
        if (statusCode == 401 || lower.contains("401") || lower.contains("not authorized") || lower.contains("invalid token")) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.UNAUTHORIZED_401,
                title = "Map Authentication Failed (HTTP 401)",
                userMessage = "Mapbox rejected the access token (HTTP 401 Unauthorized). Refresh configuration or update MAPBOX_PUBLIC_TOKEN.",
                httpStatusCode = 401
            )
        }
        if (statusCode == 404 || lower.contains("invalid style") || (lower.contains("style") && (lower.contains("not found") || lower.contains("parse") || lower.contains("load error")))) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.INVALID_STYLE,
                title = "Map Style Error",
                userMessage = if (msg.isNotBlank()) "Unable to load Mapbox style: $msg" else "Mapbox style URI could not be loaded.",
                httpStatusCode = statusCode
            )
        }
        if (lower.contains("timeout") || lower.contains("unable to resolve host") || lower.contains("network") || lower.contains("failed to connect") || lower.contains("connection")) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.NETWORK_ERROR,
                title = "Map Connection Issue",
                userMessage = if (msg.isNotBlank()) msg else "Network error while downloading map tiles.",
                httpStatusCode = statusCode
            )
        }
        if (lower.contains("tile")) {
            return DriverMapboxErrorClassification(
                kind = DriverMapboxErrorKind.TILE_LOAD_ERROR,
                title = "Map Tiles Unavailable",
                userMessage = msg.ifBlank { "Vector map tiles failed to load." },
                httpStatusCode = statusCode
            )
        }
        return DriverMapboxErrorClassification(
            kind = DriverMapboxErrorKind.UNKNOWN,
            title = "Map Tiles Unavailable",
            userMessage = msg.ifBlank { "Map failed to render. Dispatch and trip navigation logic remain active." },
            httpStatusCode = statusCode
        )
    }

    fun styleHttpUrl(styleUri: String, token: String): String {
        val cleanStyle = styleUri.trim()
        val path = when {
            cleanStyle.startsWith("mapbox://styles/") ->
                cleanStyle.removePrefix("mapbox://styles/").trim('/')
            else -> "mapbox/dark-v11"
        }
        return "https://api.mapbox.com/styles/v1/$path?access_token=$token"
    }

    fun tileProbeUrl(token: String): String =
        "https://api.mapbox.com/v4/mapbox.mapbox-streets-v8/14/12182/6961.vector.pbf?access_token=$token"

    fun verifyEndpointAccess(
        token: String?,
        styleUri: String = "mapbox://styles/mapbox/dark-v11",
        httpProbe: (String) -> Pair<Int, String?>
    ): DriverMapboxAccessCheckResult {
        val cleanToken = token?.trim().orEmpty()
        if (!isValidPublicToken(cleanToken)) {
            return DriverMapboxAccessCheckResult(
                isReady = false,
                classification = classifyMapError(null, token = cleanToken)
            )
        }

        val (styleCode, styleErr) = httpProbe(styleHttpUrl(styleUri, cleanToken))
        if (styleCode !in 200..299) {
            return DriverMapboxAccessCheckResult(
                isReady = false,
                styleHttpCode = styleCode,
                classification = classifyMapError(styleErr ?: "Style HTTP $styleCode", statusCode = styleCode, token = cleanToken)
            )
        }

        val (tileCode, tileErr) = httpProbe(tileProbeUrl(cleanToken))
        if (tileCode !in 200..299) {
            return DriverMapboxAccessCheckResult(
                isReady = false,
                styleHttpCode = styleCode,
                tileHttpCode = tileCode,
                classification = classifyMapError(tileErr ?: "Tile HTTP $tileCode", statusCode = tileCode, token = cleanToken)
            )
        }

        return DriverMapboxAccessCheckResult(
            isReady = true,
            styleHttpCode = styleCode,
            tileHttpCode = tileCode,
            classification = null
        )
    }
}
