from datetime import datetime, timedelta, timezone
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.application.services.driver_safety_gate import (
    _test_harness_bypass_enabled,
    driver_safety_eligibility_filters,
    get_current_manual_verification_records,
    is_driver_safety_verified,
)
from backend.application.services.driver_safety_verification_service import DriverSafetyVerificationService
from backend.application.services.admin_governance_service import AdminGovernanceService
from backend.core.config import settings
from backend.domain.models import DriverDocument, DriverProfile, User


def _phone():
    return "+919" + uuid.uuid4().hex[:9]


async def _records(db):
    suffix = uuid.uuid4().hex[:10].upper()
    driver_user = User(phone_number=_phone(), full_name="Safety Evidence Driver", role="driver", is_active=True, is_verified=True)
    submitter = User(phone_number=_phone(), full_name="Evidence Admin A", role="admin", is_active=True, is_verified=True)
    approver = User(phone_number=_phone(), full_name="Evidence Admin B", role="admin", is_active=True, is_verified=True)
    db.add_all([driver_user, submitter, approver])
    await db.flush()
    driver = DriverProfile(user_id=driver_user.id, license_number=f"DL-SAFETY-{suffix}", approval_status="APPROVED")
    db.add(driver)
    await db.flush()
    now = datetime.now(timezone.utc)
    identity_doc = DriverDocument(
        driver_id=driver.id, document_type="IDENTITY_PROOF", storage_path=f"private://{suffix}/identity",
        file_name="identity.pdf", mime_type="application/pdf", file_size_bytes=1200,
        file_hash_sha256=uuid.uuid4().hex + uuid.uuid4().hex[:32], verification_status="VERIFIED",
        reviewed_by=submitter.id, reviewed_at=now,
    )
    police_doc = DriverDocument(
        driver_id=driver.id, document_type="POLICE_VERIFICATION", storage_path=f"private://{suffix}/police",
        file_name="police-clearance.pdf", mime_type="application/pdf", file_size_bytes=1300,
        file_hash_sha256=uuid.uuid4().hex + uuid.uuid4().hex[:32], verification_status="VERIFIED",
        reviewed_by=submitter.id, reviewed_at=now,
    )
    db.add_all([identity_doc, police_doc])
    await db.commit()
    await db.refresh(driver)
    await db.refresh(identity_doc)
    await db.refresh(police_doc)
    return driver, submitter, approver, identity_doc, police_doc


@pytest.mark.asyncio
async def test_two_admin_manual_verification_allows_safety_gate_and_revoke_blocks_it(db_session, monkeypatch):
    monkeypatch.setattr(settings, "TESTING", False)
    driver, submitter, approver, identity_doc, police_doc = await _records(db_session)
    service = DriverSafetyVerificationService(db_session)
    now = datetime.now(timezone.utc)

    identity = await service.submit(
        driver_id=driver.id, admin_id=submitter.id, verification_type="IDENTITY",
        evidence_document_id=identity_doc.id, evidence_reference="IN-PERSON-REVIEW-2026",
        evidence_issued_at=now, identity_and_live_person_match=True,
    )
    background = await service.submit(
        driver_id=driver.id, admin_id=submitter.id, verification_type="BACKGROUND",
        evidence_document_id=police_doc.id, evidence_reference="POLICE-ACK-2026-001",
        issuing_authority="Patna District Police", evidence_issued_at=now - timedelta(days=10),
    )

    with pytest.raises(HTTPException) as self_approval:
        await service.review(verification_id=identity["id"], admin_id=submitter.id,
                             decision="VERIFY", review_notes="Attempted self approval")
    assert self_approval.value.status_code == 403

    await service.review(verification_id=identity["id"], admin_id=approver.id,
                         decision="VERIFY", review_notes="Photo and original checked in person")
    await service.review(verification_id=background["id"], admin_id=approver.id,
                         decision="VERIFY", review_notes="Police clearance checked against original")

    await db_session.refresh(driver)
    assert await is_driver_safety_verified(driver, db_session) is True
    manual = await get_current_manual_verification_records(db_session, driver.id)
    assert set(manual) == {"IDENTITY", "BACKGROUND"}
    eligible_id = (await db_session.execute(
        select(DriverProfile.id).where(DriverProfile.id == driver.id, *driver_safety_eligibility_filters())
    )).scalar_one_or_none()
    assert eligible_id == driver.id

    third_admin = User(phone_number=_phone(), full_name="Evidence Admin C", role="admin", is_active=True)
    db_session.add(third_admin)
    await db_session.flush()
    await service.revoke(verification_id=background["id"], admin_id=third_admin.id,
                         reason="Police authority withdrew the submitted clearance")
    await db_session.refresh(driver)
    assert await is_driver_safety_verified(driver, db_session) is False
    assert "BACKGROUND" not in await get_current_manual_verification_records(db_session, driver.id)


@pytest.mark.asyncio
async def test_police_clearance_must_be_seven_days_old_and_document_must_be_verified(db_session, monkeypatch):
    monkeypatch.setattr(settings, "TESTING", False)
    driver, submitter, approver, _, police_doc = await _records(db_session)
    service = DriverSafetyVerificationService(db_session)
    pending = await service.submit(
        driver_id=driver.id, admin_id=submitter.id, verification_type="BACKGROUND",
        evidence_document_id=police_doc.id, evidence_reference="POLICE-ACK-RECENT-01",
        issuing_authority="Patna District Police", evidence_issued_at=datetime.now(timezone.utc) - timedelta(days=5),
    )
    with pytest.raises(HTTPException) as too_recent:
        await service.review(verification_id=pending["id"], admin_id=approver.id,
                             decision="VERIFY", review_notes="Checked the police record")
    assert too_recent.value.status_code == 409
    records = await service.list_for_driver(driver.id)
    background = next(item for item in records["checks"] if item["id"] == pending["id"])
    assert background["record_status"] == "PENDING_REVIEW"
    assert background["status"] == "WAITING_7_DAY_HOLD"
    review = await AdminGovernanceService(db_session).get_driver_safety_review(driver.id)
    assert review["background_check_status"] == "WAITING_7_DAY_HOLD"

    # A document that loses its own Admin-verified status can no longer qualify.
    police_doc.verification_status = "REJECTED"
    await db_session.commit()
    with pytest.raises(HTTPException) as revoked_doc:
        await service.review(verification_id=pending["id"], admin_id=approver.id,
                             decision="VERIFY", review_notes="Recheck after document status change")
    assert revoked_doc.value.status_code == 409


def test_test_harness_bypass_is_disabled_in_staging_and_production(monkeypatch):
    monkeypatch.setattr(settings, "TESTING", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    assert _test_harness_bypass_enabled() is False
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert _test_harness_bypass_enabled() is False
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert _test_harness_bypass_enabled() is True
