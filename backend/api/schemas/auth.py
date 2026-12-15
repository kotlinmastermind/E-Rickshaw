from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field

class TokenRefreshPayload(BaseModel):
    """Payload to exchange active refresh token for a fresh access token."""
    refresh_token: str = Field(..., description="Cryptographically signed refresh token")

class PasswordRegisterPayload(BaseModel):
    """Payload to register a new user with email and secure password."""
    email: str = Field(..., json_schema_extra={"example": "guest@erickshaw.in"})
    password: str = Field(..., min_length=12, description="Password must contain at least 12 characters.")
    full_name: str = Field(..., min_length=2)
    phone_number: str = Field(..., min_length=10)
    role: str = Field(default="customer")

class OtpRequestPayload(BaseModel):
    """Payload to request Twilio SMS OTP."""
    phone_number: str = Field(..., description="Mobile number in E.164 or 10-digit format", json_schema_extra={"example": "+919876543210"})
    role: Optional[str] = Field(default="customer", description="customer or driver")
    app_hash: Optional[str] = Field(
        default=None,
        min_length=11,
        max_length=11,
        pattern=r"^[A-Za-z0-9+/]{11}$",
        description="Google SMS Retriever app hash",
    )

class OtpVerifyPayload(BaseModel):
    """Payload to verify Twilio SMS OTP and authenticate/login user."""
    phone_number: str = Field(..., description="Mobile number in E.164 or 10-digit format", json_schema_extra={"example": "+919876543210"})
    otp_code: str = Field(..., min_length=4, max_length=8, description="6-digit OTP passcode received via SMS")
    role: Optional[str] = Field(default="customer", description="customer or driver")
    full_name: Optional[str] = Field(default=None, description="Optional full name for new user registration")

class PasswordLoginPayload(BaseModel):
    """Payload for password-based authentication."""
    email: str = Field(..., json_schema_extra={"example": "guest@erickshaw.in"})
    password: str = Field(...)

class AdminMfaEnablePayload(BaseModel):
    """Payload to verify MFA TOTP token for admin accounts."""
    setup_token: str = Field(..., min_length=20)
    code: str = Field(..., min_length=6, max_length=6, pattern="^[0-9]{6}$")

class OAuthPayload(BaseModel):
    """Payload for supported Single Sign-On providers (Apple)."""
    provider: Optional[str] = "apple"
    identity_token: Optional[str] = None
    id_token: Optional[str] = None
    apple_user_id: Optional[str] = None
    email: Optional[str] = None
    full_name: Optional[str] = None
    phone_number: Optional[str] = None
    role: str = "customer"

    @property
    def token(self) -> Optional[str]:
        return self.identity_token or self.id_token

class PasskeyLoginPayload(BaseModel):
    credential_id: Optional[str] = None
    credentialId: Optional[str] = None
    signature: Optional[str] = None
    email: Optional[str] = None

class MfaChallengeVerifyPayload(BaseModel):
    mfa_token: Optional[str] = None
    challenge_token: Optional[str] = None
    code: Optional[str] = None
    totp_code: Optional[str] = None

class RecoveryRequestPayload(BaseModel):
    identifier: Optional[str] = None
    email: Optional[str] = None

class PasswordResetPayload(BaseModel):
    user_id: Optional[str] = None
    recovery_code: Optional[str] = None
    recovery_token: Optional[str] = None
    new_password: str = Field(..., min_length=12, description="New password must contain at least 12 characters.")


class PasswordResetWithOtpPayload(BaseModel):
    """Payload to reset an account password using a Twilio-verified SMS OTP."""
    phone_number: str = Field(..., description="Mobile number in E.164 or 10-digit format", json_schema_extra={"example": "+919876543210"})
    otp_code: str = Field(..., min_length=4, max_length=8, description="OTP passcode received via SMS")
    new_password: str = Field(..., min_length=12, description="New password must contain at least 12 characters.")

class EmailVerifyPayload(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)

class CustomerSignupPayload(BaseModel):
    phone_number: Optional[str] = Field(default=None)
    email: Optional[str] = Field(default=None)
    full_name: str = Field(default="Valued Customer")
    password: str = Field(..., min_length=12, description="Password must contain at least 12 characters.")
    username: Optional[str] = Field(default=None)

class DriverSignupPayload(BaseModel):
    phone_number: str = Field(..., min_length=10, description="OTP-verifiable mobile number.")
    email: Optional[str] = Field(default=None)
    full_name: str = Field(..., min_length=2, max_length=128)
    password: str = Field(..., min_length=12, description="Password must contain at least 12 characters.")
    username: Optional[str] = Field(default=None)
    license_number: str = Field(..., min_length=6, max_length=50, description="Actual driving licence number.")
    vehicle_type: str = Field(..., min_length=1, description="ID or code of an existing active vehicle category.")
    state_code: Optional[str] = Field(default=None, max_length=8)
    state_name: Optional[str] = Field(default=None, max_length=80)
    city_name: Optional[str] = Field(default=None, max_length=128)
    locality_name: Optional[str] = Field(default=None, max_length=120)
    postal_code: Optional[str] = Field(default=None, max_length=10)
    home_latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    home_longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)

class UnifiedLoginPayload(BaseModel):
    login_type: str = Field(default="PASSWORD")
    identifier: str = Field(..., min_length=3)
    password: Optional[str] = None

class UserDto(BaseModel):
    """Standardized user representation across all endpoints."""
    id: str
    phone_number: str
    email: Optional[str] = None
    full_name: Optional[str] = None
    role: str
    is_active: bool = True
    tier: Optional[str] = "STANDARD"

class AuthResponse(BaseModel):
    """Standardized authentication response envelope."""
    access_token: str
    token_type: str = "bearer"
    expires_in_minutes: int
    user: UserDto
    requires_profile_completion: bool = False
