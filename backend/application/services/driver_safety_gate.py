"""Fail-closed driver safety gate backed by provider or auditable manual evidence."""
from datetime import timedelta

from sqlalchemy import and_, exists, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.domain.models import DriverDocument, DriverProfile, DriverSafetyVerification
from backend.domain.models.models import utc_now

VERIFIED_BACKGROUND_STATUSES = frozenset({"VERIFIED", "VERIFIED_POLICE_CLEARED"})

# Provider adapters are not registered in this deployment. Do not enable these
# flags through environment variables: a real adapter must supply verified,
# signed provider results before these can become true.
IDENTITY_PROVIDER_CONFIGURED = False
BACKGROUND_PROVIDER_CONFIGURED = False
POLICE_CLEARANCE_MIN_AGE = timedelta(days=7)


def _test_harness_bypass_enabled() -> bool:
    """Never permit a fixture bypass in staging or production, even if misconfigured."""
    environment = str(getattr(settings, "ENVIRONMENT", "development") or "development").strip().lower()
    return environment not in {"staging", "production"} and bool(getattr(settings, "TESTING", False))


def _manual_verified_exists(verification_type: str, *, background: bool = False):
    now = utc_now()
    conditions = [
        DriverSafetyVerification.driver_id == DriverProfile.id,
        DriverSafetyVerification.verification_type == verification_type,
        DriverSafetyVerification.status == "VERIFIED",
        DriverSafetyVerification.is_current.is_(True),
        DriverSafetyVerification.reviewed_by.is_not(None),
        DriverSafetyVerification.reviewed_by != DriverSafetyVerification.submitted_by,
        DriverDocument.id == DriverSafetyVerification.evidence_document_id,
        DriverDocument.verification_status == "VERIFIED",
        DriverDocument.reviewed_by.is_not(None),
        DriverDocument.reviewed_at.is_not(None),
        or_(
            and_(DriverSafetyVerification.verification_type == "IDENTITY", func.upper(DriverDocument.document_type).in_(["IDENTITY_PROOF", "AADHAAR", "AADHAAR_CARD", "PASSPORT", "VOTER_ID"])),
            and_(DriverSafetyVerification.verification_type == "BACKGROUND", func.upper(DriverDocument.document_type) == "POLICE_VERIFICATION"),
        ),
        or_(DriverDocument.expires_at.is_(None), DriverDocument.expires_at > now),
        or_(DriverSafetyVerification.expires_at.is_(None), DriverSafetyVerification.expires_at > now),
    ]
    if background:
        conditions.append(DriverSafetyVerification.evidence_issued_at <= now - POLICE_CLEARANCE_MIN_AGE)
        conditions.append(DriverSafetyVerification.issuing_authority.is_not(None))
    return exists(
        select(DriverSafetyVerification.id)
        .join(DriverDocument, DriverDocument.id == DriverSafetyVerification.evidence_document_id)
        .where(*conditions)
    )


def driver_safety_eligibility_filters():
    """SQL predicates shared by dispatch candidate selection and duty gating."""
    if _test_harness_bypass_enabled():
        return (true(),)

    identity_provider_pass = (
        and_(
            DriverProfile.identity_verified.is_(True),
            DriverProfile.identity_reverification_due.is_(False),
        ) if IDENTITY_PROVIDER_CONFIGURED else false()
    )
    background_provider_pass = (
        func.upper(DriverProfile.background_check_status).in_(VERIFIED_BACKGROUND_STATUSES)
        if BACKGROUND_PROVIDER_CONFIGURED else false()
    )
    identity_manual_pass = and_(
        DriverProfile.identity_reverification_due.is_(False),
        _manual_verified_exists("IDENTITY"),
    )
    background_manual_pass = _manual_verified_exists("BACKGROUND", background=True)
    return (
        or_(identity_provider_pass, identity_manual_pass),
        or_(background_provider_pass, background_manual_pass),
    )


async def get_current_manual_verification_records(db: AsyncSession, driver_id: str) -> dict[str, DriverSafetyVerification]:
    """Return only current, verified, evidence-backed manual checks."""
    now = utc_now()
    rows = (await db.execute(
        select(DriverSafetyVerification)
        .join(DriverDocument, DriverDocument.id == DriverSafetyVerification.evidence_document_id)
        .where(
            DriverSafetyVerification.driver_id == driver_id,
            DriverSafetyVerification.status == "VERIFIED",
            DriverSafetyVerification.is_current.is_(True),
            DriverSafetyVerification.reviewed_by.is_not(None),
            DriverSafetyVerification.reviewed_by != DriverSafetyVerification.submitted_by,
            DriverDocument.verification_status == "VERIFIED",
            DriverDocument.reviewed_by.is_not(None),
            DriverDocument.reviewed_at.is_not(None),
            or_(
                and_(DriverSafetyVerification.verification_type == "IDENTITY", func.upper(DriverDocument.document_type).in_(["IDENTITY_PROOF", "AADHAAR", "AADHAAR_CARD", "PASSPORT", "VOTER_ID"])),
                and_(DriverSafetyVerification.verification_type == "BACKGROUND", func.upper(DriverDocument.document_type) == "POLICE_VERIFICATION"),
            ),
            or_(DriverDocument.expires_at.is_(None), DriverDocument.expires_at > now),
            or_(DriverSafetyVerification.expires_at.is_(None), DriverSafetyVerification.expires_at > now),
        )
    )).scalars().all()
    result = {}
    for row in rows:
        if row.verification_type == "BACKGROUND":
            issued = row.evidence_issued_at
            if issued.tzinfo is None:
                from datetime import timezone
                issued = issued.replace(tzinfo=timezone.utc)
            if issued > now - POLICE_CLEARANCE_MIN_AGE or not row.issuing_authority:
                continue
        result[row.verification_type] = row
    return result


async def is_driver_safety_verified(driver: DriverProfile, db: AsyncSession) -> bool:
    """Async, in-memory equivalent of the dispatch SQL safety gate."""
    if _test_harness_bypass_enabled():
        return True
    manual_records = await get_current_manual_verification_records(db, driver.id)
    identity_provider_ok = bool(
        IDENTITY_PROVIDER_CONFIGURED
        and driver.identity_verified is True
        and driver.identity_reverification_due is False
    )
    background_provider_ok = bool(
        BACKGROUND_PROVIDER_CONFIGURED
        and str(driver.background_check_status or "").strip().upper() in VERIFIED_BACKGROUND_STATUSES
    )
    identity_ok = identity_provider_ok or (
        driver.identity_reverification_due is False and "IDENTITY" in manual_records
    )
    background_ok = background_provider_ok or "BACKGROUND" in manual_records
    return bool(identity_ok and background_ok)
