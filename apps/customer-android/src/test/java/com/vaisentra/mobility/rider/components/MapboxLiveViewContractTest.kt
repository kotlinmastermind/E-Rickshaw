package com.vaisentra.mobility.rider.components

import com.mapbox.geojson.Point
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MapboxLiveViewContractTest {
    @Test
    fun missingOrIncompleteRoadGeometryNeverCreatesAStraightShortcut() {
        assertTrue(usableRoadRouteGeometry(emptyList()).isEmpty())
        assertTrue(usableRoadRouteGeometry(listOf(Point.fromLngLat(85.1, 25.6))).isEmpty())
    }

    @Test
    fun completeRoadRouterGeometryIsPreservedForRendering() {
        val roadPoints = listOf(
            Point.fromLngLat(85.1, 25.6),
            Point.fromLngLat(85.105, 25.605),
            Point.fromLngLat(85.11, 25.61)
        )
        assertEquals(roadPoints, usableRoadRouteGeometry(roadPoints))
    }
}
