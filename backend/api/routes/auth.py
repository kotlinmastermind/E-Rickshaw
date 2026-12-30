from typing import Optional
import json
from sqlalchemy import update
from sqlalchemy import select
from backend.domain.models import User, CustomerProfile, Session, AdminInvitation, AuditLog, AdminRole, AdminUserRole
from fastapi import APIRouter, Body, Depends, Header, Request, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from backend.infrastructure.database.session import get_db
from backend.infrastructure.cache.redis_client import redis_client
from backend.application.services.auth_service import AuthService
from backend.application.services.user_governance_service import UserGovernanceService
from backend.api.deps import get_current_user
from backend.infrastructure.security.rate_limiter import (
    auth_rate_limiter,
    otp_rate_limiter,
    session_revocation_rate_limiter,
    enforce_phone_rate_limit,
    extract_client_ip,
    OTP_PHONE_REQUEST_LIMIT,
    OTP_PHONE_VERIFY_LIMIT,
)
from backend.api.schemas.auth import (
    OtpRequestPayload,
    OtpVerifyPayload,
    TokenRefreshPayload,
    PasswordRegisterPayload,
    PasswordLoginPayload,
    AdminMfaEnablePayload,
    OAuthPayload,
    PasskeyLoginPayload,
    MfaChallengeVerifyPayload,
    RecoveryRequestPayload,
    PasswordResetPayload,
    PasswordResetWithOtpPayload,
    EmailVerifyPayload,
    CustomerSignupPayload,
    DriverSignupPayload,
    UnifiedLoginPayload,
    UserDto,
    AuthResponse
)
from backend.infrastructure.security.crypto import (
    decode_jwt_token,
    verify_password_async,
    hash_password_async,
    validate_password_strength,
    hash_secret,
)
router = APIRouter(prefix="/auth", tags=["Authentication"])

class ChangePasswordPayload(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=12)



class AvatarUpdatePayload(BaseModel):
    avatar_url: str = Field(..., min_length=1)



class CustomerKycUpdatePayload(BaseModel):
    # Profile completion intentionally accepts no government-ID or phone-number fields.
    # OTP-verified phone ownership is authoritative; identity verification is a separate workflow.
    full_name: str = Field(..., min_length=2)
    email: Optional[str] = None

@router.post("/kyc/customer")
@router.put("/kyc/customer")
async def update_customer_kyc(
    payload: CustomerKycUpdatePayload,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # KYC/profile completion is allowed only for the authenticated customer.
    # The submitted phone number is legacy client data and must never select an account.
    if (current_user.role or "").strip().lower() != "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the authenticated customer can update this profile."
        )

    current_user.full_name = payload.full_name.strip()
    if payload.email and payload.email.strip():
        current_user.email = payload.email.strip().lower()

    # Phone ownership is established by the verified OTP session, not this payload.
    # Profile completion must not promote an account to phone/KYC-verified status.
    prof_res = await db.execute(
        select(CustomerProfile).where(CustomerProfile.user_id == current_user.id)
    )
    profile = prof_res.scalar_one_or_none()
    if not profile:
        profile = CustomerProfile(user_id=current_user.id)
        db.add(profile)

    await db.commit()
    return {
        "message": "Customer profile saved. Government identity has not been submitted or verified.",
        "id": current_user.id,
        "phone_number": current_user.phone_number,
        "full_name": current_user.full_name,
        "email": current_user.email,
        "role": current_user.role,
        "is_verified": current_user.is_verified,
        "mfa_enabled": current_user.mfa_enabled
    }

@router.put("/avatar")
@router.post("/avatar")
async def update_user_avatar(
    payload: AvatarUpdatePayload,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    try:
        clean_url = payload.avatar_url.strip()
        await db.execute(
            update(User)
            .where(User.id == current_user.id)
            .values(avatar_url=clean_url)
        )
        await db.commit()
        return {
            "message": "Profile photo updated successfully.",
            "avatar_url": clean_url
        }
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Avatar DB update failed: {str(exc)}"
        )


@router.post("/otp/request", dependencies=[Depends(otp_rate_limiter)])
@router.post("/otp/send", dependencies=[Depends(otp_rate_limiter)])
async def request_otp(
    payload: OtpRequestPayload,
    db: AsyncSession = Depends(get_db),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Dispatches a 6-digit OTP verification passcode to the user's mobile via Twilio Verify Service."""
    await enforce_phone_rate_limit(
        payload.phone_number,
        scope="otp_request_phone",
        max_requests=OTP_PHONE_REQUEST_LIMIT,
        window_seconds=300,
        fail_closed=True,
    )
    service = AuthService(db)
    return await service.request_otp(
        payload.phone_number,
        idempotency_key=idempotency_key,
        app_hash=payload.app_hash,
    )

@router.post("/otp/verify", dependencies=[Depends(auth_rate_limiter)])
async def verify_otp(payload: OtpVerifyPayload, request: Request, db: AsyncSession = Depends(get_db)):
    """Verifies the 6-digit OTP via Twilio Verify Service and establishes authenticated JWT session."""
    await enforce_phone_rate_limit(
        payload.phone_number,
        scope="otp_verify_phone",
        max_requests=OTP_PHONE_VERIFY_LIMIT,
        window_seconds=60,
        fail_closed=True,
    )
    service = AuthService(db)
    ip = extract_client_ip(request)
    ua = request.headers.get("user-agent")
    return await service.verify_otp(
        phone_number=payload.phone_number,
        otp_code=payload.otp_code,
        role=payload.role or "customer",
        full_name=payload.full_name,
        ip_address=ip,
        user_agent=ua
    )

# 1. Sign in & Register with Email and Password
@router.post("/password/register", dependencies=[Depends(auth_rate_limiter)])
async def register_password(payload: PasswordRegisterPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.register_with_password(
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        phone_number=payload.phone_number,
        role=payload.role,
        ip_address=ip,
        user_agent=ua
    )

@router.post("/password/login", dependencies=[Depends(auth_rate_limiter)])
async def login_password(payload: PasswordLoginPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.login_with_password(
        email=payload.email,
        password=payload.password,
        ip_address=ip,
        user_agent=ua
    )

class AdminInvitationAcceptPayload(BaseModel):
    invitation_token: str = Field(..., min_length=30, max_length=256)
    new_password: str = Field(..., min_length=12, max_length=256)


@router.post("/admin/invitations/accept", dependencies=[Depends(auth_rate_limiter)])
async def accept_admin_invitation(payload: AdminInvitationAcceptPayload, db: AsyncSession = Depends(get_db)):
    """Redeem a single-use administrator invitation and set the invitee's password."""
    from datetime import datetime, timezone
    from backend.infrastructure.security.crypto import validate_password_strength
    try:
        validate_password_strength(payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    invitation = (await db.execute(select(AdminInvitation).where(AdminInvitation.token_hash == hash_secret(payload.invitation_token)).with_for_update())).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    expires_at = invitation.expires_at if invitation else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not invitation or invitation.accepted_at is not None or expires_at <= now:
        raise HTTPException(status_code=400, detail="Administrator invitation is invalid, expired, or already used.")
    user = await db.get(User, invitation.user_id)
    if not user or user.role != "admin" or user.is_active or user.password_hash:
        raise HTTPException(status_code=409, detail="Administrator invitation is no longer valid for this account.")
    reviewer_role = (await db.execute(
        select(AdminRole.id)
        .join(AdminUserRole, AdminUserRole.role_id == AdminRole.id)
        .where(AdminUserRole.user_id == user.id, AdminRole.name == "KYC Reviewer", AdminRole.is_superuser.is_(False))
        .limit(1)
    )).scalar_one_or_none()
    if not reviewer_role:
        raise HTTPException(status_code=409, detail="KYC Reviewer role assignment changed; request a new administrator invitation.")
    user.password_hash = await hash_password_async(payload.new_password)
    user.is_active = True
    invitation.accepted_at = now
    db.add(AuditLog(actor_id=user.id, actor_role="admin", action="ADMIN_INVITATION_ACCEPTED", target_resource="admin_invitations", target_id=invitation.id, status="SUCCESS", metadata_json=json.dumps({"credential_set": True, "mfa_required_next": True})))
    await db.commit()
    return {"status": "INVITATION_ACCEPTED", "email": user.email, "message": "Password set. Sign in at the Admin login and complete mandatory authenticator MFA enrollment before accessing the console."}


@router.post("/admin/password/login", dependencies=[Depends(auth_rate_limiter)])
async def admin_password_login(payload: PasswordLoginPayload, request: Request, db: AsyncSession = Depends(get_db)):
    return await UserGovernanceService(db).login_with_password(
        email=payload.email,
        password=payload.password,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        require_admin=True,
    )

@router.post("/admin/mfa/setup", dependencies=[Depends(auth_rate_limiter)])
async def admin_mfa_setup(payload: PasswordLoginPayload, db: AsyncSession = Depends(get_db)):
    return await UserGovernanceService(db).setup_admin_mfa_by_password(payload.email, payload.password)

@router.post("/admin/mfa/enable", dependencies=[Depends(auth_rate_limiter)])
async def admin_mfa_enable(payload: AdminMfaEnablePayload, request: Request, db: AsyncSession = Depends(get_db)):
    return await UserGovernanceService(db).enable_admin_mfa_with_setup_token(
        setup_token=payload.setup_token,
        code=payload.code,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

# Supported OAuth Sign-In (Apple SSO; Google Sign-In removed per FCM-only policy)
@router.post("/oauth/apple", dependencies=[Depends(auth_rate_limiter)])
async def oauth_apple(payload: OAuthPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.oauth_login_or_register(
        provider="apple",
        identity_token=payload.token,
        email=payload.email,
        full_name=payload.full_name,
        phone_number=payload.phone_number,
        role=payload.role,
        ip_address=ip,
        user_agent=ua
    )

# 4. Passkey Sign-In (SECURITY CONTAINMENT: Fail-Closed)
@router.get("/passkey/login-challenge", dependencies=[Depends(auth_rate_limiter)])
async def passkey_login_challenge(db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    return await service.create_passkey_challenge()

@router.post("/passkey/login-verify", dependencies=[Depends(auth_rate_limiter)])
async def passkey_login_verify(payload: PasskeyLoginPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    cid = (payload.credential_id or payload.credentialId or "").strip()
    sig = (payload.signature or "").strip()
    if not cid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Credential ID is required.")
    if not sig:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Assertion signature is required.")
    return await service.verify_passkey_login(
        credential_id=cid,
        signature=sig,
        ip_address=ip,
        user_agent=ua
    )

# 6. Multi-Factor Authentication Challenge Verify
@router.post("/mfa/challenge-verify", dependencies=[Depends(auth_rate_limiter)])
async def mfa_challenge_verify(payload: MfaChallengeVerifyPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    token = payload.mfa_token or payload.challenge_token or ""
    code = payload.code or payload.totp_code or ""
    return await service.verify_mfa_login_challenge(
        mfa_token=token,
        code=code,
        ip_address=ip,
        user_agent=ua
    )

# 12. Verified Email Address
@router.post("/email/send-verification", dependencies=[Depends(auth_rate_limiter)])
async def send_email_verification(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    return await service.send_email_verification(current_user.id)

@router.post("/email/verify", dependencies=[Depends(auth_rate_limiter)])
async def verify_email(payload: EmailVerifyPayload, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    return await service.verify_email_code(current_user.id, payload.code)

# 24. Account Recovery Workflow
@router.post("/recovery/request", dependencies=[Depends(auth_rate_limiter)])
async def recovery_request(payload: RecoveryRequestPayload, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    identifier = payload.identifier or payload.email or ""
    return await service.request_account_recovery(identifier)

@router.post("/recovery/reset-password", dependencies=[Depends(auth_rate_limiter)])
async def recovery_reset_password(payload: PasswordResetPayload, db: AsyncSession = Depends(get_db)):
    service = UserGovernanceService(db)
    recovery_code = payload.recovery_code or payload.recovery_token or ""
    user_id = payload.user_id or "uid"
    return await service.reset_password_with_token(
        user_id=user_id,
        recovery_code=recovery_code,
        new_password=payload.new_password
    )


@router.post("/password/reset-with-otp", dependencies=[Depends(auth_rate_limiter)])
async def reset_password_with_otp(
    payload: PasswordResetWithOtpPayload,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    await enforce_phone_rate_limit(
        payload.phone_number,
        scope="otp_verify_phone",
        max_requests=OTP_PHONE_VERIFY_LIMIT,
        window_seconds=60,
        fail_closed=True,
    )
    service = AuthService(db)
    ip = extract_client_ip(request)
    ua = request.headers.get("user-agent")
    return await service.reset_password_with_otp(
        phone_number=payload.phone_number,
        otp_code=payload.otp_code,
        new_password=payload.new_password,
        ip_address=ip,
        user_agent=ua,
    )


@router.post("/change-password", dependencies=[Depends(auth_rate_limiter)])
@router.put("/change-password", dependencies=[Depends(auth_rate_limiter)])
async def change_password_authenticated(
    payload: ChangePasswordPayload,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    if not current_user.password_hash or not await verify_password_async(payload.current_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect."
        )

    try:
        validate_password_strength(payload.new_password)
    except ValueError as err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(err)
        )

    current_user.password_hash = await hash_password_async(payload.new_password)

    current_session_id = None
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        try:
            decoded = decode_jwt_token(auth_header.split(" ", 1)[1])
            current_session_id = decoded.get("session_id")
        except Exception:
            current_session_id = None

    other_sessions_stmt = select(Session.id).where(
        Session.user_id == current_user.id,
        Session.is_revoked == False,
    )
    if current_session_id:
        other_sessions_stmt = other_sessions_stmt.where(Session.id != current_session_id)
    other_session_ids = list((await db.execute(other_sessions_stmt)).scalars().all())
    if other_session_ids:
        await db.execute(
            update(Session)
            .where(Session.id.in_(other_session_ids))
            .values(is_revoked=True)
        )

    await db.commit()

    for sid in other_session_ids:
        try:
            await redis_client.set(f"revoked_session:{sid}", "true", ex=86400 * 7)
        except Exception:
            pass

    return {"message": "Password updated successfully."}

@router.post("/token/refresh", dependencies=[Depends(auth_rate_limiter)])
async def refresh_token(payload: TokenRefreshPayload, db: AsyncSession = Depends(get_db)):
    """Rotates refresh tokens and provides a newly signed short-lived access token."""
    service = AuthService(db)
    return await service.refresh_token_rotation(payload.refresh_token)

@router.get("/me")
async def get_me(current_user: User = Depends(get_current_user)):
    return {
        "id": current_user.id,
        "phone_number": current_user.phone_number,
        "email": current_user.email,
        "username": current_user.username,
        "full_name": current_user.full_name,
        "role": current_user.role,
        "avatar_url": current_user.avatar_url,
        "email_verified": current_user.email_verified,
        "mfa_enabled": current_user.mfa_enabled,
        "biometric_enabled": current_user.biometric_enabled,
        "has_pin": current_user.app_lock_pin_hash is not None,
        "has_passkey": current_user.passkey_credential_id is not None,
        "is_active": current_user.is_active,
        "is_verified": current_user.is_verified
    }

@router.post("/signup/customer", dependencies=[Depends(auth_rate_limiter)])
async def customer_signup(payload: CustomerSignupPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = AuthService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.register_customer_account(
        phone_number=payload.phone_number,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        username=payload.username,
        ip_address=ip,
        user_agent=ua
    )

@router.post("/signup/driver", dependencies=[Depends(auth_rate_limiter)])
async def driver_signup(payload: DriverSignupPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = AuthService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.register_driver_account(
        phone_number=payload.phone_number,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        username=payload.username,
        license_number=payload.license_number,
        vehicle_type=payload.vehicle_type,
        state_code=payload.state_code,
        state_name=payload.state_name,
        city_name=payload.city_name,
        locality_name=payload.locality_name,
        postal_code=payload.postal_code,
        home_latitude=payload.home_latitude,
        home_longitude=payload.home_longitude,
        ip_address=ip,
        user_agent=ua
    )

@router.post("/login", dependencies=[Depends(auth_rate_limiter)])
@router.post("/login/unified", dependencies=[Depends(auth_rate_limiter)])
async def unified_login(payload: UnifiedLoginPayload, request: Request, db: AsyncSession = Depends(get_db)):
    service = AuthService(db)
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return await service.unified_login_authentication(
        login_type=payload.login_type,
        identifier=payload.identifier,
        password=payload.password,
        ip_address=ip,
        user_agent=ua
    )

class LogoutPayload(BaseModel):
    fcm_token: Optional[str] = Field(None, max_length=512)


@router.post("/logout", dependencies=[Depends(session_revocation_rate_limiter)])
async def logout(
    request: Request,
    payload: Optional[LogoutPayload] = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Revoke the authenticated session and deactivate an optional device push token."""
    session_id = getattr(request.state, "session_id", None)
    if not session_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="An active authenticated session is required.",
        )
    try:
        await AuthService(db).revoke_session(session_id)
    except Exception:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session revocation is temporarily unavailable. Please retry.",
            headers={"Retry-After": "5", "Cache-Control": "no-store"},
        ) from None

    if payload and payload.fcm_token:
        from backend.application.services.notification_service import NotificationService
        await NotificationService(db).deactivate_token(current_user.id, payload.fcm_token)
    return {"message": "Session terminated successfully."}

@router.post("/logout-all", dependencies=[Depends(session_revocation_rate_limiter)])
async def logout_all(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Terminates all active sessions and deactivates push device tokens across all devices for the current user."""
    service = AuthService(db)
    await service.revoke_all_user_sessions(current_user.id)
    from backend.application.services.notification_service import NotificationService
    await NotificationService(db).deactivate_user_tokens(current_user.id)
    return {"message": "All active sessions revoked across all devices."}
