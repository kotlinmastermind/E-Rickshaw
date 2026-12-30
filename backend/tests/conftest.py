import os
import json
os.environ["TESTING"] = "1"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true"
os.environ["REDIS_URL"] = os.getenv("REDIS_TEST_URL", "")

from backend.core.config import settings
settings.TESTING = True
settings.DATABASE_URL = "sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true"
settings.DATABASE_URL_SYNC = "sqlite:///file:testdb?mode=memory&cache=shared&uri=true"
settings.REDIS_URL = os.getenv("REDIS_TEST_URL") or None

# RedisManager captures REDIS_URL when the singleton is constructed. Some test
# imports can create it before pytest applies the test-service URL above, so
# explicitly synchronize the already-imported singleton with the real CI Redis
# service. Auth/OTP rate-limit tests must exercise Redis, never the memory fallback.
from backend.infrastructure.cache.redis_client import redis_client
redis_client.redis_url = settings.REDIS_URL
redis_client._redis = None
redis_client.is_connected = False
redis_client._last_reconnect_attempt = 0.0
redis_client._reconnect_backoff = 1.0

import pytest
import pytest_asyncio
from sqlalchemy import select
from backend.domain.models import VehicleCategory, FareRule, GeofenceZone, MultiCityOperatingConfig
from backend.infrastructure.database.session import async_session_maker, init_db

import sqlite3
_persistent_sqlite_conn = sqlite3.connect("file:testdb?mode=memory&cache=shared&uri=true", uri=True)

_db_initialized = False

async def _seed_test_data(session):
    stmt = select(VehicleCategory)
    res = await session.execute(stmt)
    if not res.scalars().first():
        standard = VehicleCategory(code="E_RICKSHAW_STANDARD", name="Standard E-Rickshaw", capacity=4, sort_order=1)
        shared = VehicleCategory(code="E_RICKSHAW_SHARE", name="Shared E-Rickshaw", capacity=4, sort_order=2)
        e_auto = VehicleCategory(code="E_AUTO", name="High-Speed Electric Auto", capacity=3, sort_order=3)
        e_cargo = VehicleCategory(code="E_CARGO_LOADER", name="E-Loader Cargo", capacity=1, sort_order=4)
        sedan = VehicleCategory(code="SEDAN", name="Executive Sedan", capacity=4, sort_order=5)
        session.add_all([standard, shared, e_auto, e_cargo, sedan])
        await session.flush()
        rules = [
            FareRule(category_id=standard.id, city_code="DELHI_NCR", version=1, base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100, minimum_fare_cents=2000, cancellation_fee_cents=1000, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=shared.id, city_code="DELHI_NCR", version=1, base_fare_cents=1000, per_km_cents=600, per_minute_cents=50, minimum_fare_cents=1500, cancellation_fee_cents=500, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=e_auto.id, city_code="DELHI_NCR", version=1, base_fare_cents=3000, per_km_cents=1200, per_minute_cents=150, minimum_fare_cents=3000, cancellation_fee_cents=1500, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=e_cargo.id, city_code="DELHI_NCR", version=1, base_fare_cents=5000, per_km_cents=1500, per_minute_cents=200, minimum_fare_cents=6000, cancellation_fee_cents=2000, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=sedan.id, city_code="DELHI_NCR", version=1, base_fare_cents=4000, per_km_cents=1400, per_minute_cents=150, minimum_fare_cents=4000, cancellation_fee_cents=2000, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=standard.id, city_code="MUMBAI", version=1, base_fare_cents=2000, per_km_cents=1000, per_minute_cents=100, minimum_fare_cents=2000, cancellation_fee_cents=1000, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=shared.id, city_code="MUMBAI", version=1, base_fare_cents=1000, per_km_cents=600, per_minute_cents=50, minimum_fare_cents=1500, cancellation_fee_cents=500, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=e_auto.id, city_code="MUMBAI", version=1, base_fare_cents=3000, per_km_cents=1200, per_minute_cents=150, minimum_fare_cents=3000, cancellation_fee_cents=1500, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=e_cargo.id, city_code="MUMBAI", version=1, base_fare_cents=5000, per_km_cents=1500, per_minute_cents=200, minimum_fare_cents=6000, cancellation_fee_cents=2000, surge_multiplier=1.0, is_active=True),
            FareRule(category_id=sedan.id, city_code="MUMBAI", version=1, base_fare_cents=4000, per_km_cents=1400, per_minute_cents=150, minimum_fare_cents=4000, cancellation_fee_cents=2000, surge_multiplier=1.0, is_active=True),
        ]
        session.add_all(rules)
        session.add_all([
            MultiCityOperatingConfig(city_code="DELHI_NCR", city_name="Delhi NCR", state_code="DL", country="IND", timezone="Asia/Kolkata", is_active=True),
            MultiCityOperatingConfig(city_code="PATNA", city_name="Patna", state_code="BR", country="IND", timezone="Asia/Kolkata", is_active=True),
            MultiCityOperatingConfig(city_code="MUMBAI", city_name="Mumbai", state_code="MH", country="IND", timezone="Asia/Kolkata", is_active=True),
            MultiCityOperatingConfig(city_code="LUCKNOW", city_name="Lucknow", state_code="UP", country="IND", timezone="Asia/Kolkata", is_active=True),
            MultiCityOperatingConfig(city_code="BENGALURU", city_name="Bengaluru", state_code="KA", country="IND", timezone="Asia/Kolkata", is_active=True),
        ])
        session.add_all([
            GeofenceZone(name="Delhi NCR test operational area", city_code="DELHI_NCR", zone_type="SERVICE_AREA", coordinates_json=json.dumps([{"lat": 27.8, "lng": 76}, {"lat": 29.4, "lng": 76}, {"lat": 29.4, "lng": 78.2}, {"lat": 27.8, "lng": 78.2}]), is_active=True),
            GeofenceZone(name="Patna test operational area", city_code="PATNA", zone_type="SERVICE_AREA", coordinates_json=__import__("json").dumps([{"lat": 24.9, "lng": 84.2}, {"lat": 26.2, "lng": 84.2}, {"lat": 26.2, "lng": 86.1}, {"lat": 24.9, "lng": 86.1}]), is_active=True),
            GeofenceZone(name="Mumbai test operational area", city_code="MUMBAI", zone_type="SERVICE_AREA", coordinates_json=__import__("json").dumps([{"lat": 18, "lng": 72}, {"lat": 20, "lng": 72}, {"lat": 20, "lng": 74}, {"lat": 18, "lng": 74}]), is_active=True),
            GeofenceZone(name="Lucknow test operational area", city_code="LUCKNOW", zone_type="SERVICE_AREA", coordinates_json=__import__("json").dumps([{"lat": 26, "lng": 80}, {"lat": 27.6, "lng": 80}, {"lat": 27.6, "lng": 82}, {"lat": 26, "lng": 82}]), is_active=True),
            GeofenceZone(name="Bengaluru test operational area", city_code="BENGALURU", zone_type="SERVICE_AREA", coordinates_json=__import__("json").dumps([{"lat": 12, "lng": 76}, {"lat": 14, "lng": 76}, {"lat": 14, "lng": 79}, {"lat": 12, "lng": 79}]), is_active=True),
        ])
        await session.commit()

@pytest_asyncio.fixture(scope="function", loop_scope="function", autouse=True)
async def db_session():
    global _db_initialized
    import asyncio
    from backend.infrastructure.database.session import engine

    # Ensure any cached connection's async lock is bound to the current running event loop
    try:
        pool = engine.sync_engine.pool
        if hasattr(pool, "connection") and pool.connection and pool.connection.dbapi_connection:
            dbapi_conn = pool.connection.dbapi_connection
            if hasattr(dbapi_conn, "_execute_mutex"):
                dbapi_conn._execute_mutex = asyncio.Lock()
    except Exception:
        pass

    from backend.infrastructure.database.session import Base
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await init_db()
    async with async_session_maker() as session:
        await _seed_test_data(session)
    _db_initialized = True
    async with async_session_maker() as session:
        yield session

@pytest_asyncio.fixture(scope="function", loop_scope="function", autouse=True)
async def flush_cache_isolation():
    from backend.infrastructure.cache.redis_client import redis_client

    async def clear_cache_without_binding_async_redis():
        # Do not call redis_client.flushdb() here: that initializes the
        # global redis.asyncio pool on pytest's loop. WebSocket TestClient
        # runs its ASGI app on a different portal loop and must create/use
        # its own async Redis client there.
        redis_client._redis = None
        redis_client.is_connected = False
        redis_client._last_reconnect_attempt = 0.0
        redis_client._reconnect_backoff = 1.0

        if redis_client.redis_url:
            import redis as sync_redis
            client = sync_redis.Redis.from_url(
                redis_client.redis_url,
                encoding="utf-8",
                decode_responses=True
            )
            try:
                client.flushdb()
            finally:
                client.close()
        else:
            await redis_client._fallback.clear()

    await clear_cache_without_binding_async_redis()
    yield
    await clear_cache_without_binding_async_redis()

@pytest.fixture
def verified_vehicle_routing(monkeypatch):
    """Provide deterministic Valhalla-shaped road routes for happy-path integration tests.

    These tests exercise fare/booking/dispatch business behavior, not the external
    routing deployment. Production still fails closed when the real router is absent.
    """
    from backend.application.services.mapbox_modular_services import haversine_km
    from backend.application.services.vehicle_routing import resolve_vehicle_class
    from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

    async def _test_get_directions(
        _routing_service,
        coordinates,
        *,
        vehicle_class="car",
        alternatives=False,
        language="hi-IN",
    ):
        resolved = resolve_vehicle_class(vehicle_class)
        provider = f"VALHALLA_OSM_{resolved.upper()}"
        points = [
            {"latitude": float(lat), "longitude": float(lng)}
            for lat, lng in coordinates
        ]
        distance_km = sum(
            haversine_km(a["latitude"], a["longitude"], b["latitude"], b["longitude"])
            for a, b in zip(points, points[1:])
        )
        distance_km = max(distance_km, 0.4)
        speed_kph = 35.0 if resolved == "e_rickshaw" else 55.0 if resolved == "two_wheeler" else 32.0
        route = {
            "distance_km": round(distance_km * 1.25, 2),
            "duration_minutes": round(max(distance_km * 1.25 / speed_kph * 60.0, 2.0), 1),
            "duration_seconds": int(max(distance_km * 1.25 / speed_kph * 3600.0, 120.0)),
            "polyline": "verified-test-road-polyline",
            "provider": provider,
            "vehicle_class": resolved,
            "route_label": "Verified test road route",
            "points": points,
            "steps": [],
        }
        return {
            **route,
            "success": True,
            "routes": [route],
            "alternatives": [],
            "routing_profile": "test_vehicle_profile",
            "access_restrictions_applied": True,
            "source": "OPENSTREETMAP_TEST_FIXTURE",
            "attribution": "© OpenStreetMap contributors",
        }

    def install():
        monkeypatch.setattr(ValhallaRoutingService, "get_directions", _test_get_directions)

    install()
    return install


@pytest_asyncio.fixture(scope="function", loop_scope="function")
async def client():
    from httpx import AsyncClient, ASGITransport
    from backend.main import app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

@pytest_asyncio.fixture(scope="function", loop_scope="function")
async def customer_user(db_session):
    import uuid
    from datetime import datetime, timezone, timedelta
    from backend.domain.models import User, CustomerProfile, Session
    user_id = str(uuid.uuid4())
    user = User(
        id=user_id,
        phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}",
        email=f"customer_{user_id[:8]}@example.com",
        full_name="Test Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    prof = CustomerProfile(user_id=user_id, rating_average=5.0)
    sess = Session(id=str(uuid.uuid4()), user_id=user_id, token_hash=f"dummy_{user_id}", expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    db_session.add_all([user, prof, sess])
    await db_session.commit()
    return user

@pytest_asyncio.fixture(scope="function", loop_scope="function")
async def customer_token(customer_user, db_session):
    from sqlalchemy import select
    from backend.domain.models import Session
    from backend.infrastructure.security.crypto import create_jwt_token
    stmt = select(Session).where(Session.user_id == customer_user.id)
    sess = (await db_session.execute(stmt)).scalars().first()
    return create_jwt_token(user_id=customer_user.id, role="customer", session_id=sess.id)

@pytest_asyncio.fixture(scope="function", loop_scope="function")
async def second_customer_user(db_session):
    import uuid
    from datetime import datetime, timezone, timedelta
    from backend.domain.models import User, CustomerProfile, Session
    user_id = str(uuid.uuid4())
    user = User(
        id=user_id,
        phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}",
        email=f"customer2_{user_id[:8]}@example.com",
        full_name="Second Test Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    prof = CustomerProfile(user_id=user_id, rating_average=5.0)
    sess = Session(id=str(uuid.uuid4()), user_id=user_id, token_hash=f"dummy_{user_id}", expires_at=datetime.now(timezone.utc) + timedelta(days=1))
    db_session.add_all([user, prof, sess])
    await db_session.commit()
    return user

@pytest_asyncio.fixture(scope="function", loop_scope="function")
async def second_customer_token(second_customer_user, db_session):
    from sqlalchemy import select
    from backend.domain.models import Session
    from backend.infrastructure.security.crypto import create_jwt_token
    stmt = select(Session).where(Session.user_id == second_customer_user.id)
    sess = (await db_session.execute(stmt)).scalars().first()
    return create_jwt_token(user_id=second_customer_user.id, role="customer", session_id=sess.id)

