"""
Live Location & Fast Geospatial Storage Service for Vasantra Mobility.
Manages driver real-time telemetry ingestion, H3 cell spatial mapping,
Redis atomic cell migration, stale telemetry detection, and WebSocket broadcasting.
"""
import time
import json
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Set, List, Sequence

from sqlalchemy import select, and_, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.models import DriverLocation, DriverProfile, DriverAvailability
from backend.application.services.h3_geospatial_service import h3_service
from backend.infrastructure.cache.redis_client import redis_client
from backend.api.routes.ws import ws_manager

logger = logging.getLogger("backend.geospatial.location")

LOCATION_TTL_SECONDS: int = 180        # 3 minutes cache for latest telemetry
CELL_SET_TTL_SECONDS: int = 600        # 10 minutes TTL for H3 cell index sets
FRESHNESS_THRESHOLD_SECONDS: int = 60  # Freshness threshold to qualify for dispatch


class LiveLocationService:
    def __init__(self, db: Optional[AsyncSession] = None):
        self.db = db

    async def ingest_driver_location(
        self,
        driver_id: str,
        latitude: float,
        longitude: float,
        heading: Optional[float] = None,
        speed_mps: Optional[float] = None,
        accuracy_m: Optional[float] = None,
        is_mock_location: bool = False,
        location_source: str = "GPS",
        is_online: bool = True,
        is_busy: bool = False,
        active_ride_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Processes and indexes real-time driver GPS ping:
        1. Validates coordinate bounds.
        2. Computes H3 cell at configured resolution.
        3. Updates Redis fast spatial index (driver:location, driver:h3_cell, h3:drivers).
        4. Broadcasts live location to ride subscribers if driver is on an active trip.
        5. Persists location record to PostgreSQL DriverLocation table if DB session is active.
        """
        if not h3_service.validate_coordinates(latitude, longitude):
            return {"status": "REJECTED", "reason": "INVALID_COORDINATES"}

        h3_cell = h3_service.get_h3_cell(latitude, longitude)
        now = datetime.now(timezone.utc)
        epoch_now = time.time()

        location_payload = {
            "driver_id": driver_id,
            "latitude": round(latitude, 6),
            "longitude": round(longitude, 6),
            "heading": round(heading, 1) if heading is not None else None,
            "speed_mps": round(speed_mps, 2) if speed_mps is not None else None,
            "accuracy_m": round(accuracy_m, 1) if accuracy_m is not None else None,
            "h3_cell": h3_cell,
            "is_online": is_online,
            "is_busy": is_busy,
            "recorded_at": now.isoformat(),
            "epoch_timestamp": epoch_now
        }

        # Serialize every location/index mutation for this driver across API workers.
        # Availability is re-read while holding the same lock: a GPS request may have
        # captured an online/free snapshot before an offline or dispatch transition.
        loc_key = f"driver:location:{driver_id}"
        try:
            async with redis_client.distributed_lock(
                f"driver:location:index-lock:{driver_id}",
                timeout_seconds=10,
                retry_delay_seconds=0.05,
                max_retries=40,
            ):
                if self.db:
                    availability_stmt = select(DriverAvailability).where(
                        DriverAvailability.driver_id == driver_id
                    )
                    availability = (await self.db.execute(availability_stmt)).scalars().first()
                    is_online = bool(availability and availability.is_online)
                    is_busy = bool(availability and availability.is_busy)
                    location_payload["is_online"] = is_online
                    location_payload["is_busy"] = is_busy

                cell_key = f"driver:h3_cell:{driver_id}"
                raw_prev, old_cell = await redis_client.mget([loc_key, cell_key])
                previous_payload = None
                if isinstance(raw_prev, str):
                    try:
                        previous_payload = json.loads(raw_prev)
                    except Exception:
                        previous_payload = None
                elif isinstance(raw_prev, dict):
                    previous_payload = raw_prev

                previous_epoch = None
                if isinstance(previous_payload, dict):
                    try:
                        previous_epoch = float(previous_payload.get("epoch_timestamp"))
                    except (TypeError, ValueError):
                        previous_epoch = None

                # A request that waited behind a newer request must not roll the
                # driver's live position or H3 cell backwards.
                if previous_epoch is not None and previous_epoch > epoch_now:
                    return {
                        "status": "REJECTED",
                        "reason": "STALE_LOCATION_UPDATE",
                        "driver_id": driver_id,
                    }

                await self._write_location_index_pipeline(
                    driver_id=driver_id,
                    loc_key=loc_key,
                    cell_key=cell_key,
                    location_payload=location_payload,
                    epoch_now=epoch_now,
                    old_cell=old_cell,
                    new_cell=h3_cell,
                    index_in_h3=bool(h3_cell and is_online and not is_busy and not is_mock_location),
                )
        except TimeoutError:
            logger.warning("Location index lock unavailable for driver %s; requesting client retry.", driver_id)
            return {
                "status": "RETRY",
                "reason": "LOCATION_INDEX_BUSY",
                "driver_id": driver_id,
            }

        # 3. Broadcast real-time location to WebSocket ride channel if on active ride
        if active_ride_id:
            try:
                recorded_at = location_payload["recorded_at"]
                ws_payload = {
                    "event_type": "DRIVER_LOCATION_UPDATE",
                    "ride_id": active_ride_id,
                    "driver_id": driver_id,
                    "timestamp": recorded_at,
                    "payload": {
                        "latitude": location_payload["latitude"],
                        "longitude": location_payload["longitude"],
                        "heading": location_payload["heading"],
                        "speed_mps": location_payload["speed_mps"],
                        "accuracy_m": location_payload["accuracy_m"],
                        "timestamp": recorded_at,
                    },
                }
                await ws_manager.broadcast_to_ride(active_ride_id, ws_payload)
            except Exception as ws_err:
                logger.debug(f"Failed to broadcast location update to ride {active_ride_id}: {ws_err}")

        # Broadcast real-time location to Admin Mission Control telemetry subscribers
        try:
            admin_payload = {
                "event_type": "DRIVER_LOCATION_UPDATE",
                "payload": {
                    "id": driver_id,
                    "driver_id": driver_id,
                    "latitude": location_payload["latitude"],
                    "longitude": location_payload["longitude"],
                    "heading": location_payload["heading"],
                    "speed": location_payload["speed_mps"],
                    "last_seen": location_payload["recorded_at"]
                }
            }
            await ws_manager.broadcast_admin(admin_payload)
        except Exception as admin_ws_err:
            logger.debug(f"Failed to broadcast location update to admin telemetry: {admin_ws_err}")

        # 4. Optional asynchronous persistence in PostgreSQL
        if self.db:
            try:
                loc_record = DriverLocation(
                    driver_id=driver_id,
                    latitude=latitude,
                    longitude=longitude,
                    heading=heading,
                    speed=speed_mps,
                    accuracy=accuracy_m,
                    spoof_risk_score=0.9 if is_mock_location else 0.0,
                    quality_flags_json=json.dumps(["MOCK_REPORTED"] if is_mock_location else []),
                    source=location_source,
                    recorded_at=now
                )
                self.db.add(loc_record)
                await self.db.commit()
            except Exception as db_err:
                logger.warning(f"Failed to persist DriverLocation in PostgreSQL: {db_err}")

        return {
            "status": "RECORDED",
            "driver_id": driver_id,
            "h3_cell": h3_cell,
            "timestamp": location_payload["recorded_at"]
        }

    async def _write_location_index_pipeline(
        self,
        driver_id: str,
        loc_key: str,
        cell_key: str,
        location_payload: Dict[str, Any],
        epoch_now: float,
        old_cell: Optional[str],
        new_cell: Optional[str],
        index_in_h3: bool,
    ) -> None:
        """Batch location, last_seen, and H3 cell set mutations in one Redis pipeline."""
        last_seen_key = f"driver:last_seen:{driver_id}"
        payload_json = json.dumps(location_payload)

        async def _run_pipeline() -> None:
            async with redis_client.pipeline() as pipe:
                pipe.set(loc_key, payload_json, ex=LOCATION_TTL_SECONDS)
                pipe.set(last_seen_key, str(epoch_now), ex=LOCATION_TTL_SECONDS)
                if index_in_h3 and new_cell:
                    if old_cell and old_cell != new_cell:
                        pipe.srem(f"h3:drivers:{old_cell}", driver_id)
                    pipe.sadd(f"h3:drivers:{new_cell}", driver_id)
                    pipe.expire(f"h3:drivers:{new_cell}", CELL_SET_TTL_SECONDS)
                    pipe.set(cell_key, new_cell, ex=LOCATION_TTL_SECONDS)
                elif old_cell:
                    pipe.srem(f"h3:drivers:{old_cell}", driver_id)
                    pipe.delete(cell_key)
                await pipe.execute()

        try:
            await _run_pipeline()
        except Exception:
            # If Redis dropped mid-pipeline, redis_client.pipeline() marks is_connected=False;
            # retry once so it seamlessly routes to InMemoryCacheFallback.
            await _run_pipeline()

    async def _update_h3_cell_membership(self, driver_id: str, new_cell: str) -> None:
        """
        Atomically updates driver's H3 cell set membership in Redis:
        Removes driver from old cell set (if changed) and registers in new cell set.
        """
        cell_key = f"driver:h3_cell:{driver_id}"
        old_cell = await redis_client.get(cell_key)

        async def _run_pipeline() -> None:
            async with redis_client.pipeline() as pipe:
                if old_cell and old_cell != new_cell:
                    pipe.srem(f"h3:drivers:{old_cell}", driver_id)
                pipe.sadd(f"h3:drivers:{new_cell}", driver_id)
                pipe.expire(f"h3:drivers:{new_cell}", CELL_SET_TTL_SECONDS)
                pipe.set(cell_key, new_cell, ex=LOCATION_TTL_SECONDS)
                await pipe.execute()

        try:
            await _run_pipeline()
        except Exception:
            await _run_pipeline()

    async def _remove_driver_from_h3_index_locked(self, driver_id: str) -> None:
        """Remove H3 membership; caller must hold the driver's location index lock."""
        cell_key = f"driver:h3_cell:{driver_id}"
        current_cell = await redis_client.get(cell_key)
        if current_cell:
            async def _run_pipeline() -> None:
                async with redis_client.pipeline() as pipe:
                    pipe.srem(f"h3:drivers:{current_cell}", driver_id)
                    pipe.delete(cell_key)
                    await pipe.execute()

            try:
                await _run_pipeline()
            except Exception:
                await _run_pipeline()

    async def remove_driver_from_h3_index(self, driver_id: str) -> None:
        """Serialize H3 removal with GPS ingestion and every other index mutation."""
        async with redis_client.distributed_lock(
            f"driver:location:index-lock:{driver_id}",
            timeout_seconds=10,
            retry_delay_seconds=0.05,
            max_retries=40,
        ):
            # A delayed offline/busy cleanup must not undo a later transition
            # back to online/free. Reconcile against the committed DB state.
            if self.db:
                availability_stmt = select(DriverAvailability).where(
                    DriverAvailability.driver_id == driver_id
                )
                availability = (await self.db.execute(availability_stmt)).scalars().first()
                if availability and availability.is_online and not availability.is_busy:
                    cached = await redis_client.get_json(f"driver:location:{driver_id}")
                    cell = cached.get("h3_cell") if isinstance(cached, dict) else None
                    if cell:
                        await self._update_h3_cell_membership(driver_id, cell)
                        return
            await self._remove_driver_from_h3_index_locked(driver_id)

    async def get_driver_live_location(self, driver_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves the latest driver location from Redis cache.
        Falls back to database if Redis entry is missing.
        """
        cached = await redis_client.get_json(f"driver:location:{driver_id}")
        if cached and isinstance(cached, dict):
            return cached

        # Database fallback
        if self.db:
            stmt = (
                select(DriverLocation)
                .where(DriverLocation.driver_id == driver_id)
                .order_by(DriverLocation.recorded_at.desc())
                .limit(1)
            )
            res = await self.db.execute(stmt)
            loc = res.scalar_one_or_none()
            if loc:
                h3_cell = h3_service.get_h3_cell(loc.latitude, loc.longitude)
                loc_at = (loc.recorded_at if loc.recorded_at.tzinfo else loc.recorded_at.replace(tzinfo=timezone.utc)) if loc.recorded_at else None
                return {
                    "driver_id": driver_id,
                    "latitude": loc.latitude,
                    "longitude": loc.longitude,
                    "heading": loc.heading,
                    "speed_mps": loc.speed,
                    "accuracy_m": loc.accuracy,
                    "h3_cell": h3_cell,
                    "recorded_at": loc_at.isoformat() if loc_at else datetime.now(timezone.utc).isoformat(),
                    "epoch_timestamp": loc_at.timestamp() if loc_at else time.time()
                }
        return None

    async def is_driver_fresh(self, driver_id: str, max_age_seconds: int = FRESHNESS_THRESHOLD_SECONDS) -> bool:
        """
        Verifies whether a driver's GPS telemetry was received within the freshness window.
        Stale drivers (>60s) are automatically disqualified from nearby candidate matching.
        """
        last_seen = await redis_client.get(f"driver:last_seen:{driver_id}")
        if not last_seen:
            return False
        try:
            age_seconds = time.time() - float(last_seen)
            return 0 <= age_seconds <= max_age_seconds
        except (ValueError, TypeError):
            return False

    async def get_drivers_live_locations_batch(self, driver_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """
        Batch-retrieves latest driver locations from Redis via MGET.
        Falls back to a single batched DB query for any cache misses when self.db is available.
        """
        unique_ids = list(dict.fromkeys(d_id for d_id in driver_ids if d_id))
        if not unique_ids:
            return {}

        keys = [f"driver:location:{d_id}" for d_id in unique_ids]
        cached_list = await redis_client.mget_json(keys)

        result: Dict[str, Dict[str, Any]] = {}
        missing_ids: List[str] = []
        for d_id, cached in zip(unique_ids, cached_list):
            if isinstance(cached, dict):
                result[d_id] = cached
            else:
                missing_ids.append(d_id)

        if missing_ids and self.db:
            latest_loc_sq = (
                select(
                    DriverLocation.driver_id,
                    func.max(DriverLocation.recorded_at).label("max_recorded_at"),
                )
                .where(DriverLocation.driver_id.in_(missing_ids))
                .group_by(DriverLocation.driver_id)
                .subquery()
            )
            stmt = (
                select(DriverLocation)
                .join(
                    latest_loc_sq,
                    and_(
                        DriverLocation.driver_id == latest_loc_sq.c.driver_id,
                        DriverLocation.recorded_at == latest_loc_sq.c.max_recorded_at,
                    ),
                )
            )
            locs = (await self.db.execute(stmt)).scalars().all()
            for loc in locs:
                if loc.driver_id in result:
                    continue
                h3_cell = h3_service.get_h3_cell(loc.latitude, loc.longitude)
                loc_at = (
                    (loc.recorded_at if loc.recorded_at.tzinfo else loc.recorded_at.replace(tzinfo=timezone.utc))
                    if loc.recorded_at
                    else None
                )
                result[loc.driver_id] = {
                    "driver_id": loc.driver_id,
                    "latitude": loc.latitude,
                    "longitude": loc.longitude,
                    "heading": loc.heading,
                    "speed_mps": loc.speed,
                    "accuracy_m": loc.accuracy,
                    "h3_cell": h3_cell,
                    "recorded_at": loc_at.isoformat() if loc_at else datetime.now(timezone.utc).isoformat(),
                    "epoch_timestamp": loc_at.timestamp() if loc_at else time.time(),
                }

        return result

    async def get_drivers_in_cells(self, h3_cells: Set[str]) -> Set[str]:
        """
        Fast spatial lookup: returns all driver IDs currently registered in the provided H3 cells.
        Batches SMEMBERS reads via Redis pipeline without querying the relational database.
        """
        if not h3_cells:
            return set()

        cells = list(h3_cells)

        async def _run_pipeline() -> List[Any]:
            async with redis_client.pipeline() as pipe:
                for cell in cells:
                    pipe.smembers(f"h3:drivers:{cell}")
                return await pipe.execute()

        try:
            results = await _run_pipeline()
        except Exception:
            results = await _run_pipeline()

        all_drivers: Set[str] = set()
        for members in results:
            if members:
                all_drivers.update(members)
        return all_drivers

    async def rebuild_h3_index_from_db(self, max_age_minutes: int = 120) -> int:
        """
        Disaster Recovery & Cold-Start Rebuilder:
        Reconstructs the Redis H3 spatial index and telemetry cache directly
        from authoritative PostgreSQL tables (DriverProfile, DriverAvailability, DriverLocation).
        Returns the number of drivers successfully re-indexed.
        """
        if not self.db:
            return 0

        latest_loc_subquery = (
            select(
                DriverLocation.driver_id,
                func.max(DriverLocation.recorded_at).label("max_recorded_at")
            )
            .group_by(DriverLocation.driver_id)
            .subquery()
        )

        query = (
            select(
                DriverProfile.id.label("driver_id"),
                DriverLocation.latitude,
                DriverLocation.longitude,
                DriverLocation.heading,
                DriverLocation.speed,
                DriverLocation.accuracy,
                DriverLocation.recorded_at,
                DriverAvailability.is_online,
                DriverAvailability.is_busy
            )
            .join(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
            .join(latest_loc_subquery, latest_loc_subquery.c.driver_id == DriverProfile.id)
            .join(
                DriverLocation,
                and_(
                    DriverLocation.driver_id == latest_loc_subquery.c.driver_id,
                    DriverLocation.recorded_at == latest_loc_subquery.c.max_recorded_at
                )
            )
            .where(
                DriverProfile.approval_status == "APPROVED",
                DriverAvailability.is_online.is_(True),
                DriverAvailability.is_busy.is_(False)
            )
        )

        res = await self.db.execute(query)
        rows = res.all()
        reindexed_count = 0
        now_dt = datetime.now(timezone.utc)

        for r in rows:
            r_at = (r.recorded_at if r.recorded_at.tzinfo else r.recorded_at.replace(tzinfo=timezone.utc)) if r.recorded_at else None
            if r_at and max_age_minutes:
                if (now_dt - r_at).total_seconds() > (max_age_minutes * 60):
                    continue
            driver_id = r.driver_id
            lat = r.latitude
            lng = r.longitude
            if not h3_service.validate_coordinates(lat, lng):
                continue

            h3_cell = h3_service.get_h3_cell(lat, lng)
            epoch_time = r_at.timestamp() if r_at else time.time()

            payload = {
                "driver_id": driver_id,
                "latitude": round(lat, 6),
                "longitude": round(lng, 6),
                "heading": round(r.heading, 1) if r.heading is not None else None,
                "speed_mps": round(r.speed, 2) if r.speed is not None else None,
                "accuracy_m": round(r.accuracy, 1) if r.accuracy is not None else None,
                "h3_cell": h3_cell,
                "is_online": True,
                "is_busy": False,
                "recorded_at": r.recorded_at.isoformat() if r.recorded_at else datetime.now(timezone.utc).isoformat(),
                "epoch_timestamp": epoch_time
            }

            try:
                async with redis_client.distributed_lock(
                    f"driver:location:index-lock:{driver_id}",
                    timeout_seconds=10,
                    retry_delay_seconds=0.05,
                    max_retries=40,
                ):
                    loc_key = f"driver:location:{driver_id}"
                    cell_key = f"driver:h3_cell:{driver_id}"
                    raw_cur, old_cell = await redis_client.mget([loc_key, cell_key])
                    current_payload = None
                    if isinstance(raw_cur, str):
                        try:
                            current_payload = json.loads(raw_cur)
                        except Exception:
                            current_payload = None
                    elif isinstance(raw_cur, dict):
                        current_payload = raw_cur
                    try:
                        current_epoch = float(current_payload.get("epoch_timestamp")) if isinstance(current_payload, dict) else None
                    except (TypeError, ValueError):
                        current_epoch = None

                    # A database rebuild must never overwrite a newer live Redis ping.
                    if current_epoch is not None and current_epoch > epoch_time:
                        continue

                    await self._write_location_index_pipeline(
                        driver_id=driver_id,
                        loc_key=loc_key,
                        cell_key=cell_key,
                        location_payload=payload,
                        epoch_now=epoch_time,
                        old_cell=old_cell,
                        new_cell=h3_cell,
                        index_in_h3=bool(h3_cell),
                    )
                    reindexed_count += 1
            except TimeoutError:
                logger.warning("Skipping H3 rebuild for driver %s because its location index is busy.", driver_id)
                continue

        logger.info(f"Rebuilt Redis H3 spatial index: {reindexed_count} active drivers re-indexed from DB.")
        return reindexed_count
