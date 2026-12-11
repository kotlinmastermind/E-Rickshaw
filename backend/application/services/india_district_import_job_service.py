"""Durable worker for owner-authorized India district GIS import jobs."""
import asyncio
import json
import logging
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from backend.domain.models import IndiaDistrictImportJob
from backend.infrastructure.database.session import async_session_maker
from backend.application.services.india_district_import_service import IndiaDistrictImportService

logger = logging.getLogger(__name__)
JOB_LEASE = timedelta(minutes=2)
HEARTBEAT_INTERVAL_SECONDS = 30
MAX_ATTEMPTS = 3

async def _claim_next_job():
    async with async_session_maker() as session:
        now = datetime.now(timezone.utc)
        stmt = (
            select(IndiaDistrictImportJob)
            .where(or_(
                IndiaDistrictImportJob.status == "QUEUED",
                and_(IndiaDistrictImportJob.status == "PROCESSING", or_(IndiaDistrictImportJob.lease_expires_at.is_(None), IndiaDistrictImportJob.lease_expires_at < now)),
            ))
            .order_by(IndiaDistrictImportJob.created_at.asc())
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        job = (await session.execute(stmt)).scalar_one_or_none()
        if job is None:
            return None
        job.status = "PROCESSING"
        job.attempts = int(job.attempts or 0) + 1
        job.started_at = now
        job.updated_at = now
        job.lease_expires_at = now + JOB_LEASE
        await session.commit()
        return {"id": job.id, "admin_id": job.submitted_by, "payload": bytes(job.payload_gzip or b""), "attempts": job.attempts}

async def _finish_job(job_id: str, *, result=None, error: str | None = None, attempts: int = 1):
    async with async_session_maker() as session:
        job = await session.get(IndiaDistrictImportJob, job_id)
        if job is None:
            return
        now = datetime.now(timezone.utc)
        job.updated_at = now
        job.lease_expires_at = None
        if error is None:
            job.status = "COMPLETED"
            job.completed_at = now
            job.result_json = json.dumps(result or {}, ensure_ascii=False, separators=(",", ":"))
            job.error_message = None
            job.payload_gzip = None
        elif attempts >= MAX_ATTEMPTS:
            job.status = "FAILED"
            job.completed_at = now
            job.error_message = error[:2000]
            job.payload_gzip = None
        else:
            job.status = "QUEUED"
            job.error_message = error[:2000]
        await session.commit()

async def _renew_job_lease(job_id: str):
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
        now = datetime.now(timezone.utc)
        async with async_session_maker() as session:
            await session.execute(
                update(IndiaDistrictImportJob)
                .where(IndiaDistrictImportJob.id == job_id, IndiaDistrictImportJob.status == "PROCESSING")
                .values(lease_expires_at=now + JOB_LEASE, updated_at=now)
            )
            await session.commit()

async def _process_one_job() -> bool:
    job = await _claim_next_job()
    if job is None:
        return False
    heartbeat = asyncio.create_task(_renew_job_lease(job["id"]), name=f"india-district-import-lease:{job['id']}")
    try:
        if not job["payload"]:
            raise RuntimeError("The queued import payload is missing.")
        async with async_session_maker() as session:
            result = await IndiaDistrictImportService(session).import_geojson_gzip(job["payload"], job["admin_id"])
        from backend.application.services.route_area_index import invalidate_route_area_index_cache
        invalidate_route_area_index_cache()
        await _finish_job(job["id"], result=result, attempts=job["attempts"])
        logger.info("India district import job %s completed: %s districts", job["id"], result.get("districts_imported", 0))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        logger.exception("India district import job %s failed (attempt %s)", job["id"], job["attempts"])
        # Client/data validation failures are deterministic; retry only transient server/infrastructure errors.
        attempts = MAX_ATTEMPTS if isinstance(exc, HTTPException) and 400 <= exc.status_code < 500 else job["attempts"]
        await _finish_job(job["id"], error=str(detail or "District import failed."), attempts=attempts)
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass
    return True

async def run_india_district_import_worker_loop():
    """Poll durable jobs; DB row locking prevents duplicate claims across workers."""
    while True:
        try:
            did_work = await _process_one_job()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("India district import worker cycle failed")
            did_work = False
        await asyncio.sleep(1 if did_work else 5)
