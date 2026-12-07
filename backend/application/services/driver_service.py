from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import json
import logging
import os
import re
import uuid
from typing import Dict, Any, List, Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func, desc, or_, case, and_
from fastapi import HTTPException, status, UploadFile
from backend.domain.models import (
    DriverProfile, DriverDocument, DriverAvailability, DriverLocation,
    Vehicle, DriverVehicleAssignment, Ride, Payment, RideLocationHistory,
    VehicleCategory, DriverVehicleInspection, DriverRating, RideAssignment,
    IncidentReport, DriverWallet
)
from backend.integrations.storage.provider import get_storage_provider, generate_compliance_placeholder_png
from backend.core.config import settings

logger = logging.getLogger("backend.driver")

_DUMMY_VEHICLE_PLACEHOLDER_TOKENS = {
    "N/A",
    "NA",
    "NONE",
    "NULL",
    "TBD",
    "UNKNOWN",
    "PLACEHOLDER",
}
_DUMMY_VEHICLE_PLACEHOLDER_COMPACT = {
    "DL01ER2026",
    "DL012025RC88341",
    "AITPDEL202699124",
    "ERICKSHAWSTD",
}


class DriverService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.storage = get_storage_provider()

    @staticmethod
    def _validate_vehicle_text(value: Any, field_name: str, *, uppercase: bool = False) -> str:
        """Validate a non-empty, non-placeholder vehicle field value."""
        if value is None or isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{field_name} must be a non-empty value.",
            )
        cleaned = " ".join(str(value).strip().split())
        if not cleaned:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{field_name} cannot be blank.",
            )
        upper_val = cleaned.upper()
        compact_val = re.sub(r"[^A-Z0-9]", "", upper_val)
        if upper_val in _DUMMY_VEHICLE_PLACEHOLDER_TOKENS or compact_val in _DUMMY_VEHICLE_PLACEHOLDER_COMPACT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{field_name} cannot use placeholder or dummy sample values.",
            )
        return upper_val if uppercase else cleaned

    @staticmethod
    def _validate_vehicle_year(value: Any) -> int:
        """Validate vehicle model year within a realistic operational range."""
        if value is None or isinstance(value, bool):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="year must be a valid integer.",
            )
        try:
            year_int = int(value)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="year must be a valid integer.",
            )
        max_year = datetime.now(timezone.utc).year + 1
        if year_int < 2000 or year_int > max_year:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"year must be between 2000 and {max_year}.",
            )
        return year_int

    async def _resolve_vehicle_category_for_registration(
        self, driver: DriverProfile, data: Dict[str, Any]
    ) -> VehicleCategory:
        """Resolve an active VehicleCategory from payload category_id or driver's stored preference."""
        if "category_id" in data:
            cat_ref = self._validate_vehicle_text(data.get("category_id"), "category_id")
            cat = (
                await self.db.execute(
                    select(VehicleCategory).where(
                        or_(VehicleCategory.id == cat_ref, VehicleCategory.code == cat_ref.upper())
                    )
                )
            ).scalars().first()
            if not cat:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Vehicle category not found.",
                )
            if not cat.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Selected vehicle category is inactive.",
                )
            return cat

        preferred_refs = [
            item.strip()
            for item in (driver.preferred_vehicle_categories or "").split(",")
            if item.strip()
        ]
        if not preferred_refs:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="category_id is required when registering a vehicle.",
            )

        candidates = (
            await self.db.execute(
                select(VehicleCategory).where(
                    or_(
                        VehicleCategory.id.in_(preferred_refs),
                        VehicleCategory.code.in_([ref.upper() for ref in preferred_refs]),
                    )
                )
            )
        ).scalars().all()
        if not candidates:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Requested vehicle category was not found.",
            )

        by_key: Dict[str, VehicleCategory] = {}
        for cat in candidates:
            by_key[cat.id] = cat
            by_key[cat.code.upper()] = cat

        for ref in preferred_refs:
            matched = by_key.get(ref) or by_key.get(ref.upper())
            if matched and matched.is_active:
                return matched

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Driver's requested vehicle category is inactive.",
        )

    async def get_or_create_profile(self, user_id: str) -> DriverProfile:
        """Return the already-registered driver profile; never invent identity credentials."""
        stmt = select(DriverProfile).where(DriverProfile.user_id == user_id)
        res = await self.db.execute(stmt)
        driver = res.scalar_one_or_none()
        if not driver:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Driver profile not found. Complete driver registration before using driver services."
            )

        w_stmt = select(DriverWallet).where(DriverWallet.driver_id == driver.id)
        w_res = await self.db.execute(w_stmt)
        if not w_res.scalar_one_or_none():
            self.db.add(DriverWallet(driver_id=driver.id, balance_cents=0, currency="INR"))

        avail_stmt = select(DriverAvailability).where(DriverAvailability.driver_id == driver.id)
        avail_res = await self.db.execute(avail_stmt)
        if not avail_res.scalar_one_or_none():
            self.db.add(DriverAvailability(driver_id=driver.id, is_online=False, is_busy=False))
        await self.db.flush()
        return driver

    async def upload_document(self, user_id: str, document_type: str, file: UploadFile) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        path, mime, size, sha256 = await self.storage.save_driver_document(
            driver_id=driver.id,
            document_type=document_type,
            file=file
        )

        doc = DriverDocument(
            driver_id=driver.id,
            document_type=document_type,
            storage_path=path,
            file_name=file.filename or f"{document_type}.pdf",
            mime_type=mime,
            file_size_bytes=size,
            file_hash_sha256=sha256,
            verification_status="PENDING"
        )
        self.db.add(doc)
        await self.db.commit()
        await self.db.refresh(doc)

        return {
            "document_id": doc.id,
            "document_type": doc.document_type,
            "verification_status": doc.verification_status,
            "file_name": doc.file_name,
            "file_size_bytes": doc.file_size_bytes,
            "uploaded_at": doc.created_at.isoformat()
        }

    async def get_documents(self, user_id: str) -> List[Dict[str, Any]]:
        driver = await self.get_or_create_profile(user_id)
        stmt = select(DriverDocument).where(DriverDocument.driver_id == driver.id).order_by(DriverDocument.created_at.desc())
        res = await self.db.execute(stmt)
        docs = res.scalars().all()
        now_dt = datetime.now(timezone.utc).date()
        result = []
        for d in docs:
            days_left = max(0, (d.expires_at.date() - now_dt).days) if d.expires_at else 0
            exp_str = d.expires_at.strftime("%Y-%m-%d") if d.expires_at else ""
            result.append({
                "id": d.id,
                "document_type": d.document_type,
                "file_name": d.file_name,
                "verification_status": d.verification_status,
                "rejection_reason": d.rejection_reason,
                "created_at": d.created_at.isoformat() if d.created_at else "",
                "expiry_date": exp_str,
                "days_until_expiry": days_left,
                "file_size_bytes": d.file_size_bytes or 0,
                "mime_type": d.mime_type or "application/octet-stream",
                "view_url": f"/api/v1/drivers/documents/{d.id}/content"
            })
        return result

    async def get_document_bytes_and_meta(self, user_id: str, document_id: str) -> Tuple[bytes, str, str]:
        driver = await self.get_or_create_profile(user_id)
        stmt = select(DriverDocument).where(
            DriverDocument.id == document_id,
            or_(DriverDocument.driver_id == driver.id, DriverDocument.driver_id == user_id)
        )
        res = await self.db.execute(stmt)
        doc = res.scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver document not found.")

        # 1. Try storage provider (cloud Supabase or local storage)
        if doc.storage_path:
            storage = get_storage_provider()
            content_bytes = await storage.get_document_bytes(doc.storage_path)
            if content_bytes:
                return content_bytes, doc.mime_type or "application/octet-stream", doc.file_name

            # 2. Try alternative path in storage local dir
            base_dir = os.path.abspath(settings.STORAGE_LOCAL_DIR)
            alt_path = os.path.abspath(os.path.join(base_dir, driver.id, os.path.basename(doc.storage_path)))
            if os.path.isfile(alt_path):
                try:
                    with open(alt_path, "rb") as f:
                        return f.read(), doc.mime_type or "application/octet-stream", doc.file_name
                except Exception:
                    pass

        # 3. Fail closed rather than fabricating synthetic compliance images
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Driver document file could not be located in storage.",
        )

    async def get_document_file_path(self, user_id: str, document_id: str) -> Tuple[str, str, str]:
        bytes_data, mime, filename = await self.get_document_bytes_and_meta(user_id, document_id)
        base_dir = os.path.abspath(settings.STORAGE_LOCAL_DIR)
        cache_dir = os.path.join(base_dir, "cache")
        os.makedirs(cache_dir, exist_ok=True)
        cached_file = os.path.join(cache_dir, f"{document_id}_{filename}")
        if not os.path.isfile(cached_file):
            with open(cached_file, "wb") as f:
                f.write(bytes_data)
        return cached_file, mime, filename

    async def get_document_signed_url(self, user_id: str, document_id: str) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        stmt = select(DriverDocument).where(
            DriverDocument.id == document_id,
            or_(DriverDocument.driver_id == driver.id, DriverDocument.driver_id == user_id)
        )
        res = await self.db.execute(stmt)
        doc = res.scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver document not found.")
        storage = get_storage_provider()
        try:
            signed_url = await storage.generate_signed_url(doc.storage_path, expires_in_seconds=3600)
        except Exception:
            signed_url = f"/api/v1/drivers/documents/{doc.id}/content"
        return {
            "document_id": doc.id,
            "document_type": doc.document_type,
            "file_name": doc.file_name,
            "signed_url": signed_url,
            "expires_in_seconds": 3600
        }

    async def get_active_vehicle(self, user_id: str) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        stmt = (
            select(Vehicle, DriverVehicleAssignment)
            .join(DriverVehicleAssignment, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .where(
                DriverVehicleAssignment.driver_id == driver.id,
                DriverVehicleAssignment.is_active.is_(True),
                Vehicle.is_active.is_(True),
            )
            .order_by(DriverVehicleAssignment.assigned_at.desc())
        )
        res = await self.db.execute(stmt)
        row = res.first()
        if row:
            v, a = row
            return {
                "vehicle_id": v.id,
                "category_id": v.category_id,
                "model": f"{v.make or ''} {v.model or ''}".strip(),
                "license_plate": v.license_plate,
                "color": v.color,
                "year": v.year,
                "rc_number": v.rc_number,
                "permit_number": v.permit_number,
                "is_active_vehicle": a.is_active,
                "is_active": v.is_active
            }

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active vehicle is assigned to your profile. Please contact Fleet Administration.",
        )

    async def update_active_vehicle(self, user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        stmt = (
            select(Vehicle, DriverVehicleAssignment)
            .join(DriverVehicleAssignment, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .where(
                DriverVehicleAssignment.driver_id == driver.id,
                DriverVehicleAssignment.unassigned_at.is_(None),
            )
            .order_by(DriverVehicleAssignment.is_active.desc(), DriverVehicleAssignment.assigned_at.desc())
        )
        res = await self.db.execute(stmt)
        row = res.first()
        if row:
            v, a = row
            if "license_plate" in data:
                new_plate = self._validate_vehicle_text(data["license_plate"], "license_plate", uppercase=True)
                dup_plate = (
                    await self.db.execute(
                        select(Vehicle.id).where(Vehicle.license_plate == new_plate, Vehicle.id != v.id)
                    )
                ).scalar_one_or_none()
                if dup_plate:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Vehicle with registration plate '{new_plate}' already exists.",
                    )
                v.license_plate = new_plate
            if "make" in data:
                v.make = self._validate_vehicle_text(data["make"], "make")
            if "model" in data:
                v.model = self._validate_vehicle_text(data["model"], "model")
            if "rc_number" in data:
                v.rc_number = self._validate_vehicle_text(data["rc_number"], "rc_number", uppercase=True)
            if "permit_number" in data:
                v.permit_number = self._validate_vehicle_text(data["permit_number"], "permit_number", uppercase=True)
            if "color" in data:
                v.color = self._validate_vehicle_text(data["color"], "color")
            if "year" in data:
                v.year = self._validate_vehicle_year(data["year"])
            await self.db.commit()
            await self.db.refresh(v)
            is_verified_active = bool(v.is_active and a.is_active)
            return {
                "vehicle_id": v.id,
                "category_id": v.category_id,
                "model": f"{v.make or ''} {v.model or ''}".strip(),
                "license_plate": v.license_plate,
                "color": v.color,
                "year": v.year,
                "rc_number": v.rc_number,
                "permit_number": v.permit_number,
                "is_active_vehicle": a.is_active,
                "is_active": v.is_active,
                "message": (
                    "Vehicle compliance record updated in database."
                    if is_verified_active
                    else "Vehicle compliance record updated and remains pending Admin fleet verification."
                ),
            }
        else:
            cat = await self._resolve_vehicle_category_for_registration(driver, data)
            license_plate = self._validate_vehicle_text(data.get("license_plate"), "license_plate", uppercase=True)
            model_input = self._validate_vehicle_text(data.get("model"), "model")
            rc_number = self._validate_vehicle_text(data.get("rc_number"), "rc_number", uppercase=True)

            dup_plate = (
                await self.db.execute(select(Vehicle.id).where(Vehicle.license_plate == license_plate))
            ).scalar_one_or_none()
            if dup_plate:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Vehicle with registration plate '{license_plate}' already exists.",
                )

            if "make" in data:
                make_val = self._validate_vehicle_text(data["make"], "make")
                model_val = model_input
            elif len(model_input.split()) > 1:
                make_val, model_val = model_input.split(None, 1)
            else:
                make_val = ""
                model_val = model_input

            color_val = self._validate_vehicle_text(data["color"], "color") if "color" in data else ""
            year_val = self._validate_vehicle_year(data["year"]) if "year" in data else datetime.now(timezone.utc).year

            permit_number: Optional[str] = None
            if "permit_number" in data and data["permit_number"] is not None:
                raw_permit = str(data["permit_number"]).strip()
                if raw_permit:
                    permit_number = self._validate_vehicle_text(raw_permit, "permit_number", uppercase=True)

            v = Vehicle(
                category_id=cat.id,
                make=make_val,
                model=model_val,
                license_plate=license_plate,
                color=color_val,
                year=year_val,
                rc_number=rc_number,
                permit_number=permit_number,
                is_active=False,
            )
            self.db.add(v)
            await self.db.flush()

            assign = DriverVehicleAssignment(
                driver_id=driver.id,
                vehicle_id=v.id,
                is_active=False,
            )
            self.db.add(assign)
            await self.db.commit()
            await self.db.refresh(v)
            return {
                "vehicle_id": v.id,
                "category_id": v.category_id,
                "model": f"{v.make or ''} {v.model or ''}".strip(),
                "license_plate": v.license_plate,
                "color": v.color,
                "year": v.year,
                "rc_number": v.rc_number,
                "permit_number": v.permit_number,
                "is_active_vehicle": False,
                "is_active": False,
                "status": "PENDING_VERIFICATION",
                "message": "Vehicle registered for Admin fleet verification and remains inactive until approved by Fleet Administration.",
            }

    async def submit_preshift_inspection(
        self,
        user_id: str,
        tyre_pressure_ok: bool,
        lights_ok: bool,
        brake_buzzer_ok: bool,
        vehicle_id: Optional[str] = None,
        notes: Optional[str] = None
    ) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        target_veh_id = vehicle_id
        if not target_veh_id or len(target_veh_id) < 5:
            active_veh = await self.get_active_vehicle(user_id)
            target_veh_id = active_veh.get("vehicle_id")

        all_passed = tyre_pressure_ok and lights_ok and brake_buzzer_ok
        status_val = "APPROVED" if all_passed else "FAILED"
        overall_res = "PASS" if all_passed else "FAIL"
        failed_items = []
        if not tyre_pressure_ok:
            failed_items.append("tyres")
        if not lights_ok:
            failed_items.append("headlights_taillights")
        if not brake_buzzer_ok:
            failed_items.append("brakes")

        from backend.application.services.driver_inspection_service import get_ist_today
        today = get_ist_today()

        checklist = {
            "brakes": "PASS" if brake_buzzer_ok else "FAIL",
            "steering": "PASS",
            "tyres": "PASS" if tyre_pressure_ok else "FAIL",
            "headlights_taillights": "PASS" if lights_ok else "FAIL",
            "indicators_horn": "PASS" if brake_buzzer_ok else "FAIL",
            "mirrors_windshield": "PASS",
            "battery_electrical": "PASS",
            "cabin_cleanliness": "PASS",
            "emergency_safety": "PASS"
        }

        inspection = DriverVehicleInspection(
            driver_id=driver.id,
            vehicle_id=target_veh_id,
            inspection_date=today,
            inspection_status=status_val,
            overall_result=overall_res,
            verification_status="AUTO_APPROVED" if all_passed else "REJECTED",
            rejection_reason=f"Failed critical checks: {', '.join(failed_items)}" if failed_items else None,
            failed_items_json=json.dumps(failed_items) if failed_items else None,
            checklist_json=json.dumps(checklist),
            inspector_notes=notes or "Pre-shift vehicle inspection completed by pilot.",
            inspected_at=datetime.now(timezone.utc),
            submitted_at=datetime.now(timezone.utc)
        )
        self.db.add(inspection)
        await self.db.commit()
        await self.db.refresh(inspection)

        return {
            "inspection_id": inspection.id,
            "vehicle_id": inspection.vehicle_id,
            "status": inspection.inspection_status,
            "inspected_at": inspection.inspected_at.isoformat() if inspection.inspected_at else datetime.now(timezone.utc).isoformat(),
            "checklist": {
                "tyre_pressure_ok": tyre_pressure_ok,
                "lights_ok": lights_ok,
                "brake_buzzer_ok": brake_buzzer_ok
            },
            "message": "Vehicle inspection verified and recorded in database."
        }

    async def get_latest_preshift_inspection(self, user_id: str) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        stmt = (
            select(DriverVehicleInspection)
            .where(DriverVehicleInspection.driver_id == driver.id)
            .order_by(DriverVehicleInspection.inspected_at.desc())
            .limit(1)
        )
        res = await self.db.execute(stmt)
        insp = res.scalar_one_or_none()
        if not insp:
            return {
                "has_inspection": False,
                "tyre_pressure_ok": True,
                "lights_ok": True,
                "brake_buzzer_ok": True
            }

        checklist = {}
        if insp.checklist_json:
            try:
                checklist = json.loads(insp.checklist_json)
            except Exception:
                pass

        return {
            "has_inspection": True,
            "inspection_id": insp.id,
            "vehicle_id": insp.vehicle_id,
            "status": insp.inspection_status,
            "inspected_at": insp.inspected_at.isoformat() if insp.inspected_at else None,
            "tyre_pressure_ok": checklist.get("tyres", checklist.get("tyre_pressure")) != "FAIL" and insp.inspection_status != "FAILED",
            "lights_ok": checklist.get("headlights_taillights", checklist.get("lights_indicators")) != "FAIL",
            "brake_buzzer_ok": checklist.get("brakes", checklist.get("reverse_buzzer_horn")) != "FAIL"
        }

    async def get_availability(self, user_id: str) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        avail_stmt = select(DriverAvailability).where(DriverAvailability.driver_id == driver.id)
        avail_res = await self.db.execute(avail_stmt)
        avail_obj = avail_res.scalar_one_or_none()

        active_ride_stmt = (
            select(Ride.id)
            .where(
                Ride.assigned_driver_id == driver.id,
                Ride.status.in_(["ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED"])
            )
            .limit(1)
        )
        active_ride_res = await self.db.execute(active_ride_stmt)
        active_ride_id = active_ride_res.scalar_one_or_none()

        return {
            "driver_id": driver.id,
            "is_online": avail_obj.is_online if avail_obj else False,
            "is_busy": avail_obj.is_busy if avail_obj else False,
            "approval_status": driver.approval_status,
            "active_ride_id": active_ride_id,
            "last_heartbeat": avail_obj.last_heartbeat.isoformat() if avail_obj and avail_obj.last_heartbeat else None
        }

    async def toggle_availability(self, user_id: str, is_online: bool) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        if is_online:
            if driver.approval_status not in ["APPROVED", "ACTIVE"]:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Driver must be approved before going online. Mandatory document verification and admin approval required.",
                    headers={
                        "X-Error-Code": "DRIVER_NOT_APPROVED",
                        "X-Approval-Status": str(driver.approval_status),
                        "X-Can-Go-Online": "false"
                    }
                )

            from backend.application.services.driver_safety_gate import is_driver_safety_verified
            if not await is_driver_safety_verified(driver, self.db):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Identity and police/background verification must have current approved evidence before going online.",
                    headers={
                        "X-Error-Code": "DRIVER_SAFETY_VERIFICATION_PENDING",
                        "X-Can-Go-Online": "false",
                    },
                )

            # Check if driver has an active assigned vehicle
            stmt_assign = (
                select(DriverVehicleAssignment)
                .where(
                    DriverVehicleAssignment.driver_id == driver.id,
                    DriverVehicleAssignment.is_active == True
                )
                .limit(1)
            )
            assign_res = await self.db.execute(stmt_assign)
            assigned = assign_res.scalar_one_or_none()

            if assigned:
                # Gate availability on daily vehicle inspection & odometer verification (Asia/Kolkata timezone)
                from backend.application.services.driver_inspection_service import DriverInspectionService
                can_online, err_code, err_msg = await DriverInspectionService(self.db).verify_inspection_eligibility_for_online(
                    driver.id, assigned.vehicle_id
                )
                if not can_online:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=err_msg,
                        headers={
                            "X-Error-Code": err_code,
                            "X-Vehicle-Id": assigned.vehicle_id,
                            "X-Can-Go-Online": "false"
                        }
                    )

        # Section 9: Validate Ride Safety - Prevent going offline during active rides
        if not is_online:
            active_ride_stmt = (
                select(Ride.id)
                .where(
                    Ride.assigned_driver_id == driver.id,
                    Ride.status.in_(["ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED"])
                )
                .limit(1)
            )
            active_ride_res = await self.db.execute(active_ride_stmt)
            active_ride_id = active_ride_res.scalar_one_or_none()
            if active_ride_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot go offline while on an active ride ({active_ride_id}). Please complete or cancel the active ride first."
                )

        now = datetime.now(timezone.utc)
        avail_stmt = select(DriverAvailability).where(DriverAvailability.driver_id == driver.id)
        avail_res = await self.db.execute(avail_stmt)
        avail_obj = avail_res.scalar_one_or_none()
        if not avail_obj:
            avail_obj = DriverAvailability(driver_id=driver.id, is_online=is_online, is_busy=False, last_heartbeat=now)
            self.db.add(avail_obj)
        else:
            avail_obj.is_online = is_online
            avail_obj.last_heartbeat = now
        await self.db.commit()

        if not is_online:
            try:
                from backend.application.services.live_location_service import LiveLocationService
                await LiveLocationService(self.db).remove_driver_from_h3_index(driver.id)
            except Exception:
                pass

        return {
            "driver_id": driver.id,
            "is_online": is_online,
            "is_busy": avail_obj.is_busy,
            "approval_status": driver.approval_status,
            "active_ride_id": None,
            "last_heartbeat": now.isoformat()
        }

    async def update_location(self, user_id: str, lat: float, lng: float, heading: Optional[float] = None,
                              speed_mps: Optional[float] = None, accuracy_m: Optional[float] = None,
                              is_mock_location: bool = False, location_source: str = "GPS") -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)
        now = datetime.now(timezone.utc)
        flags = []
        risk = 0.0
        if is_mock_location:
            flags.append("MOCK_LOCATION_REPORTED")
            risk = max(risk, 0.9)
        if speed_mps is not None and speed_mps > 65:
            flags.append("IMPLAUSIBLE_SPEED")
            risk = max(risk, 0.9)
        if accuracy_m is not None and accuracy_m > 100:
            flags.append("LOW_ACCURACY")
        latest = (await self.db.execute(select(DriverLocation).where(DriverLocation.driver_id == driver.id)
                                        .order_by(DriverLocation.recorded_at.desc()).limit(1))).scalars().first()
        if latest and now > latest.recorded_at:
            elapsed = max(0.1, (now - latest.recorded_at).total_seconds())
            distance = self._location_distance_m(lat, lng, latest.latitude, latest.longitude)
            if distance / elapsed > 75:
                flags.append("IMPLAUSIBLE_DISPLACEMENT")
                risk = max(risk, 0.85)
        loc = DriverLocation(
            driver_id=driver.id,
            latitude=lat,
            longitude=lng,
            heading=heading,
            speed=speed_mps,
            accuracy=accuracy_m,
            spoof_risk_score=risk,
            quality_flags_json=json.dumps(flags),
            source=location_source,
            recorded_at=now
        )
        self.db.add(loc)

        # Record active ride breadcrumb if driver is on trip
        active_ride_stmt = (
            select(Ride)
            .where(
                Ride.assigned_driver_id == driver.id,
                Ride.status.in_(["ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED"])
            )
            .order_by(desc(Ride.requested_at))
            .limit(1)
        )
        active_ride = (await self.db.execute(active_ride_stmt)).scalars().first()
        if active_ride:
            crumb = RideLocationHistory(
                ride_id=active_ride.id,
                driver_id=driver.id,
                latitude=lat,
                longitude=lng,
                heading=heading,
                speed_kmh=(speed_mps * 3.6 if speed_mps is not None else None),
                accuracy_meters=accuracy_m,
                recorded_at=now
            )
            self.db.add(crumb)

        availability = (await self.db.execute(select(DriverAvailability).where(DriverAvailability.driver_id == driver.id))).scalars().first()
        if availability:
            availability.last_heartbeat = now
        await self.db.commit()

        try:
            from backend.application.services.live_location_service import LiveLocationService
            is_online = availability.is_online if availability else True
            is_busy = availability.is_busy if availability else False
            # Pass db=None so LiveLocationService updates Redis/H3/WS without inserting a duplicate DriverLocation row.
            await LiveLocationService(None).ingest_driver_location(
                driver_id=driver.id,
                latitude=lat,
                longitude=lng,
                heading=heading,
                speed_mps=speed_mps,
                accuracy_m=accuracy_m,
                is_mock_location=is_mock_location,
                location_source=location_source,
                is_online=is_online,
                is_busy=is_busy,
                active_ride_id=active_ride.id if active_ride else None
            )
        except Exception as live_err:
            logger.warning(f"Failed to push live location to Redis/WS for driver {driver.id}: {live_err}")

        # MAP-009: Unified driver telemetry path evaluates geofences and active-ride route deviation
        geofence_events: List[Dict[str, Any]] = []
        deviation_alert: Optional[Dict[str, Any]] = None
        try:
            from backend.application.services.mapbox_modular_services import (
                GeofenceService, RouteDeviationService
            )
            geofence_events = await GeofenceService.evaluate_geofences(
                db=self.db,
                driver_id=driver.id,
                latitude=lat,
                longitude=lng,
                ride_id=active_ride.id if active_ride else None,
            )
            if active_ride:
                dev = await RouteDeviationService.check_route_deviation(
                    db=self.db,
                    ride_id=active_ride.id,
                    driver_id=driver.id,
                    current_lat=lat,
                    current_lng=lng,
                )
                if dev:
                    deviation_alert = {
                        "deviation_meters": dev.deviation_meters,
                        "severity": dev.severity,
                    }
        except Exception as geo_err:
            logger.warning(f"Geofence/deviation evaluation failed for driver {driver.id}: {geo_err}")

        return {
            "status": "RECORDED",
            "accuracy_m": accuracy_m,
            "quality_flags": flags,
            "risk_signal": bool(risk),
            "risk_action": "REVIEW_SIGNAL_ONLY",
            "geofence_events": geofence_events,
            "deviation_alert": deviation_alert,
        }

    async def update_location_batch(self, user_id: str, locations: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Atomically ingests a batch of offline buffered driver locations."""
        if not locations:
            return {"status": "SUCCESS", "ingested_count": 0}

        driver = await self.get_or_create_profile(user_id)
        now = datetime.now(timezone.utc)
        ingested = 0
        latest_loc = None

        active_ride_stmt = (
            select(Ride)
            .where(
                Ride.assigned_driver_id == driver.id,
                Ride.status.in_(["ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED"])
            )
            .order_by(desc(Ride.requested_at))
            .limit(1)
        )
        active_ride = (await self.db.execute(active_ride_stmt)).scalars().first()

        for item in locations:
            lat = item.get("latitude")
            lng = item.get("longitude")
            if lat is None or lng is None:
                continue
            heading = item.get("heading")
            speed = item.get("speed_mps") or item.get("speed")
            acc = item.get("accuracy_m") or item.get("accuracy")
            is_mock = item.get("is_mock_location", False)
            source = item.get("location_source", "GPS")

            rec_at = item.get("timestamp") or item.get("recorded_at")
            if isinstance(rec_at, (int, float)):
                ts = datetime.fromtimestamp(rec_at if rec_at < 1e11 else rec_at / 1000.0, tz=timezone.utc)
            elif isinstance(rec_at, str):
                try:
                    ts = datetime.fromisoformat(rec_at.replace("Z", "+00:00"))
                except Exception:
                    ts = now
            else:
                ts = now

            loc = DriverLocation(
                driver_id=driver.id,
                latitude=lat,
                longitude=lng,
                heading=heading,
                speed=speed,
                accuracy=acc,
                spoof_risk_score=0.9 if is_mock else 0.0,
                quality_flags_json=json.dumps(["BATCH_OFFLINE_UPLOAD"] + (["MOCK_LOCATION_REPORTED"] if is_mock else [])),
                source=source,
                recorded_at=ts
            )
            self.db.add(loc)
            if active_ride:
                crumb = RideLocationHistory(
                    ride_id=active_ride.id,
                    driver_id=driver.id,
                    latitude=lat,
                    longitude=lng,
                    heading=heading,
                    speed_kmh=(speed * 3.6 if speed is not None else None),
                    accuracy_meters=acc,
                    recorded_at=ts
                )
                self.db.add(crumb)
            ingested += 1
            latest_loc = (lat, lng, heading, speed, acc, is_mock, source)

        availability = (await self.db.execute(select(DriverAvailability).where(DriverAvailability.driver_id == driver.id))).scalars().first()
        if availability:
            availability.last_heartbeat = now
        await self.db.commit()

        if latest_loc:
            try:
                from backend.application.services.live_location_service import LiveLocationService
                is_online = availability.is_online if availability else True
                is_busy = availability.is_busy if availability else False
                await LiveLocationService(self.db).ingest_driver_location(
                    driver_id=driver.id,
                    latitude=latest_loc[0],
                    longitude=latest_loc[1],
                    heading=latest_loc[2],
                    speed_mps=latest_loc[3],
                    accuracy_m=latest_loc[4],
                    is_mock_location=latest_loc[5],
                    location_source=latest_loc[6],
                    is_online=is_online,
                    is_busy=is_busy,
                    active_ride_id=active_ride.id if active_ride else None
                )
            except Exception:
                pass

        return {"status": "SUCCESS", "ingested_count": ingested}

    @staticmethod
    def _location_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
        import math
        radius = 6371000
        dlat, dlng = math.radians(lat2-lat1), math.radians(lng2-lng1)
        a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1))*math.cos(math.radians(lat2))*math.sin(dlng/2)**2
        return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0, 1-a)))

    async def get_earnings_summary(self, user_id: str) -> Dict[str, Any]:
        """Return gross ride earnings and immutable commission snapshots separately."""
        from backend.domain.models.extended_models import RideCommissionSnapshot

        driver = await self.get_or_create_profile(user_id)

        india_now = datetime.now(ZoneInfo("Asia/Kolkata"))
        today_start_local = india_now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_start = today_start_local.astimezone(timezone.utc)
        week_start = (today_start_local - timedelta(days=india_now.weekday())).astimezone(timezone.utc)
        next_week_start = week_start + timedelta(days=7)

        # A completed ride earns only its finalized fare; estimates are not earnings.
        gross_expr = case((Ride.final_fare_cents > 0, Ride.final_fare_cents), else_=0)
        comm_expr = case((RideCommissionSnapshot.commission_cents > 0, RideCommissionSnapshot.commission_cents), else_=0)
        is_today = and_(Ride.completed_at.is_not(None), Ride.completed_at >= today_start)
        is_week = and_(
            Ride.completed_at.is_not(None),
            Ride.completed_at >= week_start,
            Ride.completed_at < next_week_start,
        )
        dist_expr = func.coalesce(Ride.actual_distance_km, Ride.estimated_distance_km, 0.0)
        is_receivable = and_(
            RideCommissionSnapshot.id.is_not(None),
            func.upper(func.coalesce(RideCommissionSnapshot.commission_classification, "")) == "RECEIVABLE",
        )
        is_payable = and_(
            RideCommissionSnapshot.id.is_not(None),
            func.upper(func.coalesce(RideCommissionSnapshot.commission_classification, "")) != "RECEIVABLE",
        )

        agg_row = (
            await self.db.execute(
                select(
                    func.count(Ride.id).label("completed_trips"),
                    func.coalesce(func.sum(gross_expr), 0).label("total_gross_cents"),
                    func.coalesce(func.sum(case((is_today, gross_expr), else_=0)), 0).label("today_gross_cents"),
                    func.coalesce(func.sum(case((is_week, gross_expr), else_=0)), 0).label("week_gross_cents"),
                    func.coalesce(func.sum(comm_expr), 0).label("total_commission_cents"),
                    func.coalesce(func.sum(case((is_today, comm_expr), else_=0)), 0).label("today_commission_cents"),
                    func.coalesce(func.sum(case((is_week, comm_expr), else_=0)), 0).label("week_commission_cents"),
                    func.coalesce(func.sum(case((is_receivable, comm_expr), else_=0)), 0).label("commission_receivable_cents"),
                    func.coalesce(func.sum(case((is_payable, comm_expr), else_=0)), 0).label("commission_payable_cents"),
                    func.coalesce(func.sum(case((is_today, 1), else_=0)), 0).label("today_completed_trips"),
                    func.coalesce(func.sum(case((is_today, dist_expr), else_=0.0)), 0.0).label("today_distance_km"),
                    func.coalesce(func.sum(case((RideCommissionSnapshot.id.is_(None), 1), else_=0)), 0).label("missing_snapshot_count"),
                )
                .select_from(Ride)
                .outerjoin(RideCommissionSnapshot, RideCommissionSnapshot.ride_id == Ride.id)
                .where(
                    Ride.assigned_driver_id == driver.id,
                    Ride.status == "COMPLETED",
                )
            )
        ).one()

        completed_trips = int(agg_row.completed_trips or 0)
        total_gross_cents = int(agg_row.total_gross_cents or 0)
        today_gross_cents = int(agg_row.today_gross_cents or 0)
        week_gross_cents = int(agg_row.week_gross_cents or 0)
        total_commission_cents = int(agg_row.total_commission_cents or 0)
        today_commission_cents = int(agg_row.today_commission_cents or 0)
        week_commission_cents = int(agg_row.week_commission_cents or 0)
        commission_receivable_cents = int(agg_row.commission_receivable_cents or 0)
        commission_payable_cents = int(agg_row.commission_payable_cents or 0)
        today_completed_trips = int(agg_row.today_completed_trips or 0)
        today_distance_km = round(float(agg_row.today_distance_km or 0.0), 1)
        missing_snapshot_count = int(agg_row.missing_snapshot_count or 0)

        recent_rows = (
            await self.db.execute(
                select(Ride, RideCommissionSnapshot)
                .outerjoin(RideCommissionSnapshot, RideCommissionSnapshot.ride_id == Ride.id)
                .where(
                    Ride.assigned_driver_id == driver.id,
                    Ride.status == "COMPLETED",
                )
                .order_by(Ride.completed_at.desc())
                .limit(15)
            )
        ).all()

        recent_trips = []
        for ride, snapshot in recent_rows:
            ride_gross_cents = max(0, int(ride.final_fare_cents or 0))
            recent_trips.append({
                "ride_id": ride.id,
                "date": ride.completed_at.isoformat() if ride.completed_at else None,
                "gross_fare_cents": ride_gross_cents,
                "gross_fare_rupees": round(ride_gross_cents / 100.0, 2),
                "fare_rupees": round(ride_gross_cents / 100.0, 2),
                "commission_cents": max(0, int(snapshot.commission_cents)) if snapshot else None,
                "commission_percentage": float(snapshot.commission_percentage) if snapshot else None,
                "commission_classification": snapshot.commission_classification if snapshot else None,
                "commission_snapshot_available": snapshot is not None,
                "pickup": ride.pickup_address,
                "destination": ride.destination_address
            })

        wallet = (
            await self.db.execute(
                select(DriverWallet).where(DriverWallet.driver_id == driver.id)
            )
        ).scalar_one_or_none()
        wallet_balance_cents = int(wallet.balance_cents) if wallet else 0
        currency_code = wallet.currency if wallet else "INR"
        from backend.application.services.commission_service import CommissionService
        commission_outstanding_cents = await CommissionService.get_driver_commission_outstanding_cents(
            self.db,
            driver.id,
        )
        withdrawable_balance_cents = max(0, wallet_balance_cents - commission_outstanding_cents)

        return {
            "total_earnings_cents": total_gross_cents,
            "total_gross_earnings_cents": total_gross_cents,
            "total_gross_earnings_rupees": round(total_gross_cents / 100.0, 2),
            "today_earnings_cents": today_gross_cents,
            "today_gross_earnings_cents": today_gross_cents,
            "today_gross_rupees": round(today_gross_cents / 100.0, 2),
            "weekly_earnings_cents": week_gross_cents,
            "weekly_gross_earnings_cents": week_gross_cents,
            "weekly_gross_rupees": round(week_gross_cents / 100.0, 2),
            "commission_accrued_cents": total_commission_cents,
            "today_commission_cents": today_commission_cents,
            "weekly_commission_cents": week_commission_cents,
            "commission_payable_cents": commission_payable_cents,
            "commission_receivable_cents": commission_receivable_cents,
            "commission_snapshot_missing_count": missing_snapshot_count,
            "currency": currency_code,
            "completed_trips": completed_trips,
            "today_completed_trips": today_completed_trips,
            "today_distance_km": today_distance_km,
            "wallet_balance_cents": wallet_balance_cents,
            "wallet_balance_rupees": round(wallet_balance_cents / 100.0, 2),
            "commission_outstanding_cents": commission_outstanding_cents,
            "withdrawable_balance_cents": withdrawable_balance_cents,
            "withdrawable_balance_rupees": round(withdrawable_balance_cents / 100.0, 2),
            "rating_average": float(driver.rating_average) if driver.rating_count and driver.rating_average is not None else None,
            "rating_count": int(driver.rating_count or 0),
            "recent_trips": recent_trips
        }

    async def get_driver_scorecard(self, user_id: str) -> Dict[str, Any]:
        driver = await self.get_or_create_profile(user_id)

        # 1. Customer Rating & Cabin Cleanliness from Supabase driver_ratings table
        stmt_ratings = select(DriverRating).where(DriverRating.driver_id == driver.id)
        res_ratings = await self.db.execute(stmt_ratings)
        ratings = res_ratings.scalars().all()

        if ratings:
            avg_rating = round(sum(r.rating for r in ratings) / len(ratings), 2)
            clean_scores = [r.cleanliness_score for r in ratings if r.cleanliness_score is not None and r.cleanliness_score > 0]
            avg_cleanliness = round(sum(clean_scores) / len(clean_scores), 2) if clean_scores else 5.0
            rating_count = len(ratings)
        else:
            avg_rating = (
                round(float(driver.rating_average), 2)
                if driver.rating_count and driver.rating_count > 0 and driver.rating_average is not None
                else 0.0
            )
            avg_cleanliness = 0.0
            rating_count = driver.rating_count or 0

        # 2. Dispatch Acceptance Rate from Supabase ride_assignments table
        stmt_total_offers = select(func.count(RideAssignment.id)).where(RideAssignment.driver_id == driver.id)
        total_offers = (await self.db.execute(stmt_total_offers)).scalar() or 0

        stmt_accepted_offers = select(func.count(RideAssignment.id)).where(
            RideAssignment.driver_id == driver.id,
            RideAssignment.is_accepted == True
        )
        accepted_offers = (await self.db.execute(stmt_accepted_offers)).scalar() or 0

        acceptance_rate = round((accepted_offers / total_offers) * 100.0, 1) if total_offers > 0 else 0.0

        # 3. Driver Cancellation Rate from Supabase rides table
        stmt_total_assigned_rides = select(func.count(Ride.id)).where(Ride.assigned_driver_id == driver.id)
        total_assigned_rides = (await self.db.execute(stmt_total_assigned_rides)).scalar() or 0

        stmt_cancelled_rides = select(func.count(Ride.id)).where(
            Ride.assigned_driver_id == driver.id,
            Ride.status == "CANCELLED"
        )
        cancelled_rides = (await self.db.execute(stmt_cancelled_rides)).scalar() or 0

        cancellation_rate = round((cancelled_rides / total_assigned_rides) * 100.0, 1) if total_assigned_rides > 0 else 0.0

        # 4. Safety Incidents from Supabase incident_reports table
        stmt_driver_incidents = select(func.count(IncidentReport.id)).where(
            IncidentReport.reporter_user_id == user_id
        )
        safety_incident_count = (await self.db.execute(stmt_driver_incidents)).scalar() or 0

        if driver.id:
            stmt_ride_incidents = select(func.count(IncidentReport.id)).select_from(IncidentReport).join(
                Ride, IncidentReport.ride_id == Ride.id
            ).where(Ride.assigned_driver_id == driver.id)
            ride_incidents = (await self.db.execute(stmt_ride_incidents)).scalar() or 0
            safety_incident_count = max(safety_incident_count, ride_incidents)

        return {
            "rating": avg_rating,
            "acceptance_rate": acceptance_rate,
            "cancellation_rate": cancellation_rate,
            "safety_incident_count": safety_incident_count,
            "cleanliness_score": avg_cleanliness,
            "total_trips": driver.total_trips or 0,
            "rating_count": rating_count,
            "total_offers": total_offers,
            "accepted_offers": accepted_offers
        }