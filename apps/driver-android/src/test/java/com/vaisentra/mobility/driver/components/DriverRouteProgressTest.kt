package com.vaisentra.mobility.driver.components

import com.mapbox.geojson.Point
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DriverRouteProgressTest {

    private val route = listOf(
        Point.fromLngLat(85.1400, 25.6100),
        Point.fromLngLat(85.1410, 25.6110),
        Point.fromLngLat(85.1420, 25.6120),
        Point.fromLngLat(85.1430, 25.6130)
    )

    @Test
    fun nearestGpsPointSplitsCompletedAndRemainingRoadSegments() {
        val progress = nearestVerifiedRouteProgressIndex(route, 25.6120, 85.1420)
        assertEquals(2, progress)

        val (completed, remaining) = splitVerifiedRouteProgress(route, progress)
        assertEquals(route.take(3), completed)
        assertEquals(route.drop(2), remaining)
    }

    @Test
    fun gpsFarFromRouteDoesNotPaintAnUnverifiedCompletedSegment() {
        assertNull(nearestVerifiedRouteProgressIndex(route, 25.7000, 85.3000))
        val (completed, remaining) = splitVerifiedRouteProgress(route, null)
        assertEquals(emptyList<Point>(), completed)
        assertEquals(route, remaining)
    }

    @Test
    fun progressNeverRequiresAOnePointRemainingPolyline() {
        val (completed, remaining) = splitVerifiedRouteProgress(route, route.lastIndex)
        assertEquals(route, completed)
        assertEquals(1, remaining.size)
    }
}
