package com.vaisentra.mobility.driver.feature.trip

import com.mapbox.geojson.Point
import com.vaisentra.mobility.driver.components.verifiedRoadRouteDisplayPoints
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverVoiceNavigationEngineTest {

    @Test
    fun `gps fix projects to along-route distance instead of direct odometer delta`() {
        val route = listOf(
            Point.fromLngLat(85.0, 25.0),
            Point.fromLngLat(85.01, 25.0),
            Point.fromLngLat(85.02, 25.0),
        )

        val projection = projectOntoPolylineMeters(25.0001, 85.005, route)

        assertNotNull(projection)
        assertTrue(projection!!.distanceAlongMeters in 490.0..530.0)
        assertTrue(projection.distanceFromRouteMeters < 20.0)
        assertTrue(polylineLengthMeters(route) > 1_900.0)
    }

    @Test
    fun `map route renderer never substitutes a straight line when road geometry is missing`() {
        val driver = Point.fromLngLat(85.1, 25.6)
        val pickup = Point.fromLngLat(85.2, 25.7)

        assertTrue(verifiedRoadRouteDisplayPoints(emptyList()).isEmpty())
        assertTrue(verifiedRoadRouteDisplayPoints(listOf(driver, pickup)).size == 2)
    }

    @Test
    fun `left and right maneuvers are normalized and announced in Hindi`() {
        assertEquals("LEFT", normalizedManeuver("turn", "left"))
        assertEquals("RIGHT", normalizedManeuver("turn", "right"))
        assertEquals("LEFT", normalizedManeuver("LEFT", ""))
        assertEquals("RIGHT", normalizedManeuver("RIGHT", ""))
        assertEquals("UTURN", normalizedManeuver("turn", "uturn"))
        assertEquals("आगे 300 मीटर पर दाएँ मुड़ें", hindiManeuverAnnouncement("turn", "right", 300))
        assertEquals("अब बाएँ मुड़ें", hindiManeuverAnnouncement("turn", "left"))
    }
}
