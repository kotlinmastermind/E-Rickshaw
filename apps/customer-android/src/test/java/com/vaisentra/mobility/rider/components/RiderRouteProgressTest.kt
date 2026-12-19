package com.vaisentra.mobility.rider.components

import com.mapbox.geojson.Point
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RiderRouteProgressTest {

    private val route = listOf(
        Point.fromLngLat(85.1400, 25.6100),
        Point.fromLngLat(85.1410, 25.6110),
        Point.fromLngLat(85.1420, 25.6120),
        Point.fromLngLat(85.1430, 25.6130)
    )

    @Test
    fun liveDriverPositionSplitsCompletedAndRemainingRoute() {
        val index = nearestRiderRouteProgressIndex(route, 25.6120, 85.1420)
        assertEquals(2, index)
        val (completed, remaining) = splitRiderRouteProgress(route, index)
        assertEquals(route.take(3), completed)
        assertEquals(route.drop(2), remaining)
    }

    @Test
    fun gpsOutsideTheRoadCorridorDoesNotMarkAnyRoadAsCompleted() {
        assertNull(nearestRiderRouteProgressIndex(route, 25.7000, 85.3000))
        val (completed, remaining) = splitRiderRouteProgress(route, null)
        assertEquals(emptyList<Point>(), completed)
        assertEquals(route, remaining)
    }
}
