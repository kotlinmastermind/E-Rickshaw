package com.vaisentra.mobility.driver.feature.auth

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.content.FileProvider
import com.vaisentra.mobility.driver.data.DriverDocumentDto
import com.vaisentra.mobility.driver.data.DriverRepository
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.Locale
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal data class DriverDocumentFormat(
    val mimeType: String,
    val extension: String,
)

internal fun detectDriverDocumentFormat(bytes: ByteArray): DriverDocumentFormat? {
    fun startsWith(prefix: ByteArray): Boolean =
        bytes.size >= prefix.size && prefix.indices.all { bytes[it] == prefix[it] }

    return when {
        startsWith(byteArrayOf(0x25, 0x50, 0x44, 0x46)) ->
            DriverDocumentFormat("application/pdf", "pdf")
        startsWith(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte())) ->
            DriverDocumentFormat("image/jpeg", "jpg")
        startsWith(byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)) ->
            DriverDocumentFormat("image/png", "png")
        bytes.size >= 12 &&
            bytes[0] == 0x52.toByte() &&
            bytes[1] == 0x49.toByte() &&
            bytes[2] == 0x46.toByte() &&
            bytes[3] == 0x46.toByte() &&
            bytes[8] == 0x57.toByte() &&
            bytes[9] == 0x45.toByte() &&
            bytes[10] == 0x42.toByte() &&
            bytes[11] == 0x50.toByte() ->
            DriverDocumentFormat("image/webp", "webp")
        else -> null
    }
}

/**
 * Opens an authenticated driver document from app-private cache.
 *
 * The device never navigates to a storage URL returned by the backend. The existing
 * authenticated content endpoint enforces driver ownership before the bytes are returned.
 */
internal object DriverDocumentViewer {
    private const val MAX_DOCUMENT_BYTES = 5L * 1024L * 1024L
    private const val CACHE_DIRECTORY = "driver-documents"
    private const val CACHE_RETENTION_MS = 24L * 60L * 60L * 1000L

    suspend fun open(context: Context, document: DriverDocumentDto): Result<Unit> {
        if (document.id.isBlank()) {
            return Result.failure(IllegalArgumentException("Document reference is missing."))
        }
        if (document.fileSizeBytes > MAX_DOCUMENT_BYTES) {
            return Result.failure(IllegalStateException("Document exceeds the 5 MB viewing limit."))
        }

        val contentResult = DriverRepository.fetchDocumentContentBytes(document.id)
        if (contentResult.isFailure) {
            return Result.failure(
                contentResult.exceptionOrNull()
                    ?: IllegalStateException("Authenticated document download failed.")
            )
        }

        val bytes = contentResult.getOrNull()
            ?: return Result.failure(IllegalStateException("Document content is unavailable."))
        if (bytes.isEmpty() || bytes.size.toLong() > MAX_DOCUMENT_BYTES) {
            return Result.failure(IllegalStateException("Document content is empty or exceeds the viewing limit."))
        }
        if (document.fileSizeBytes > 0 && document.fileSizeBytes != bytes.size.toLong()) {
            return Result.failure(IllegalStateException("Downloaded document size does not match its record."))
        }

        val format = detectDriverDocumentFormat(bytes)
            ?: return Result.failure(IllegalStateException("Downloaded file type is not supported."))

        val declaredMimeType = document.mimeType
            ?.substringBefore(';')
            ?.trim()
            ?.lowercase(Locale.ROOT)
            ?.takeIf { it.isNotEmpty() }
        if (declaredMimeType != null && declaredMimeType != format.mimeType) {
            return Result.failure(IllegalStateException("Downloaded document type does not match its record."))
        }

        val cacheFile = try {
            withContext(Dispatchers.IO) {
                createPrivateCacheFile(context, bytes, format)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            return Result.failure(e)
        }

        val uri = try {
            FileProvider.getUriForFile(
                context,
                "${context.packageName}.fileprovider",
                cacheFile,
            )
        } catch (e: Exception) {
            withContext(Dispatchers.IO) { cacheFile.delete() }
            return Result.failure(e)
        }

        return try {
            val viewIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, format.mimeType)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                clipData = ClipData.newUri(context.contentResolver, "Driver document", uri)
            }
            val chooser = Intent.createChooser(viewIntent, "Open driver document").apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                clipData = viewIntent.clipData
            }
            context.startActivity(chooser)
            Result.success(Unit)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            withContext(Dispatchers.IO) { cacheFile.delete() }
            Result.failure(
                IllegalStateException("No compatible document viewer is available.", e)
            )
        }
    }

    private fun createPrivateCacheFile(
        context: Context,
        bytes: ByteArray,
        format: DriverDocumentFormat,
    ): File {
        val directory = File(context.cacheDir, CACHE_DIRECTORY)
        if (!directory.exists() && !directory.mkdirs()) {
            throw IOException("Private document cache is unavailable.")
        }
        if (!directory.isDirectory) {
            throw IOException("Private document cache is not a directory.")
        }

        val expiry = System.currentTimeMillis() - CACHE_RETENTION_MS
        directory.listFiles()
            ?.filter { it.isFile && it.name.startsWith("driver-document-") && it.lastModified() < expiry }
            ?.forEach { it.delete() }

        val file = File(directory, "driver-document-${UUID.randomUUID()}.${format.extension}")
        try {
            FileOutputStream(file).use { output ->
                output.write(bytes)
                output.fd.sync()
            }
            return file
        } catch (e: Exception) {
            file.delete()
            throw e
        }
    }
}
