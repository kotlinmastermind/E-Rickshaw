import re
import hmac
import json
import uuid
import logging
import hashlib
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_
from fastapi import HTTPException, status
from backend.domain.models import (
    User, CustomerProfile, DriverProfile, DriverAvailability, Session, Vehicle, VehicleCategory,
    DriverVehicleAssignment, Wallet, UserPreferences
)
from backend.infrastructure.security.crypto import (
    generate_secure_otp, hash_secret, create_jwt_token, verify_otp_constant_time,
    hash_password_async, verify_password_async, validate_password_strength, DUMMY_PASSWORD_HASH
)
from backend.infrastructure.cache.redis_client import redis_client
from backend.integrations.sms.provider import get_sms_provider, normalize_e164_phone
from backend.core.config import settings
from backend.core.session_policy import MOBILE_SESSION_LIFETIME

logger = logging.getLogger("auth_service")

class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _create_user_session(
        self,
        user: User,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> tuple[str, str]:
        session_id = str(uuid.uuid4())
        access_token = create_jwt_token(user_id=user.id, role=user.role, session_id=session_id, token_type="access")
        refresh_token = create_jwt_token(
            user_id=user.id,
            role=user.role,
            session_id=session_id,
            token_type="refresh",
            expires_delta=MOBILE_SESSION_LIFETIME,
        )
        session = Session(
            id=session_id,
            user_id=user.id,
            token_hash=hash_secret(refresh_token),
            ip_address=ip_address,
            user_agent=user_agent,
            is_revoked=False,
            expires_at=datetime.now(timezone.utc) + MOBILE_SESSION_LIFETIME,
        )
        self.db.add(session)
        return access_token, refresh_token

    async def request_otp(
        self,
        phone_number: str,
        idempotency_key: Optional[str] = None,
        app_hash: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Dispatches telecom SMS verification passcode via Twilio Verify Service.
        Includes Redis cooldown and optional idempotency caching to prevent SMS flooding.
        """
        norm_phone = normalize_e164_phone(phone_number)
        if not norm_phone or len(norm_phone) < 10:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A valid mobile phone number is required (e.g., +919876543210)."
            )

        idem_clean = (idempotency_key or "").strip()[:128]
        idem_key = f"otp:idem:{norm_phone}:{idem_clean}" if idem_clean else None
        if idem_key:
            try:
                cached_resp = await redis_client.get_json(idem_key)
                if isinstance(cached_resp, dict):
                    return cached_resp
            except Exception:
                pass

        # Reserve the resend window atomically before contacting Twilio. A separate
        # EXISTS followed by SET allows concurrent workers to send duplicate SMS.
        cooldown_seconds = settings.OTP_RESEND_COOLDOWN_SECONDS
        cooldown_key = f"otp_cooldown:{hashlib.sha256(norm_phone.encode('utf-8')).hexdigest()}"
        try:
            reserved = await redis_client.set_nx_strict(
                cooldown_key,
                "1",
                ex=cooldown_seconds,
            )
        except Exception as redis_error:
            logger.warning("OTP cooldown reservation unavailable; refusing to send verification SMS.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Verification service is temporarily unavailable. Please try again shortly.",
            ) from redis_error

        if not reserved:
            try:
                raw_ttl = await redis_client.ttl(cooldown_key)
                remaining_ttl = max(1, int(raw_ttl))
            except Exception:
                remaining_ttl = max(1, cooldown_seconds)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {remaining_ttl} seconds before requesting another OTP.",
                headers={"Retry-After": str(remaining_ttl)},
            )

        sms_provider = get_sms_provider()
        try:
            if app_hash is not None:
                await sms_provider.send_verification_otp(norm_phone, app_hash=app_hash)
            else:
                await sms_provider.send_verification_otp(norm_phone)
        except Exception as provider_error:
            # Release only when the provider definitively rejected the request. A timeout,
            # connection reset, or 5xx can happen after Twilio accepted the SMS; retaining
            # the reservation prevents a retry from charging/sending a duplicate message.
            definitive_rejection = (
                isinstance(provider_error, HTTPException)
                and provider_error.status_code in {
                    status.HTTP_400_BAD_REQUEST,
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                }
            )
            if definitive_rejection:
                try:
                    await redis_client.delete_strict(cooldown_key)
                except Exception:
                    logger.warning("Unable to release OTP cooldown after definitive provider rejection; TTL will expire naturally.")
            else:
                logger.warning("OTP send outcome is ambiguous; retaining cooldown to prevent duplicate SMS.")
            raise

        phone_masked = f"{norm_phone[-4:].rjust(len(norm_phone), '*')}"
        response_payload = {
            "message": f"Verification passcode dispatched to {phone_masked} via Twilio.",
            "phone_masked": phone_masked,
            "resend_cooldown_seconds": cooldown_seconds,
        }
        if idem_key:
            try:
                await redis_client.set_json(idem_key, response_payload, ex=max(cooldown_seconds, 300))
            except Exception:
                logger.warning("Failed to cache OTP idempotency response in Redis.")
        return response_payload

    async def verify_otp(
        self,
        phone_number: str,
        otp_code: str,
        role: str = "customer",
        full_name: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Verifies SMS OTP via Twilio Verify Service and authenticates user session.
        Auto-registers new users seamlessly if account doesn't exist yet.
        STRICT FAIL-CLOSED: All previous bypasses (e.g. 123456) have been permanently deleted.
        """
        norm_phone = normalize_e164_phone(phone_number)
        clean_code = (otp_code or "").strip()

        if not norm_phone or not clean_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Mobile phone number and OTP code are required."
            )

        target_role = (role or "customer").lower().strip()
        if target_role in ("admin", "superadmin", "super administrator"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator accounts cannot be self-registered via OTP."
            )
        if target_role not in ("customer", "driver"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported account type for OTP sign-in.",
            )

        from backend.infrastructure.security.lockout import (
            check_account_lockout,
            record_failed_login,
            reset_account_lockout,
        )
        await check_account_lockout(norm_phone, db=self.db)

        # 1. Twilio Verify API check (NO BYPASS)
        sms_provider = get_sms_provider()
        is_valid = await sms_provider.verify_otp(norm_phone, clean_code)
        if not is_valid:
            await record_failed_login(norm_phone, db=self.db)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired OTP passcode. Please check the code and try again."
            )

        # 2. Database lookup (exact E.164 match to prevent cross-country-code collision)
        stmt = select(User).where(User.phone_number == norm_phone)
        res = await self.db.execute(stmt)
        user = res.scalars().first()

        is_new_user = False
        requires_driver_onboarding = False

        if not user:
            if target_role == "driver":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Driver accounts must complete the driver registration form before OTP sign-in."
                )
            # Customer OTP registration remains supported.
            is_new_user = True
            default_name = (full_name or "").strip()
            if not default_name:
                default_name = "Valued Customer" if target_role == "customer" else "Driver Partner"

            user = User(
                id=str(uuid.uuid4()),
                phone_number=norm_phone,
                email=None,
                full_name=default_name,
                role=target_role,
                is_active=True,
                is_verified=True,
                password_hash=await hash_password_async(f"OtpUserPass_{uuid.uuid4().hex[:12]}")
            )
            self.db.add(user)
            await self.db.flush()
        else:
            if not user.is_active:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated. Please contact support.")
            existing_role = (user.role or "").lower().strip()
            if existing_role in ("admin", "superadmin", "super administrator"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Administrator accounts cannot sign in via OTP. Use administrator password and MFA sign-in."
                )
            if existing_role != target_role:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This mobile number is registered for a different account type. Use the matching app.",
                )
            # A successful Twilio Verify check is authoritative for the phone number.
            user.is_verified = True
            # If user provided their full name and previous full name was placeholder, update it
            if full_name and full_name.strip() and user.full_name in ("Valued Customer", "Driver Partner", None, ""):
                user.full_name = full_name.strip()

        if target_role == "driver":
            driver_profile_res = await self.db.execute(
                select(DriverProfile).where(DriverProfile.user_id == user.id)
            )
            driver_profile = driver_profile_res.scalar_one_or_none()
            requires_driver_onboarding = bool(
                driver_profile
                and (driver_profile.onboarding_step or "").strip().upper() == "DOCUMENTS_PENDING"
            )

        # Clear lockout tier upon successful verification
        try:
            await reset_account_lockout(norm_phone, db=self.db)
        except Exception:
            pass

        # 3. Create active session and issue access + refresh tokens
        access_token, refresh_token = await self._create_user_session(user, ip_address, user_agent)
        await self.db.commit()

        return {
            "message": f"Welcome back, {user.full_name}!" if not is_new_user else f"Welcome to Vaisentra Mobility, {user.full_name}!",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "is_new_user": is_new_user,
            "requires_driver_onboarding": requires_driver_onboarding,
            "user": {
                "id": user.id,
                "phone_number": user.phone_number,
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role
            }
        }

    async def refresh_token_rotation(self, refresh_token_str: str) -> Dict[str, Any]:
        """Validates refresh token, rotates tokens atomically in PostgreSQL, and invalidates session family if compromised.

        Concurrency & Replay Safety (Finding C-P5-01 Remediation):
        - PostgreSQL is the sole authoritative state machine for token rotation.
        - Uses atomic Compare-And-Swap (CAS) conditional updates.
        - Supports a configurable grace period (default 10s) to distinguish benign concurrent races
          (e.g., dual API triggers or network retries) from malicious replay attacks.
        - Within the grace period, duplicate requests receive HTTP 409 Conflict without revoking
          the session family or invalidating the winner's new credentials.
        - Outside the grace period, token reuse revokes the complete session family in DB and Redis.
        """
        from backend.infrastructure.security.crypto import decode_jwt_token, hash_secret, create_jwt_token
        from backend.infrastructure.cache.redis_client import redis_client

        try:
            payload = decode_jwt_token(refresh_token_str)
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid, expired, or tampered refresh token."
            )

        if payload.get("token_type") != "refresh":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provided token is not a refresh token."
            )

        user_id = payload.get("sub")
        session_id = payload.get("session_id")
        if not user_id or not session_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token claims.")

        # Redis fast-path revocation check (resilient to Redis errors)
        try:
            if await redis_client.exists(f"revoked_session:{session_id}") or await redis_client.exists(f"revoked_user:{user_id}"):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has been revoked.")
        except HTTPException:
            raise
        except Exception as redis_err:
            logger.warning(f"Redis check failed during token rotation: {redis_err}")

        # Database is authoritative: query session
        stmt = select(Session).where(Session.id == session_id)
        res = await self.db.execute(stmt)
        session = res.scalar_one_or_none()
        if not session:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session is no longer valid.")

        if session.is_revoked:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has been revoked.")

        now_utc = datetime.now(timezone.utc)
        sess_exp = session.expires_at
        if sess_exp and sess_exp.tzinfo is None:
            sess_exp = sess_exp.replace(tzinfo=timezone.utc)

        if sess_exp and sess_exp <= now_utc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has expired.")

        user_stmt = select(User).where(User.id == user_id, User.is_active == True)
        user_res = await self.db.execute(user_stmt)
        user = user_res.scalar_one_or_none()
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account is deactivated.")

        # Enforce one fixed 60-day absolute lifetime for mobile sessions.
        # A still-valid session issued under the previous 24-hour policy is
        # upgraded on its next successful refresh. Administrator console
        # sessions retain their separately managed policy.
        user_role = (user.role or "").strip().lower()
        if user_role not in {"admin", "superadmin", "super administrator"}:
            session_created_at = session.created_at
            if session_created_at and session_created_at.tzinfo is None:
                session_created_at = session_created_at.replace(tzinfo=timezone.utc)
            if session_created_at:
                mobile_session_deadline = session_created_at + MOBILE_SESSION_LIFETIME
                # Apply the absolute 60-day boundary even if a persisted row
                # carries an older shorter expiry or an accidentally longer one.
                sess_exp = mobile_session_deadline
                if sess_exp <= now_utc:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="The 60-day mobile session has expired. Please sign in again.",
                    )

        incoming_token_hash = hash_secret(refresh_token_str)
        grace_period_seconds = getattr(settings, "REFRESH_TOKEN_GRACE_PERIOD_SECONDS", 10)
        grace_period = timedelta(seconds=grace_period_seconds)

        # Helper to check if a session rotation occurred within the concurrency grace period
        def is_within_grace_period(target_session: Session) -> bool:
            if not target_session or not target_session.rotated_at:
                return False
            rot_time = target_session.rotated_at
            if rot_time.tzinfo is None:
                rot_time = rot_time.replace(tzinfo=timezone.utc)
            return (now_utc - rot_time) <= grace_period

        # Check if the incoming token matches the current active token (constant-time, no legacy prefix bypass)
        is_current_token = bool(
            session.token_hash
            and hmac.compare_digest(session.token_hash, incoming_token_hash)
        )

        if not is_current_token:
            # Token does not match current active token.
            # Determine if this is a benign concurrent duplicate within the grace window,
            # or a malicious replay of an old token.
            is_previous_token = bool(
                session.previous_token_hash
                and hmac.compare_digest(session.previous_token_hash, incoming_token_hash)
            )
            if is_previous_token and is_within_grace_period(session):
                # Scenario B: Duplicate request presenting the recently rotated token within the grace period.
                # Must NOT revoke the session. Must NOT invalidate newly issued credentials.
                logger.info(
                    f"Concurrency grace window hit for session {session_id}. "
                    f"Token recently rotated at {session.rotated_at}. Returning non-destructive 409."
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Refresh token was recently rotated. Concurrency grace period active; use the credentials from the winning request."
                )

            # Scenario C: Stale-token replay after grace period, or invalid token.
            # Atomically revoke entire session family in DB and Redis.
            session.is_revoked = True
            await self.db.commit()
            try:
                await redis_client.set(f"revoked_session:{session_id}", "true", ex=86400 * 7)
            except Exception as redis_err:
                logger.warning(f"Redis session revocation recording failed: {redis_err}")
            logger.warning(
                f"Security Alert: Refresh token reuse/replay detected for session {session_id}, user {user_id}. "
                f"Previous token match: {is_previous_token}. "
                f"Rotated at: {session.rotated_at}. Session revoked."
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token reuse detected. Session has been revoked for security."
            )

        # Incoming token is the current active token. Proceed with atomic conditional rotation.
        # Keep the original absolute mobile-session deadline. Rotating a refresh
        # token must not silently extend a 60-day login into an indefinite session.
        remaining_session_lifetime = sess_exp - now_utc if sess_exp else timedelta(0)
        if remaining_session_lifetime <= timedelta(0):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has expired.")
        new_access_token = create_jwt_token(user_id=user.id, role=user.role, session_id=session.id, token_type="access")
        new_refresh_token = create_jwt_token(
            user_id=user.id,
            role=user.role,
            session_id=session.id,
            token_type="refresh",
            expires_delta=remaining_session_lifetime,
        )
        new_token_hash = hash_secret(new_refresh_token)
        new_expires_at = sess_exp

        # Atomic conditional update (Compare-And-Swap) in PostgreSQL
        # Guarantees that if two concurrent requests attempt to rotate with the same token,
        # exactly one can update the rowcount.
        update_stmt = (
            update(Session)
            .where(
                Session.id == session_id,
                Session.token_hash == session.token_hash,
                Session.is_revoked == False
            )
            .values(
                previous_token_hash=incoming_token_hash,
                token_hash=new_token_hash,
                rotated_at=now_utc,
                expires_at=new_expires_at
            )
        )
        update_res = await self.db.execute(update_stmt)
        if update_res.rowcount != 1:
            await self.db.rollback()
            # Concurrency race lost: inspect current DB state
            check_stmt = select(Session).where(Session.id == session_id)
            latest_session = (await self.db.execute(check_stmt)).scalar_one_or_none()

            if latest_session and latest_session.previous_token_hash == incoming_token_hash and is_within_grace_period(latest_session):
                # The losing request in a near-simultaneous race!
                logger.info(
                    f"Concurrent CAS race lost for session {session_id}. "
                    f"Winner rotated token at {latest_session.rotated_at}. Returning non-destructive 409."
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Refresh token was recently rotated. Concurrency grace period active; use the credentials from the winning request."
                )

            # Not within grace period: confirmed replay or revoked session
            if latest_session and latest_session.token_hash != incoming_token_hash:
                latest_session.is_revoked = True
                await self.db.commit()
                try:
                    await redis_client.set(f"revoked_session:{session_id}", "true", ex=86400 * 7)
                except Exception:
                    pass
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token reuse detected. Session has been revoked for security."
                )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session is no longer valid or has been revoked."
            )

        # Commit transaction to PostgreSQL authority
        try:
            await self.db.commit()
        except Exception as commit_err:
            await self.db.rollback()
            logger.error(f"Failed to commit rotated refresh token to database: {commit_err}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to persist rotated session credentials."
            )

        return {
            "access_token": new_access_token,
            "refresh_token": new_refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        }

    async def revoke_session(self, session_id: str):
        from backend.infrastructure.cache.redis_client import redis_client
        stmt = update(Session).where(Session.id == session_id).values(is_revoked=True)
        await self.db.execute(stmt)
        await self.db.commit()
        # Revoke immediately in distributed cache (7 day TTL matching max refresh lifetime)
        await redis_client.set(f"revoked_session:{session_id}", "true", ex=86400 * 7)

    async def revoke_all_user_sessions(self, user_id: str):
        from backend.infrastructure.cache.redis_client import redis_client
        stmt = update(Session).where(Session.user_id == user_id).values(is_revoked=True)
        await self.db.execute(stmt)
        await self.db.commit()
        # Blacklist user in distributed cache
        await redis_client.set(f"revoked_user:{user_id}", "true", ex=86400 * 7)

    async def register_customer_account(
        self, phone_number: Optional[str] = None, email: Optional[str] = None, full_name: str = "Valued Customer",
        password: str = "", username: Optional[str] = None,
        ip_address: Optional[str] = None, user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        phone_raw = (phone_number or "").strip()
        email_raw = (email or "").strip().lower()
        
        if not phone_raw and not email_raw:
            raise HTTPException(status_code=400, detail="Either mobile phone number or email address is required.")
        try:
            validate_password_strength(password)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))

        # Normalize phone via canonical E.164 normalizer
        if phone_raw and any(ch.isalpha() for ch in phone_raw):
            raise HTTPException(status_code=400, detail="A valid mobile phone number is required.")
        phone = normalize_e164_phone(phone_raw) if phone_raw else ""
        if phone_raw and (not phone or not re.match(r"^\+[1-9]\d{7,14}$", phone)):
            raise HTTPException(status_code=400, detail="A valid mobile phone number is required.")
        if not phone:
            phone = f"+00{uuid.uuid4().int % 10000000000:010d}"
        phone_digits = "".join(filter(str.isdigit, phone))

        # Normalize email
        if email_raw and "@" in email_raw:
            email_clean = email_raw
        else:
            clean_digits = phone_digits[-10:] if len(phone_digits) >= 10 else "guest"
            email_clean = f"{clean_digits}@erickshaw.in"

        # Normalize username
        username_clean = (username or "").strip().lower()
        if not username_clean or len(username_clean) < 3:
            username_clean = email_clean.split("@")[0] if "@" in email_clean else f"cust_{phone[-4:]}"

        # Check existing uniqueness
        stmt_check = select(User).where(
            or_(User.phone_number == phone, User.email == email_clean, User.username == username_clean)
        )
        res_check = await self.db.execute(stmt_check)
        existing = res_check.scalars().first()
        if existing:
            if existing.phone_number == phone:
                raise HTTPException(status_code=409, detail="A user with this mobile phone number already exists.")
            if existing.email == email_clean:
                raise HTTPException(status_code=409, detail="A user with this email address already exists.")
            if existing.username == username_clean:
                raise HTTPException(status_code=409, detail="This username is already taken. Please choose another.")

        # Create user
        user = User(
            phone_number=phone,
            email=email_clean,
            username=username_clean,
            full_name=full_name,
            password_hash=await hash_password_async(password),
            role="customer",
            is_active=True,
            is_verified=False,
            email_verified=False
        )
        self.db.add(user)
        await self.db.flush()

        profile = CustomerProfile(user_id=user.id)
        self.db.add(profile)

        wallet = Wallet(user_id=user.id, balance_cents=0)
        self.db.add(wallet)

        pref = UserPreferences(user_id=user.id)
        self.db.add(pref)

        # Session token with single-use refresh token binding
        session_id = str(uuid.uuid4())
        access_token = create_jwt_token(user_id=user.id, role=user.role, session_id=session_id, token_type="access")
        refresh_token = create_jwt_token(
            user_id=user.id,
            role=user.role,
            session_id=session_id,
            token_type="refresh",
            expires_delta=MOBILE_SESSION_LIFETIME,
        )
        token_hash = hash_secret(refresh_token)
        session = Session(
            id=session_id,
            user_id=user.id,
            token_hash=token_hash,
            ip_address=ip_address,
            user_agent=user_agent,
            is_revoked=False,
            expires_at=datetime.now(timezone.utc) + MOBILE_SESSION_LIFETIME
        )
        self.db.add(session)
        await self.db.commit()

        return {
            "message": "Customer registered successfully.",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "user": {
                "id": user.id,
                "phone_number": user.phone_number,
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role
            }
        }

    async def register_driver_account(
        self,
        phone_number: str,
        full_name: str,
        password: str,
        license_number: str,
        vehicle_type: str,
        email: Optional[str] = None,
        username: Optional[str] = None,
        state_code: Optional[str] = None,
        state_name: Optional[str] = None,
        city_name: Optional[str] = None,
        locality_name: Optional[str] = None,
        postal_code: Optional[str] = None,
        home_latitude: Optional[float] = None,
        home_longitude: Optional[float] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        from backend.api.routes.admin import INDIA_ADMIN_REGIONS
        from backend.application.services.service_area_service import ServiceAreaService

        phone_raw = (phone_number or "").strip()
        email_raw = (email or "").strip().lower()
        name_clean = (full_name or "").strip()
        license_clean = (license_number or "").strip().upper()
        category_input = (vehicle_type or "").strip()
        clean_state_code = (state_code or "").strip().upper() or None
        clean_state_name = (state_name or "").strip() or None
        clean_city_name = (city_name or "").strip() or None
        clean_locality_name = (locality_name or "").strip() or None
        clean_postal_code = (postal_code or "").strip() or None

        if clean_state_code:
            if clean_state_code not in INDIA_ADMIN_REGIONS:
                raise HTTPException(status_code=422, detail="state_code must be a valid Indian state or union territory code.")
            if not clean_state_name:
                clean_state_name = INDIA_ADMIN_REGIONS[clean_state_code][0]
        if clean_postal_code and not re.fullmatch(r"\d{6}", clean_postal_code):
            raise HTTPException(status_code=422, detail="Enter a valid 6-digit Indian PIN code.")
        if (home_latitude is None) != (home_longitude is None):
            raise HTTPException(status_code=422, detail="Provide both home_latitude and home_longitude, or neither.")
        if home_latitude is not None and home_longitude is not None:
            if not ServiceAreaService.is_within_india(home_latitude, home_longitude):
                raise HTTPException(status_code=422, detail="Driver registration coordinates must lie inside India.")

        phone = normalize_e164_phone(phone_raw)
        if not phone or not re.fullmatch(r"\+91[6-9]\d{9}", phone):
            raise HTTPException(status_code=400, detail="A valid 10-digit Indian mobile number is required.")
        phone_digits = phone[3:]
        if len(name_clean) < 2:
            raise HTTPException(status_code=400, detail="Enter the driver's full legal name.")
        if not license_clean or len(license_clean) < 6:
            raise HTTPException(status_code=400, detail="A valid driving licence number is required.")
        if email_raw and "@" not in email_raw:
            raise HTTPException(status_code=400, detail="Enter a valid email address or leave it blank.")
        if not category_input:
            raise HTTPException(status_code=400, detail="Select an active vehicle category.")

        try:
            validate_password_strength(password)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))

        email_clean = email_raw or None
        username_clean = (username or "").strip().lower()
        if not username_clean or len(username_clean) < 3:
            username_clean = f"driver_{phone_digits}"

        conditions = [User.phone_number == phone, User.username == username_clean]
        if email_clean:
            conditions.append(User.email == email_clean)
        existing = (await self.db.execute(select(User).where(or_(*conditions)))).scalars().first()
        if existing:
            if existing.phone_number == phone:
                raise HTTPException(status_code=409, detail="A user with this mobile phone number already exists.")
            if email_clean and existing.email == email_clean:
                raise HTTPException(status_code=409, detail="A user with this email address already exists.")
            raise HTTPException(status_code=409, detail="This username is already taken. Please choose another.")

        duplicate_license = (await self.db.execute(
            select(DriverProfile).where(DriverProfile.license_number == license_clean)
        )).scalar_one_or_none()
        if duplicate_license:
            raise HTTPException(status_code=409, detail="This driving licence number is already registered.")

        category = (await self.db.execute(
            select(VehicleCategory).where(
                VehicleCategory.is_active == True,
                or_(VehicleCategory.code == category_input.upper(), VehicleCategory.id == category_input)
            )
        )).scalars().first()
        if not category:
            raise HTTPException(status_code=422, detail="Selected vehicle category is unavailable. Refresh categories and try again.")

        user = User(
            phone_number=phone,
            email=email_clean,
            username=username_clean,
            full_name=name_clean,
            password_hash=await hash_password_async(password),
            role="driver",
            is_active=True,
            is_verified=False,
            email_verified=False
        )
        self.db.add(user)
        await self.db.flush()

        driver_prof = DriverProfile(
            user_id=user.id,
            license_number=license_clean,
            approval_status="PENDING",
            onboarding_step="DOCUMENTS_PENDING",
            profile_completeness_percentage=0,
            preferred_vehicle_categories=category.code,
            preferred_operating_zones=clean_city_name or clean_state_name or "",
            state_code=clean_state_code,
            state_name=clean_state_name,
            city_name=clean_city_name,
            locality_name=clean_locality_name,
            postal_code=clean_postal_code,
            home_latitude=home_latitude,
            home_longitude=home_longitude,
        )
        self.db.add(driver_prof)
        await self.db.flush()

        self.db.add(DriverAvailability(driver_id=driver_prof.id, is_online=False, is_busy=False))

        from backend.application.services.notification_service import NotificationService
        location_parts = [p for p in [clean_locality_name, clean_city_name, clean_state_name] if p]
        location_summary = ", ".join(location_parts) or "India (location details pending)"
        await NotificationService(self.db).notify_admins_of_driver_location_event(
            event_type="DRIVER_REGISTRATION_SUBMITTED",
            title=f"New driver registration ({clean_state_name or 'India'})",
            body=(
                f"{name_clean} registered as {category.code} driver from {location_summary}"
                + (f" [{clean_postal_code}]" if clean_postal_code else "")
                + ". Approval required before service-area activation."
            ),
            data={
                "admin_tab": "drivers",
                "driver_profile_id": driver_prof.id,
                "user_id": user.id,
                "approval_status": driver_prof.approval_status,
                "vehicle_category_code": category.code,
                "state_code": clean_state_code,
                "state_name": clean_state_name,
                "city_name": clean_city_name,
                "locality_name": clean_locality_name,
                "postal_code": clean_postal_code,
                "home_latitude": home_latitude,
                "home_longitude": home_longitude,
            },
            dedupe_key=f"driver-reg:{driver_prof.id}",
        )

        await self.db.commit()

        return {
            "message": "Driver registration submitted. Upload the required documents; vehicle onboarding, area review, and activation are completed through admin approval.",
            "phone_verification_required": True,
            "user": {
                "id": user.id,
                "phone_number": user.phone_number,
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role
            },
            "driver_profile_id": driver_prof.id,
            "approval_status": driver_prof.approval_status,
            "service_locality": {
                "state_code": clean_state_code,
                "state_name": clean_state_name,
                "city_name": clean_city_name,
                "locality_name": clean_locality_name,
                "postal_code": clean_postal_code,
            },
            "vehicle": None,
            "requested_vehicle_category": {
                "id": category.id,
                "code": category.code,
                "name": category.name
            }
        }

    async def unified_login_authentication(
        self, login_type: str, identifier: str, password: Optional[str] = None,
        ip_address: Optional[str] = None, user_agent: Optional[str] = None
    ) -> Dict[str, Any]:
        ident = identifier.strip()
        ident_lower = ident.lower()
        is_phone_like = "@" not in ident and not any(ch.isalpha() for ch in ident)
        phone_norm = normalize_e164_phone(ident) if is_phone_like else ""

        conditions = [
            User.email == ident_lower,
            User.username == ident_lower,
            User.phone_number == ident,
        ]
        if phone_norm:
            conditions.append(User.phone_number == phone_norm)

        stmt = select(User).where(or_(*conditions))
        res = await self.db.execute(stmt)
        user = res.scalars().first()

        # Progressive Account Lockout Check
        from backend.infrastructure.security.lockout import (
            check_account_lockout,
            record_failed_login,
            reset_account_lockout
        )
        await check_account_lockout(identifier, db=self.db)

        if not user:
            # Constant-time dummy verification to defeat account enumeration timing attacks
            await verify_password_async(password or "dummy", DUMMY_PASSWORD_HASH)
            await record_failed_login(identifier, db=self.db)
            raise HTTPException(status_code=401, detail="Invalid mobile number, email, or password.")

        if not user.is_active:
            raise HTTPException(status_code=403, detail="Account is deactivated. Please contact support.")

        mode = login_type.strip().upper()
        if mode == "OTP":
            if not password:
                raise HTTPException(status_code=400, detail="OTP passcode is required for OTP login.")
            return await self.verify_otp(
                phone_number=user.phone_number if not is_phone_like else (phone_norm or ident),
                otp_code=password,
                role=user.role if user else "customer",
                ip_address=ip_address,
                user_agent=user_agent
            )
        elif mode != "PASSWORD":
            raise HTTPException(
                status_code=400,
                detail="Unsupported login type. Supported types: OTP, PASSWORD."
            )
        if (user.role or "").strip().lower() == "driver" and not user.is_verified:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Verify your mobile number with OTP before signing in with your password.",
                headers={"X-Error-Code": "DRIVER_PHONE_NOT_VERIFIED"},
            )
        if not password:
            raise HTTPException(status_code=400, detail="Password is required for password login.")
        if not user.password_hash or not await verify_password_async(password, user.password_hash):
            await record_failed_login(identifier, db=self.db)
            raise HTTPException(status_code=401, detail="Invalid password.")

        # Successful authentication: clear failure counters and lockout tier
        await reset_account_lockout(identifier, db=self.db)

        # Session token with single-use refresh token binding
        access_token, refresh_token = await self._create_user_session(user, ip_address, user_agent)
        await self.db.commit()

        return {
            "message": f"Welcome back, {user.full_name}!",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "user": {
                "id": user.id,
                "phone_number": user.phone_number,
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role
            }
        }

    async def reset_password_with_otp(
        self,
        phone_number: str,
        otp_code: str,
        new_password: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resets password via Twilio-verified OTP, revokes existing sessions, and issues fresh tokens."""
        norm_phone = normalize_e164_phone(phone_number)
        clean_code = (otp_code or "").strip()
        if not norm_phone or not clean_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Mobile phone number and OTP code are required.",
            )

        try:
            validate_password_strength(new_password)
        except ValueError as err:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err))

        from backend.infrastructure.security.lockout import (
            check_account_lockout,
            record_failed_login,
            reset_account_lockout,
        )
        await check_account_lockout(norm_phone, db=self.db)

        sms_provider = get_sms_provider()
        is_valid = await sms_provider.verify_otp(norm_phone, clean_code)
        if not is_valid:
            await record_failed_login(norm_phone, db=self.db)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired OTP passcode. Please check the code and try again.",
            )

        user = (await self.db.execute(select(User).where(User.phone_number == norm_phone))).scalars().first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No account found for this mobile phone number.",
            )
        if not user.is_active:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated. Please contact support.")
        if (user.role or "").lower().strip() in ("admin", "superadmin", "super administrator"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator passwords cannot be reset via OTP.",
            )

        await reset_account_lockout(norm_phone, db=self.db)

        user.password_hash = await hash_password_async(new_password)
        user.is_verified = True

        existing_session_ids = list(
            (
                await self.db.execute(
                    select(Session.id).where(Session.user_id == user.id, Session.is_revoked == False)
                )
            ).scalars().all()
        )
        if existing_session_ids:
            await self.db.execute(
                update(Session)
                .where(Session.id.in_(existing_session_ids))
                .values(is_revoked=True)
            )

        access_token, refresh_token = await self._create_user_session(user, ip_address, user_agent)
        await self.db.commit()

        for sid in existing_session_ids:
            try:
                await redis_client.set(f"revoked_session:{sid}", "true", ex=86400 * 7)
            except Exception:
                pass

        return {
            "message": "Password reset successfully.",
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "user": {
                "id": user.id,
                "phone_number": user.phone_number,
                "email": user.email,
                "username": user.username,
                "full_name": user.full_name,
                "role": user.role,
            },
        }

