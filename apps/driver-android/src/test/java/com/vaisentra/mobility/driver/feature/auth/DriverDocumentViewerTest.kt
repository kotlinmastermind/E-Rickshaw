package com.vaisentra.mobility.driver.feature.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DriverDocumentViewerTest {

    @Test
    fun detectsPdfByFileSignature() {
        val bytes = "%PDF-1.7\nprivate-test".encodeToByteArray()

        val detected = detectDriverDocumentFormat(bytes)

        assertEquals(DriverDocumentFormat("application/pdf", "pdf"), detected)
    }

    @Test
    fun detectsJpegByFileSignature() {
        val bytes = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0x00)

        val detected = detectDriverDocumentFormat(bytes)

        assertEquals(DriverDocumentFormat("image/jpeg", "jpg"), detected)
    }

    @Test
    fun detectsPngByFullFileSignature() {
        val bytes = byteArrayOf(
            0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00
        )

        val detected = detectDriverDocumentFormat(bytes)

        assertEquals(DriverDocumentFormat("image/png", "png"), detected)
    }

    @Test
    fun detectsWebpOnlyWhenRiffAndWebpMarkersArePresent() {
        val bytes = byteArrayOf(
            0x52, 0x49, 0x46, 0x46, 0x16, 0x00, 0x00, 0x00,
            0x57, 0x45, 0x42, 0x50,
            0x56, 0x50, 0x38, 0x58, 0x0A, 0x00, 0x00, 0x00,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
        )

        val detected = detectDriverDocumentFormat(bytes)

        assertEquals(DriverDocumentFormat("image/webp", "webp"), detected)
    }

    @Test
    fun rejectsUnsupportedOrTruncatedDocumentBytes() {
        assertNull(detectDriverDocumentFormat(byteArrayOf()))
        assertNull(detectDriverDocumentFormat("not-a-document".encodeToByteArray()))
        assertNull(detectDriverDocumentFormat(byteArrayOf(0x89.toByte(), 0x50, 0x4E)))
        assertNull(
            detectDriverDocumentFormat(
                byteArrayOf(0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x45, 0x42, 0x50)
            )
        )
    }
}
