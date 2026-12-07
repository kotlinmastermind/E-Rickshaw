"""Auditable two-person manual evidence workflow for driver safety checks.

This path is deliberately not described as automated/provider verification. It
requires a previously Admin-reviewed source document and a different Admin to
approve the verification record. Police-clearance evidence must be at least
seven days old before approval, matching the aggregator onboarding hold.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.models import AuditLog, DriverDocument, DriverProfile, DriverSafetyVerification, User
from backend.domain.models.models import utc_now

IDENTITY_DOCUMENT_TYPES = {"IDENTITY_PROOF", "AADHAAR", "AADHAAR_CARD", "PASSPORT", "VOTER_ID"}
BACKGROUND_DOCUMENT_TYPES = {"POLICE_VERIFICATION"}
POLICE_CLEARANCE_MIN_AGE = timedelta(days=7)
_REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ./_:-]{2,127}$")


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class DriverSafetyVerificationService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _require_admin_actor(self, admin_id: str) -> None:
        actor = await self.db.get(User, admin_id)
        if not actor or str(actor.role or "").strip().lower() != "admin" or not actor.is_active:
            raise HTTPException(403, "An active administrator is required for safety verification actions.")

    async def list_for_driver(self, driver_id: str) -> dict[str, Any]:
        driver = await self.db.get(DriverProfile, driver_id)
        if not driver:
            raise HTTPException(404, "Driver record not found.")
        rows = (await self.db.execute(
            select(DriverSafetyVerification)
            .where(DriverSafetyVerification.driver_id == driver_id)
            .order_by(DriverSafetyVerification.created_at.desc())
        )).scalars().all()
        from backend.application.services.driver_safety_gate import get_current_manual_verification_records
        eligible_records = await get_current_manual_verification_records(self.db, driver_id)
        checks = []
        for row in rows:
            item = self._serialize(row)
            item["record_status"] = row.status
            if row.is_current and row.verification_type == "BACKGROUND" and _as_utc(row.evidence_issued_at) > utc_now() - POLICE_CLEARANCE_MIN_AGE:
                item["status"] = "WAITING_7_DAY_HOLD"
            elif row.status == "VERIFIED" and row.is_current and row.verification_type not in eligible_records:
                source_document = await self.db.get(DriverDocument, row.evidence_document_id)
                if _as_utc(row.expires_at) and _as_utc(row.expires_at) <= utc_now():
                    item["status"] = "EXPIRED"
                elif source_document and _as_utc(source_document.expires_at) and _as_utc(source_document.expires_at) <= utc_now():
                    item["status"] = "EXPIRED"
                elif row.verification_type == "IDENTITY":
                    item["status"] = "REVERIFICATION_REQUIRED"
                else:
                    item["status"] = "SOURCE_DOCUMENT_NOT_VALID"
            checks.append(item)
        return {
            "driver_id": driver_id,
            "manual_verification_available": True,
            "provider_integrations_configured": False,
            "checks": checks,
            "required_review_policy": "A different Admin must approve each submitted evidence record. Police clearance must be issued at least 7 days before approval.",
        }

    async def submit(
        self,
        *,
        driver_id: str,
        admin_id: str,
        verification_type: str,
        evidence_document_id: str,
        evidence_reference: str,
        evidence_issued_at: datetime,
        issuing_authority: Optional[str] = None,
        expires_at: Optional[datetime] = None,
        identity_and_live_person_match: bool = False,
    ) -> dict[str, Any]:
        await self._require_admin_actor(admin_id)
        kind = (verification_type or "").strip().upper()
        if kind not in {"IDENTITY", "BACKGROUND"}:
            raise HTTPException(422, "verification_type must be IDENTITY or BACKGROUND.")
        reference = (evidence_reference or "").strip()
        if (
            not _REFERENCE_RE.fullmatch(reference)
            or len(re.sub(r"\D", "", reference)) >= 12
            or re.fullmatch(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]", reference)
        ):
            raise HTTPException(422, "Provide a valid non-sensitive evidence reference (3-128 characters). Do not enter Aadhaar, PAN, or license numbers.")
        authority = (issuing_authority or "").strip() or None
        issued = _as_utc(evidence_issued_at)
        expiry = _as_utc(expires_at)
        now = utc_now()
        if issued is None or issued > now:
            raise HTTPException(422, "Evidence issue date cannot be in the future.")
        if expiry is not None and expiry <= now:
            raise HTTPException(422, "The evidence document has expired.")

        result = await self.db.execute(
            select(DriverProfile).where(DriverProfile.id == driver_id).with_for_update()
        )
        driver = result.scalar_one_or_none()
        if not driver:
            raise HTTPException(404, "Driver record not found.")
        document = await self.db.get(DriverDocument, evidence_document_id)
        if not document or document.driver_id != driver_id:
            raise HTTPException(404, "Evidence document not found for this driver.")
        if str(document.verification_status or "").upper() != "VERIFIED" or not document.reviewed_by or not document.reviewed_at:
            raise HTTPException(409, "Evidence document must first pass the existing Admin document review.")

        doc_type = str(document.document_type or "").strip().upper()
        if kind == "IDENTITY":
            if doc_type not in IDENTITY_DOCUMENT_TYPES:
                raise HTTPException(422, "Identity verification must reference a verified identity document.")
            if not identity_and_live_person_match:
                raise HTTPException(422, "Admin must attest that the original identity document and live applicant were matched in person.")
            method = "MANUAL_IN_PERSON_IDENTITY_MATCH"
            authority = authority or "VAISENTRA_ADMIN_IN_PERSON_REVIEW"
        else:
            if doc_type not in BACKGROUND_DOCUMENT_TYPES:
                raise HTTPException(422, "Background verification must reference a verified POLICE_VERIFICATION document.")
            if not authority or len(authority) < 3:
                raise HTTPException(422, "Issuing police authority is required for background verification.")
            method = "MANUAL_POLICE_CLEARANCE_DOCUMENT_REVIEW"

        # Replacing a current record immediately blocks the old clearance while
        # the new evidence is independently reviewed.
        current_rows = (await self.db.execute(
            select(DriverSafetyVerification).where(
                DriverSafetyVerification.driver_id == driver_id,
                DriverSafetyVerification.verification_type == kind,
                DriverSafetyVerification.is_current.is_(True),
            ).with_for_update()
        )).scalars().all()
        for row in current_rows:
            row.is_current = False
        if current_rows:
            await self.db.flush()
        if kind == "IDENTITY":
            driver.identity_verified = False
            driver.identity_reverification_due = True
        else:
            driver.background_check_status = "PENDING"
            driver.background_check_date = None

        record = DriverSafetyVerification(
            driver_id=driver_id,
            verification_type=kind,
            verification_method=method,
            status="PENDING_REVIEW",
            evidence_document_id=document.id,
            evidence_reference=reference,
            issuing_authority=authority,
            evidence_issued_at=issued,
            expires_at=expiry,
            submitted_by=admin_id,
            is_current=True,
            created_at=now,
            updated_at=now,
        )
        self.db.add(record)
        await self.db.flush()
        self._audit(admin_id, "DRIVER_SAFETY_EVIDENCE_SUBMITTED", driver_id, {
            "verification_type": kind,
            "verification_id": record.id,
            "evidence_document_id": document.id,
            "verification_method": method,
        })
        await self.db.commit()
        await self.db.refresh(record)
        return self._serialize(record)

    async def review(
        self,
        *,
        verification_id: str,
        admin_id: str,
        decision: str,
        review_notes: str,
    ) -> dict[str, Any]:
        await self._require_admin_actor(admin_id)
        decision = (decision or "").strip().upper()
        notes = (review_notes or "").strip()
        if decision not in {"VERIFY", "REJECT"}:
            raise HTTPException(422, "decision must be VERIFY or REJECT.")
        if len(notes) < 10:
            raise HTTPException(422, "Provide review notes of at least 10 characters.")
        record = (await self.db.execute(
            select(DriverSafetyVerification).where(
                DriverSafetyVerification.id == verification_id
            ).with_for_update()
        )).scalar_one_or_none()
        if not record or not record.is_current:
            raise HTTPException(404, "Current safety verification request not found.")
        if record.status != "PENDING_REVIEW":
            raise HTTPException(409, "Only a pending safety verification can be reviewed.")
        if record.submitted_by == admin_id:
            raise HTTPException(403, "The evidence submitter cannot approve their own verification.")

        document = await self.db.get(DriverDocument, record.evidence_document_id)
        if not document or document.driver_id != record.driver_id or str(document.verification_status or "").upper() != "VERIFIED":
            raise HTTPException(409, "The linked evidence document is no longer verified.")
        if document.reviewed_by and document.reviewed_by == admin_id:
            raise HTTPException(403, "The Admin who reviewed the source document cannot perform the independent safety approval.")
        now = utc_now()
        if _as_utc(document.expires_at) and _as_utc(document.expires_at) <= now:
            raise HTTPException(409, "The source evidence document has expired.")
        if _as_utc(record.expires_at) and _as_utc(record.expires_at) <= now:
            raise HTTPException(409, "The submitted verification evidence has expired.")

        driver = await self.db.get(DriverProfile, record.driver_id)
        if not driver:
            raise HTTPException(404, "Driver record not found.")
        if decision == "VERIFY":
            if record.verification_type == "BACKGROUND":
                if not record.issuing_authority:
                    raise HTTPException(422, "Police issuing authority is missing.")
                if _as_utc(record.evidence_issued_at) > now - POLICE_CLEARANCE_MIN_AGE:
                    raise HTTPException(409, "Police clearance must be at least 7 days old before driver onboarding approval.")
                driver.background_check_status = "VERIFIED_POLICE_CLEARED"
                driver.background_check_date = now
            else:
                driver.identity_verified = True
                driver.identity_reverification_due = False
                driver.last_identity_verified_at = now
            record.status = "VERIFIED"
        else:
            if record.verification_type == "IDENTITY":
                driver.identity_verified = False
            else:
                driver.background_check_status = "REJECTED"
            record.status = "REJECTED"
        record.reviewed_by = admin_id
        record.reviewed_at = now
        record.review_notes = notes
        record.updated_at = now
        self._audit(admin_id, f"DRIVER_SAFETY_EVIDENCE_{record.status}", record.driver_id, {
            "verification_type": record.verification_type,
            "verification_id": record.id,
            "evidence_document_id": record.evidence_document_id,
            "submitted_by": record.submitted_by,
        })
        await self.db.commit()
        await self.db.refresh(record)
        return self._serialize(record)

    async def revoke(self, *, verification_id: str, admin_id: str, reason: str) -> dict[str, Any]:
        await self._require_admin_actor(admin_id)
        notes = (reason or "").strip()
        if len(notes) < 10:
            raise HTTPException(422, "Provide a revocation reason of at least 10 characters.")
        record = (await self.db.execute(
            select(DriverSafetyVerification).where(
                DriverSafetyVerification.id == verification_id
            ).with_for_update()
        )).scalar_one_or_none()
        if not record or not record.is_current or record.status != "VERIFIED":
            raise HTTPException(404, "Current verified safety record not found.")
        if record.submitted_by == admin_id or record.reviewed_by == admin_id:
            raise HTTPException(403, "The original submitter or approver cannot revoke this verification.")
        driver = await self.db.get(DriverProfile, record.driver_id)
        if not driver:
            raise HTTPException(404, "Driver record not found.")
        record.status = "REVOKED"
        record.is_current = False
        record.review_notes = notes
        record.reviewed_by = admin_id
        record.reviewed_at = utc_now()
        record.updated_at = utc_now()
        if record.verification_type == "IDENTITY":
            driver.identity_verified = False
            driver.identity_reverification_due = True
        else:
            driver.background_check_status = "REVOKED"
        self._audit(admin_id, "DRIVER_SAFETY_EVIDENCE_REVOKED", driver.id, {
            "verification_type": record.verification_type,
            "verification_id": record.id,
            "reason": notes,
        })
        await self.db.commit()
        await self.db.refresh(record)
        return self._serialize(record)

    def _audit(self, actor_id: str, action: str, driver_id: str, metadata: dict[str, Any]) -> None:
        self.db.add(AuditLog(
            actor_id=actor_id,
            actor_role="admin",
            action=action,
            target_resource="driver_safety_verifications",
            target_id=driver_id,
            status="SUCCESS",
            metadata_json=json.dumps(metadata, separators=(",", ":")),
        ))

    @staticmethod
    def _serialize(row: DriverSafetyVerification) -> dict[str, Any]:
        return {
            "id": row.id,
            "driver_id": row.driver_id,
            "verification_type": row.verification_type,
            "verification_method": row.verification_method,
            "status": row.status,
            "evidence_document_id": row.evidence_document_id,
            "evidence_reference": row.evidence_reference,
            "issuing_authority": row.issuing_authority,
            "evidence_issued_at": _as_utc(row.evidence_issued_at).isoformat() if row.evidence_issued_at else None,
            "expires_at": _as_utc(row.expires_at).isoformat() if row.expires_at else None,
            "submitted_by": row.submitted_by,
            "reviewed_by": row.reviewed_by,
            "reviewed_at": _as_utc(row.reviewed_at).isoformat() if row.reviewed_at else None,
            "review_notes": row.review_notes,
            "is_current": row.is_current,
            "created_at": _as_utc(row.created_at).isoformat() if row.created_at else None,
        }
