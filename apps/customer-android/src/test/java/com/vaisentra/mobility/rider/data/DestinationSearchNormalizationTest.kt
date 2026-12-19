package com.vaisentra.mobility.rider.data

import org.junit.Assert.assertEquals
import org.junit.Test

class DestinationSearchNormalizationTest {

    @Test
    fun preservesHindiChowkTextAndNormalizesSeparators() {
        assertEquals("चौक", normalizeDestinationSearchText(" चौक "))
        assertEquals("गांधी मैदान चौक", normalizeDestinationSearchText("गांधी-मैदान चौक"))
    }

    @Test
    fun normalizesEnglishAndMixedHindiSearchText() {
        assertEquals("chowk", normalizeDestinationSearchText("ChOwK"))
        assertEquals("gandhi maidan चौक", normalizeDestinationSearchText("Gandhi Maidan-चौक"))
    }

    @Test
    fun destinationConfirmationAcceptsKnownSpellingVariants() {
        assertEquals(
            true,
            normalizeDestinationSearchText("Gandhi Maidan Chowk") in
                expandDestinationSearchVariants("Gandhi Maidan Chauk")
        )
        assertEquals(
            true,
            normalizeDestinationSearchText("गांधी मैदान चौक") in
                expandDestinationSearchVariants("Gandhi Maidan Chok")
        )
        assertEquals(
            true,
            normalizeDestinationSearchText("gandhi maidan chowk") in
                expandDestinationSearchVariants("गांधी मैदान चौक")
        )
        assertEquals(
            true,
            normalizeDestinationSearchText("गांधी मैदान बाजार") in
                expandDestinationSearchVariants("Gandhi Maidan Bazaar")
        )
    }

    @Test
    fun preservesIndianCombiningMarksAndExpandsCommonHindiSpellings() {
        assertEquals("बाज़ार", normalizeDestinationSearchText("बाज़ार"))
        assertEquals(
            true,
            normalizeDestinationSearchText("बाज़ार") in expandDestinationSearchVariants("Bazaar")
        )
        assertEquals(
            true,
            normalizeDestinationSearchText("बाजार") in expandDestinationSearchVariants("Bazaar")
        )
    }
}
