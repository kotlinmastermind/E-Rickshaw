package com.vaisentra.mobility.driver.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SmsOtpAutofillTest {
    @Test
    fun parsesOneStandaloneSixDigitCode() {
        assertEquals(
            "123456",
            SmsOtpAutofill.parseOtpFromSms("Your Vaisentra verification code is 123456. Ignore this message.")
        )
    }

    @Test
    fun rejectsSmsWithoutSixDigitCode() {
        assertNull(SmsOtpAutofill.parseOtpFromSms("Your verification is being processed."))
    }

    @Test
    fun rejectsAmbiguousSmsWithMultipleDifferentSixDigitCodes() {
        assertNull(SmsOtpAutofill.parseOtpFromSms("Codes 123456 and 654321 were generated."))
    }

    @Test
    fun rejectsSixDigitsEmbeddedInLongerNumber() {
        assertNull(SmsOtpAutofill.parseOtpFromSms("Reference 9912345678 is not an OTP."))
    }
}
