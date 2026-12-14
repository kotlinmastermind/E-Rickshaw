import uuid
import secrets
from datetime import datetime, timezone
from typing import Optional, List
from sqlalchemy import (
    String, Integer, Float, Boolean, DateTime, ForeignKey, Text, Index, UniqueConstraint, CheckConstraint, text, event
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, relationship as orm_relationship
from backend.infrastructure.database.session import Base

def generate_uuid() -> str:
    return str(uuid.uuid4())

def generate_referral_code() -> str:
    return "VIP-" + secrets.token_hex(4).upper()

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    phone_number: Mapped[str] = mapped_column(String(20), unique=True, index=True, nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), unique=True, index=True, nullable=True)
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    avatar_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_secret: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    app_lock_pin_hash: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    biometric_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    passkey_credential_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    passkey_public_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    full_name: Mapped[str] = mapped_column(String(128), default="Distinguished Guest")
    role: Mapped[str] = mapped_column(String(20), default="customer")  # customer, driver, admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    customer_profile: Mapped[Optional["CustomerProfile"]] = relationship(back_populates="user", uselist=False)
    driver_profile: Mapped[Optional["DriverProfile"]] = relationship(back_populates="user", uselist=False)
    device_tokens: Mapped[List["DeviceToken"]] = relationship(back_populates="user")
    sessions: Mapped[List["Session"]] = relationship(back_populates="user")
    notifications: Mapped[List["Notification"]] = relationship(back_populates="user")
    wallet: Mapped[Optional["Wallet"]] = relationship(back_populates="user", uselist=False)
    emergency_contacts: Mapped[List["EmergencyContact"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class CustomerProfile(Base):
    __tablename__ = "customer_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), unique=True, nullable=False)
    preferred_payment_method: Mapped[str] = mapped_column(String(20), default="UPI")  # UPI, CASH, WALLET
    emergency_contact_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    rating_average: Mapped[float] = mapped_column(Float, default=5.0)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    referral_code: Mapped[Optional[str]] = mapped_column(String(32), unique=True, index=True, nullable=True, default=generate_referral_code)
    referred_by_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    tier: Mapped[str] = mapped_column(String(32), default="ROYAL_SOVEREIGN")
    temperature_celsius: Mapped[float] = mapped_column(Float, default=21.0)
    quiet_ride: Mapped[bool] = mapped_column(Boolean, default=True)
    preferred_music: Mapped[str] = mapped_column(String(64), default="Classical Symphony")
    preferred_water: Mapped[str] = mapped_column(String(64), default="Sparkling Mineral")
    luggage_assistance: Mapped[bool] = mapped_column(Boolean, default=True)

    # Part 7 Loyalty, Tier, Streak & Celebration Attributes (Features 158, 160, 161, 167, 168, 170)
    loyalty_points_balance: Mapped[int] = mapped_column(Integer, default=0)
    lifetime_points_earned: Mapped[int] = mapped_column(Integer, default=0)
    membership_tier: Mapped[str] = mapped_column(String(32), default="SILVER")  # SILVER, GOLD, PLATINUM, BLACK_SOVEREIGN
    membership_tier_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    membership_renewal_reminder_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    ride_streak_count: Mapped[int] = mapped_column(Integer, default=0)
    last_ride_streak_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    birthday_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD
    anniversary_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD
    offer_notification_frequency: Mapped[str] = mapped_column(String(32), default="WEEKLY")  # DAILY, WEEKLY, EXCLUSIVE_ONLY, MUTED

    # Part 3 Bespoke Preferences & Accessibility (Features 56-74)
    no_phone_call_ride: Mapped[bool] = mapped_column(Boolean, default=False)
    preferred_driver_language: Mapped[str] = mapped_column(String(32), default="English")
    female_driver_preferred: Mapped[bool] = mapped_column(Boolean, default=False)
    vehicle_color_preference: Mapped[str] = mapped_column(String(32), default="Obsidian Black")
    premium_amenities: Mapped[str] = mapped_column(String(255), default="Evian Sparkling Water, Braided Fast-Charging Kit")
    electric_vehicle_preferred: Mapped[bool] = mapped_column(Boolean, default=False)
    low_emission_filter: Mapped[bool] = mapped_column(Boolean, default=False)
    wheelchair_access_required: Mapped[bool] = mapped_column(Boolean, default=False)
    step_free_pickup_required: Mapped[bool] = mapped_column(Boolean, default=False)
    assistance_animal_present: Mapped[bool] = mapped_column(Boolean, default=False)
    extra_legroom_required: Mapped[bool] = mapped_column(Boolean, default=False)
    pet_friendly_preferred: Mapped[bool] = mapped_column(Boolean, default=False)
    accessibility_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    user: Mapped["User"] = relationship(back_populates="customer_profile")
    rides: Mapped[List["Ride"]] = relationship(back_populates="customer")
    favorites: Mapped[List["FavoriteLocation"]] = relationship(back_populates="customer")


class DriverProfile(Base):
    __tablename__ = "driver_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), unique=True, nullable=False)
    license_number: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    approval_status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING, APPROVED, REJECTED, SUSPENDED
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rating_average: Mapped[Optional[float]] = mapped_column(Float, nullable=True, default=None)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    total_trips: Mapped[int] = mapped_column(Integer, default=0)
    
    wallet: Mapped[Optional["DriverWallet"]] = relationship("DriverWallet", back_populates="driver", uselist=False, cascade="all, delete-orphan", lazy="selectin")

    @property
    def wallet_balance_cents(self) -> int:
        if self.wallet:
            return self.wallet.balance_cents
        return 0

    @wallet_balance_cents.setter
    def wallet_balance_cents(self, val: int):
        if self.wallet:
            self.wallet.balance_cents = int(val)

    def __init__(self, **kwargs):
        wb = kwargs.pop("wallet_balance_cents", None)
        super().__init__(**kwargs)
        if wb is not None:
            if not self.wallet:
                self.wallet = DriverWallet(
                    driver_id=self.id or "",
                    balance_cents=int(wb),
                    currency="INR"
                )
            else:
                self.wallet.balance_cents = int(wb)
    
    # Part 6 Security Credentials (Features 131, 141)
    security_badge_id: Mapped[str] = mapped_column(String(32), default="")
    background_check_status: Mapped[str] = mapped_column(String(32), default="PENDING")
    background_check_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    academy_certified: Mapped[bool] = mapped_column(Boolean, default=False)
    academy_level: Mapped[str] = mapped_column(String(64), default="Training not completed")

    # Part 9 Driver Onboarding, Identity & Preferences (Features 201, 202, 214, 215, 216, 218, 219, 221, 222, 223, 224)
    onboarding_step: Mapped[str] = mapped_column(String(32), default="DOCUMENTS_PENDING")  # IDENTITY_SUBMITTED, DOCUMENTS_PENDING, BACKGROUND_CHECK, TRAINING_COMPLETED, INSPECTION_PENDING, APPROVED, ACTIVE
    profile_completeness_percentage: Mapped[int] = mapped_column(Integer, default=0)
    identity_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    identity_reverification_due: Mapped[bool] = mapped_column(Boolean, default=False)
    last_identity_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    preferred_operating_zones: Mapped[str] = mapped_column(String(255), default="")
    preferred_vehicle_categories: Mapped[str] = mapped_column(String(255), default="")
    languages_spoken: Mapped[str] = mapped_column(String(128), default="")
    service_etiquette_level: Mapped[str] = mapped_column(String(64), default="")
    cabin_music_preference: Mapped[str] = mapped_column(String(64), default="")
    cabin_temp_celsius: Mapped[int] = mapped_column(Integer, default=21)
    emergency_contact_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    emergency_contact_phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    emergency_contact_relationship: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    account_deletion_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    account_deletion_requested_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    policy_acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Pan-India registration locality (independent of active operational service areas)
    state_code: Mapped[Optional[str]] = mapped_column(String(8), nullable=True, index=True)
    state_name: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    city_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    locality_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    postal_code: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    home_latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    home_longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    user: Mapped["User"] = relationship(back_populates="driver_profile")
    documents: Mapped[List["DriverDocument"]] = relationship(back_populates="driver")
    vehicle_assignments: Mapped[List["DriverVehicleAssignment"]] = relationship(back_populates="driver")
    availability: Mapped[Optional["DriverAvailability"]] = relationship(back_populates="driver", uselist=False)
    locations: Mapped[List["DriverLocation"]] = relationship(back_populates="driver")
    assigned_rides: Mapped[List["Ride"]] = relationship(back_populates="driver")
    targets: Mapped[List["DriverDailyTarget"]] = relationship(back_populates="driver")
    payout_requests: Mapped[List["DriverPayoutRequest"]] = relationship(back_populates="driver")


class DriverDocument(Base):
    __tablename__ = "driver_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    document_type: Mapped[str] = mapped_column(String(40), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_hash_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expiry_reminder_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    image_quality_score: Mapped[float] = mapped_column(Float, default=1.0)
    quality_assessment_notes: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    resubmission_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship(back_populates="documents")


class DriverSafetyVerification(Base):
    """Append-only evidence trail for manual driver safety verification."""
    __tablename__ = "driver_safety_verifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id", ondelete="CASCADE"), nullable=False, index=True)
    verification_type: Mapped[str] = mapped_column(String(24), nullable=False)  # IDENTITY, BACKGROUND
    verification_method: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING_REVIEW")
    evidence_document_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_documents.id", ondelete="RESTRICT"), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    issuing_authority: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    evidence_issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint("verification_type IN ('IDENTITY', 'BACKGROUND')", name="ck_driver_safety_verification_type"),
        CheckConstraint("status IN ('PENDING_REVIEW', 'VERIFIED', 'REJECTED', 'REVOKED')", name="ck_driver_safety_verification_status"),
        Index(
            "uq_driver_safety_verification_current_type",
            "driver_id", "verification_type", unique=True,
            postgresql_where=text("is_current = true"),
            sqlite_where=text("is_current = 1"),
        ),
        Index("ix_driver_safety_verification_driver_status", "driver_id", "status", "is_current"),
    )


class VehicleCategory(Base):
    __tablename__ = "vehicle_categories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    icon_url: Mapped[str] = mapped_column(String(512), default="")
    capacity: Mapped[int] = mapped_column(Integer, default=4)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=1)

    # Part 3 Vehicle Specs, Accessibility & Gallery (Features 51, 52, 53, 55, 68, 69, 72)
    photos_gallery_json: Mapped[str] = mapped_column(Text, default="[]")
    legroom_inches: Mapped[float] = mapped_column(Float, default=40.0)
    quietness_db: Mapped[float] = mapped_column(Float, default=54.0)
    luggage_large_capacity: Mapped[int] = mapped_column(Integer, default=2)
    luggage_small_capacity: Mapped[int] = mapped_column(Integer, default=2)
    has_wifi: Mapped[bool] = mapped_column(Boolean, default=True)
    has_massage_seats: Mapped[bool] = mapped_column(Boolean, default=False)
    has_champagne_cooler: Mapped[bool] = mapped_column(Boolean, default=False)
    has_reclining_seats: Mapped[bool] = mapped_column(Boolean, default=True)
    is_electric: Mapped[bool] = mapped_column(Boolean, default=False)
    emissions_g_per_km: Mapped[float] = mapped_column(Float, default=115.0)
    wheelchair_accessible: Mapped[bool] = mapped_column(Boolean, default=False)
    step_free_height_cm: Mapped[float] = mapped_column(Float, default=38.0)
    pet_friendly: Mapped[bool] = mapped_column(Boolean, default=True)
    child_seat_available: Mapped[bool] = mapped_column(Boolean, default=True)
    available_colors_json: Mapped[str] = mapped_column(String(255), default='["Obsidian Black", "Pearl White", "Royal Navy Blue"]')
    available_amenities_json: Mapped[str] = mapped_column(String(512), default='["Evian Sparkling Water", "Braided Fast-Charging Kit", "Financial Times", "Cashmere Blanket", "Amber Wood Diffuser"]')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    vehicles: Mapped[List["Vehicle"]] = relationship(back_populates="category")
    fare_rules: Mapped[List["FareRule"]] = relationship(back_populates="category")


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False, index=True)
    make: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    license_plate: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    color: Mapped[str] = mapped_column(String(32), default="Obsidian Black")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Part 6 Commercial Registration & Compliance Credentials (Feature 132)
    rc_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default=None)
    permit_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default=None)
    puc_expiry_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    fitness_expiry_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    insurance_policy_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    category: Mapped["VehicleCategory"] = relationship(back_populates="vehicles")
    driver_assignments: Mapped[List["DriverVehicleAssignment"]] = relationship(back_populates="vehicle")


class DriverVehicleAssignment(Base):
    __tablename__ = "driver_vehicle_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    vehicle_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicles.id"), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    unassigned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    driver: Mapped["DriverProfile"] = relationship(back_populates="vehicle_assignments")
    vehicle: Mapped["Vehicle"] = relationship(back_populates="driver_assignments")


class DriverAvailability(Base):
    __tablename__ = "driver_availability"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), unique=True, nullable=False)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False)
    is_busy: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_accept_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_accept_max_distance_km: Mapped[float] = mapped_column(Float, default=10.0)
    last_heartbeat: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship(back_populates="availability")


class DriverLocation(Base):
    __tablename__ = "driver_locations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    heading: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    speed: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    accuracy: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    spoof_risk_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    quality_flags_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    source: Mapped[str] = mapped_column(String(24), default="GPS", nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)

    __table_args__ = (
        Index("ix_driver_locations_driver_recorded", "driver_id", "recorded_at"),
    )

    driver: Mapped["DriverProfile"] = relationship(back_populates="locations")


class FareRule(Base):
    __tablename__ = "fare_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False, index=True)
    city_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    # Area tariffs override city and district defaults for one operational boundary.
    service_area_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("geofence_zones.id", name="fk_fare_rules_service_area_id_geofence_zones", ondelete="RESTRICT"),
        nullable=True, index=True
    )
    # A district tariff is inherited by its cities unless a city-specific rule exists.
    district_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    base_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    per_km_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    per_minute_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    minimum_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    cancellation_fee_cents: Mapped[int] = mapped_column(Integer, default=5000)
    surge_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    grace_waiting_minutes: Mapped[int] = mapped_column(Integer, default=5)
    per_minute_waiting_cents: Mapped[int] = mapped_column(Integer, default=1000)
    shared_discount_percentage: Mapped[float] = mapped_column(Float, default=25.0, server_default="25.0")
    fare_cap_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tax_percentage: Mapped[float] = mapped_column(Float, default=5.0)
    amenities_fee_cents: Mapped[int] = mapped_column(Integer, default=5000)
    inter_area_surcharge_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    inter_city_surcharge_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    inter_state_surcharge_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    outside_area_surcharge_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    effective_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    workflow_status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False)
    approved_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Fare versions are selected by their effective-time windows. Multiple
    # active rows may coexist only when their effective windows do not overlap.
    __table_args__ = (
        Index(
            "ix_fare_rules_active_category_city_scope",
            "category_id",
            "city_code",
            postgresql_where=text("is_active = TRUE AND city_code IS NOT NULL AND service_area_id IS NULL"),
            sqlite_where=text("is_active = 1 AND city_code IS NOT NULL AND service_area_id IS NULL"),
        ),
        Index(
            "ix_fare_rules_active_category_district_scope",
            "category_id",
            "district_code",
            postgresql_where=text("is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL"),
            sqlite_where=text("is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL"),
        ),
        Index(
            "ix_fare_rules_active_category_service_area_scope",
            "category_id",
            "service_area_id",
            postgresql_where=text("is_active = TRUE AND service_area_id IS NOT NULL"),
            sqlite_where=text("is_active = 1 AND service_area_id IS NOT NULL"),
        ),
    )

    category: Mapped["VehicleCategory"] = relationship(back_populates="fare_rules")


class FareEstimate(Base):
    __tablename__ = "fare_estimates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False)
    fare_rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("fare_rules.id"), nullable=False)
    pickup_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    pickup_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    distance_km: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_duration_minutes: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    surge_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    
    # Part 4 Fares & Settlement Additions (Features 76, 77, 79, 81)
    base_fare_cents: Mapped[int] = mapped_column(Integer, default=0)
    distance_charge_cents: Mapped[int] = mapped_column(Integer, default=0)
    time_charge_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    amenities_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    fare_min_cents: Mapped[int] = mapped_column(Integer, default=0)
    fare_max_cents: Mapped[int] = mapped_column(Integer, default=0)
    confidence_level: Mapped[str] = mapped_column(String(20), default="HIGH")
    confidence_percentage: Mapped[int] = mapped_column(Integer, default=95)
    is_capped: Mapped[bool] = mapped_column(Boolean, default=False)
    cap_discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    # Immutable district-by-district tariff snapshot used to audit the estimate.
    route_fare_breakdown_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class FarePriceLock(Base):
    __tablename__ = "fare_price_locks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    customer_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=True, index=True)
    category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False)
    city_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    fare_rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("fare_rules.id"), nullable=False)
    fare_rule_version: Mapped[int] = mapped_column(Integer, default=1)
    pickup_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    pickup_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    distance_km: Mapped[float] = mapped_column(Float, default=0.0)
    duration_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    locked_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    surge_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    lock_duration_hours: Mapped[int] = mapped_column(Integer, default=24)
    status: Mapped[str] = mapped_column(String(32), default="ACTIVE", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    category: Mapped["VehicleCategory"] = relationship()
    fare_rule: Mapped["FareRule"] = relationship()


class Ride(Base):
    __tablename__ = "rides"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    assigned_driver_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=True, index=True)
    vehicle_category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False, index=True)
    vehicle_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("vehicles.id"), nullable=True, index=True)
    fare_rule_id: Mapped[str] = mapped_column(String(36), ForeignKey("fare_rules.id"), nullable=False, index=True)
    service_area_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("geofence_zones.id", ondelete="RESTRICT"), nullable=True, index=True)
    destination_service_area_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("geofence_zones.id", ondelete="SET NULL"), nullable=True, index=True)
    corridor_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    trip_scope: Mapped[str] = mapped_column(String(32), default="SAME_AREA", server_default="SAME_AREA", nullable=False)
    
    # States: REQUESTED, ASSIGNED, ARRIVED, IN_PROGRESS, COMPLETED, CANCELLED, EXPIRED
    status: Mapped[str] = mapped_column(String(30), default="REQUESTED", index=True)
    
    pickup_address: Mapped[str] = mapped_column(String(255), nullable=False)
    pickup_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    pickup_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_address: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_latitude: Mapped[float] = mapped_column(Float, nullable=False)
    destination_longitude: Mapped[float] = mapped_column(Float, nullable=False)
    
    start_otp: Mapped[str] = mapped_column(String(6), nullable=False)
    booking_idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    booking_request_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    otp_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    
    # Scheduled ride support
    is_scheduled: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    scheduled_pickup_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    scheduled_window_minutes: Mapped[int] = mapped_column(Integer, default=15)
    auto_dispatch_status: Mapped[str] = mapped_column(String(30), default="NOT_SCHEDULED")
    
    # Waiting timer support
    waiting_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    waiting_ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    billable_waiting_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    waiting_charge_cents: Mapped[int] = mapped_column(Integer, default=0)

    # Promo / Pass discounts
    promo_code_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)

    # Shared ride support (Phase 3)
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", index=True)
    seats_booked: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    pooled_trip_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("pooled_trips.id"), nullable=True, index=True)

    estimated_distance_km: Mapped[float] = mapped_column(Float, nullable=False)
    actual_distance_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    estimated_duration_minutes: Mapped[float] = mapped_column(Float, nullable=False)
    actual_duration_minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    estimated_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    # Immutable district-by-district fare snapshot copied from FareEstimate.
    route_fare_breakdown_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    final_fare_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    payment_method: Mapped[str] = mapped_column(String(20), default="UPI")  # UPI, CASH, WALLET
    
    cancellation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancelled_by_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Part 2 Booking Attributes (Features 26-50)
    booking_for_self: Mapped[bool] = mapped_column(Boolean, default=True)
    passenger_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    passenger_phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    passenger_relationship: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_return_trip: Mapped[bool] = mapped_column(Boolean, default=False)
    paired_return_ride_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    is_round_trip: Mapped[bool] = mapped_column(Boolean, default=False)
    pickup_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    destination_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    entrance_guidance: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    landmark_guidance: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    airport_code: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    terminal_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    airline_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    flight_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    flight_delay_minutes: Mapped[int] = mapped_column(Integer, default=0)
    flight_status: Mapped[Optional[str]] = mapped_column(String(32), default="ON_TIME")
    booking_mode: Mapped[str] = mapped_column(String(32), default="STANDARD")  # STANDARD, HOTEL_CONCIERGE, BUSINESS_EXPENSE, DEPENDENT
    hotel_room_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    hotel_guest_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    business_cost_center: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    business_project_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    business_tax_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    dependent_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    shared_location_source: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    
    # Part 4 Fares & Settlement Additions (Features 80, 81, 82, 83, 89, 96)
    original_fare_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    fare_difference_cents: Mapped[int] = mapped_column(Integer, default=0)
    fare_change_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fare_cap_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    price_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    locked_fare_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    price_lock_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    invoice_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    corporate_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    corporate_employee_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    corporate_approval_status: Mapped[Optional[str]] = mapped_column(String(32), default="NOT_REQUIRED", nullable=True)
    corporate_billing_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    split_fare_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    toll_cents: Mapped[int] = mapped_column(Integer, default=0)
    
    # Part 5 Tracking, Route & Chauffeur Attributes (Features 108, 111, 115, 116, 118, 119, 125)
    route_preference: Mapped[str] = mapped_column(String(32), default="FASTEST")  # FASTEST, SCENIC, SMOOTHEST
    route_deviation_detected: Mapped[bool] = mapped_column(Boolean, default=False)
    route_deviation_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    driver_arrival_photo_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    vehicle_model_override: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    vehicle_plate_override: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    vehicle_color_override: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    masked_virtual_number: Mapped[Optional[str]] = mapped_column(String(32), default="+91 22 6900 4820")
    masked_virtual_ext: Mapped[Optional[str]] = mapped_column(String(8), default="4921")
    post_trip_contact_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    
    # Part 6 Safety, Emergency & Anomaly Attributes (Features 126, 128, 134, 135, 136, 137, 146)
    sos_triggered: Mapped[bool] = mapped_column(Boolean, default=False)
    sos_triggered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    safety_checkin_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    safety_checkin_status: Mapped[str] = mapped_column(String(32), default="NONE")  # NONE, PENDING, CONFIRMED, MISSED, ESCALATED
    audio_recording_consent_passenger: Mapped[bool] = mapped_column(Boolean, default=False)
    audio_recording_consent_driver: Mapped[bool] = mapped_column(Boolean, default=False)
    audio_recording_active: Mapped[bool] = mapped_column(Boolean, default=False)
    audio_recording_session_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    unexpected_stop_detected: Mapped[bool] = mapped_column(Boolean, default=False)
    unexpected_stop_duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    route_anomaly_detected: Mapped[bool] = mapped_column(Boolean, default=False)
    route_anomaly_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    high_risk_pickup: Mapped[bool] = mapped_column(Boolean, default=False)
    high_risk_reason: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    # Part 7 Post-Ride Tipping & Loyalty (Features 156, 157, 159)
    tip_cents: Mapped[int] = mapped_column(Integer, default=0)
    tip_status: Mapped[str] = mapped_column(String(32), default="NONE")  # NONE, PENDING, CHARGED, ADJUSTED
    tip_adjustment_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    tip_adjusted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    points_earned: Mapped[int] = mapped_column(Integer, default=0)

    # Part 3 Ride Bespoke Requests (Features 53-75)
    child_seat_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    child_seat_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    luggage_large_count: Mapped[int] = mapped_column(Integer, default=0)
    luggage_small_count: Mapped[int] = mapped_column(Integer, default=0)
    wheelchair_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    step_free_pickup: Mapped[bool] = mapped_column(Boolean, default=False)
    assistance_animal: Mapped[bool] = mapped_column(Boolean, default=False)
    extra_legroom_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    quiet_ride_requested: Mapped[bool] = mapped_column(Boolean, default=True)
    cabin_temp_requested: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    music_requested: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    no_phone_call: Mapped[bool] = mapped_column(Boolean, default=False)
    driver_language_requested: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    female_driver_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    vehicle_color_requested: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    amenities_requested: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ev_ride_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    pet_friendly_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    special_assistance_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    assigned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    arrived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("customer_id", "booking_idempotency_key", name="uq_rides_customer_booking_idempotency"),
        Index("ix_rides_driver_status_requested", "assigned_driver_id", "status", "requested_at"),
        Index("ix_rides_customer_status_requested", "customer_id", "status", "requested_at"),
    )

    customer: Mapped["CustomerProfile"] = relationship(back_populates="rides")
    driver: Mapped[Optional["DriverProfile"]] = relationship(back_populates="assigned_rides")
    events: Mapped[List["RideStatusEvent"]] = relationship(back_populates="ride", cascade="all, delete-orphan")
    assignments: Mapped[List["RideAssignment"]] = relationship(back_populates="ride")
    payment: Mapped[Optional["Payment"]] = relationship(back_populates="ride", uselist=False)
    rating: Mapped[Optional["DriverRating"]] = relationship(back_populates="ride", uselist=False)
    stops: Mapped[List["RideStop"]] = relationship(back_populates="ride", cascade="all, delete-orphan", order_by="RideStop.stop_order")
    chat: Mapped[Optional["RideChat"]] = relationship(back_populates="ride", uselist=False, cascade="all, delete-orphan")
    pooled_booking: Mapped[Optional["PooledBooking"]] = relationship(back_populates="ride", uselist=False)


class RideStop(Base):
    __tablename__ = "ride_stops"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    stop_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sequence_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING, ARRIVED, COMPLETED
    dwell_time_minutes: Mapped[int] = mapped_column(Integer, default=0)
    passenger_instructions: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    entrance_landmark: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    arrived_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    def __init__(self, **kwargs):
        if "sequence_order" in kwargs and "stop_order" not in kwargs:
            kwargs["stop_order"] = kwargs["sequence_order"]
        elif "stop_order" in kwargs and "sequence_order" not in kwargs:
            kwargs["sequence_order"] = kwargs["stop_order"]
        super().__init__(**kwargs)

    ride: Mapped["Ride"] = relationship(back_populates="stops")
    __table_args__ = (UniqueConstraint("ride_id", "stop_order", name="uq_ride_stop_order"),)


class FavoriteLocation(Base):
    __tablename__ = "favorite_locations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(64), nullable=False)  # Home, Office, Country Club
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    customer: Mapped["CustomerProfile"] = relationship(back_populates="favorites")


class ReferralRecord(Base):
    __tablename__ = "referral_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    referrer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    referred_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), unique=True, nullable=False, index=True)
    reward_status: Mapped[str] = mapped_column(String(30), default="PENDING_FIRST_RIDE")  # PENDING_FIRST_RIDE, CREDITED, REVERSED
    referrer_reward_cents: Mapped[int] = mapped_column(Integer, default=50000)
    referred_reward_cents: Mapped[int] = mapped_column(Integer, default=50000)
    rewarded_ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True)
    
    # Part 7 Referral Fraud Review Queue (Feature 165)
    fraud_review_status: Mapped[str] = mapped_column(String(32), default="APPROVED")  # APPROVED, FLAGGED, REJECTED, UNDER_REVIEW
    fraud_risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    fraud_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    credited_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PromoCode(Base):
    __tablename__ = "promo_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="")
    discount_type: Mapped[str] = mapped_column(String(20), default="PERCENTAGE")  # PERCENTAGE, FLAT
    discount_value: Mapped[float] = mapped_column(Float, nullable=False)
    max_discount_cents: Mapped[int] = mapped_column(Integer, default=50000)
    min_fare_cents: Mapped[int] = mapped_column(Integer, default=100000)
    total_usage_limit: Mapped[int] = mapped_column(Integer, default=1000)
    per_customer_limit: Mapped[int] = mapped_column(Integer, default=1)
    times_used: Mapped[int] = mapped_column(Integer, default=0)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    vehicle_category_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class PromoRedemption(Base):
    __tablename__ = "promo_redemptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    promo_id: Mapped[str] = mapped_column(String(36), ForeignKey("promo_codes.id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), unique=True, nullable=False)
    discount_applied_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    redeemed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Wallet(Base):
    __tablename__ = "wallets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), unique=True, index=True, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="INR")
    balance_cents: Mapped[int] = mapped_column(Integer, default=0)
    debt_cents: Mapped[int] = mapped_column(Integer, default=0)
    
    # Part 4 Wallet Auto Top-up & Alerts (Features 91, 92)
    auto_topup_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_topup_threshold_cents: Mapped[int] = mapped_column(Integer, default=50000)  # Default ₹500
    auto_topup_amount_cents: Mapped[int] = mapped_column(Integer, default=200000)    # Default ₹2,000
    auto_topup_method_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    low_balance_alert_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    user: Mapped["User"] = relationship(back_populates="wallet")
    transactions: Mapped[List["WalletTransaction"]] = relationship(back_populates="wallet", order_by="WalletTransaction.created_at.desc()")


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    wallet_id: Mapped[str] = mapped_column(String(36), ForeignKey("wallets.id"), nullable=False, index=True)
    transaction_type: Mapped[str] = mapped_column(String(30), nullable=False)  # CREDIT, DEBIT, COMPENSATION_CREDIT, COMPENSATION_DEBIT
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False)  # TOP_UP, RIDE_PAYMENT, REFERRAL_REWARD, REFUND, ADMIN_ADJUSTMENT
    reference_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    wallet: Mapped["Wallet"] = relationship(back_populates="transactions")


class DriverWallet(Base):
    __tablename__ = "driver_wallets"

    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id", ondelete="CASCADE"), primary_key=True)
    balance_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="INR", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    driver: Mapped["DriverProfile"] = relationship("DriverProfile", back_populates="wallet")


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ticket_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True, index=True)
    category: Mapped[str] = mapped_column(String(50), nullable=False)  # BILLING, CHAUFFEUR_CONDUCT, LOST_PROPERTY, SAFETY
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="OPEN")  # OPEN, INVESTIGATING, RESOLVED, CLOSED
    priority: Mapped[str] = mapped_column(String(20), default="MEDIUM")  # LOW, MEDIUM, HIGH, URGENT
    assigned_admin_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    internal_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sla_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_staff_update_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Part 8 Support Additions (Features 184, 189, 191, 195, 196, 197, 200, 178, 179, 187, 188, 198)
    complaint_reference_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True, index=True)
    language_preference: Mapped[str] = mapped_column(String(10), default="en")
    assigned_squad: Mapped[str] = mapped_column(String(50), default="VIP_CONCIERGE")  # VIP_CONCIERGE, BILLING_REFUNDS, SAFETY_INCIDENTS, FLEET_OPERATIONS
    is_escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    escalation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    escalated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    lost_item_category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)  # PHONE, WALLET, BAG, JEWELRY, ELECTRONICS, OTHER
    lost_item_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lost_item_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # REPORTED, LOCATED_WITH_CHAUFFEUR, DISPATCHED_RETURN, RETURNED, NOT_FOUND
    csat_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # 1 to 5
    csat_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    data_retention_days: Mapped[int] = mapped_column(Integer, default=365)
    refund_amount_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    fare_review_evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancellation_reason_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    fee_waiver_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    duplicate_of_ticket_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    messages: Mapped[List["SupportMessage"]] = relationship(back_populates="ticket", cascade="all, delete-orphan", order_by="SupportMessage.created_at.asc()")


class SupportMessage(Base):
    __tablename__ = "support_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ticket_id: Mapped[str] = mapped_column(String(36), ForeignKey("support_tickets.id"), nullable=False, index=True)
    sender_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    sender_role: Mapped[str] = mapped_column(String(20), nullable=False)  # CUSTOMER, DRIVER, ADMIN
    message: Mapped[str] = mapped_column(Text, nullable=False)
    attachment_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    is_internal_only: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ticket: Mapped["SupportTicket"] = relationship(back_populates="messages")


class RideChat(Base):
    __tablename__ = "ride_chats"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ride: Mapped["Ride"] = relationship(back_populates="chat")
    messages: Mapped[List["RideChatMessage"]] = relationship(back_populates="chat", cascade="all, delete-orphan", order_by="RideChatMessage.sent_at.asc()")


class RideChatMessage(Base):
    __tablename__ = "ride_chat_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    chat_id: Mapped[str] = mapped_column(String(36), ForeignKey("ride_chats.id"), nullable=False, index=True)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    sender_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    sender_role: Mapped[str] = mapped_column(String(20), nullable=False)  # CUSTOMER, DRIVER
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    
    # Part 5 Translation & Meeting Point Fields (Features 113, 114)
    translated_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    translated_language: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    meeting_point_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    meeting_point_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    meeting_point_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    chat: Mapped["RideChat"] = relationship(back_populates="messages")


class DriverDailyTarget(Base):
    __tablename__ = "driver_daily_targets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    target_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    target_trips: Mapped[int] = mapped_column(Integer, default=5)
    target_earnings_cents: Mapped[int] = mapped_column(Integer, default=800000)
    bonus_incentive_cents: Mapped[int] = mapped_column(Integer, default=150000)
    is_achieved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    driver: Mapped["DriverProfile"] = relationship(back_populates="targets")
    __table_args__ = (UniqueConstraint("driver_id", "target_date", name="uq_driver_target_date"),)


class DriverPayoutRequest(Base):
    __tablename__ = "driver_payout_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="REQUESTED")  # REQUESTED, APPROVED, AWAITING_MANUAL_TRANSFER, PROCESSING, PAID, FAILED, REJECTED
    execution_mode: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)  # MANUAL_TRANSFER, RAZORPAYX
    bank_account_masked: Mapped[str] = mapped_column(String(32), default="Not provided")
    payout_account_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("driver_payout_accounts.id", ondelete="RESTRICT"), nullable=True, index=True)
    account_type_snapshot: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bank_name_snapshot: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    ifsc_code_snapshot: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    beneficiary_name_snapshot: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    payout_reference: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    provider_name: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    provider_payout_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    provider_idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    provider_metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    manual_transfer_initiated_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    manual_transfer_initiated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    exception_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    settlement_reference: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship(back_populates="payout_requests")

    __table_args__ = (
        UniqueConstraint("settlement_reference", name="uq_driver_payout_requests_settlement_reference"),
        UniqueConstraint("provider_payout_id", name="uq_driver_payout_requests_provider_payout_id"),
    )


class GeofenceZone(Base):
    __tablename__ = "geofence_zones"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    city_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    state_code: Mapped[Optional[str]] = mapped_column(String(8), nullable=True, index=True)
    zone_type: Mapped[str] = mapped_column(String(30), default="SERVICE_AREA")  # SERVICE_AREA, SURGE_ZONE, RESTRICTED
    coordinates_json: Mapped[str] = mapped_column(Text, nullable=False)  # legacy [{lat,lng}] ring or GeoJSON Polygon/MultiPolygon
    bbox_min_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    bbox_max_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    bbox_min_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    bbox_max_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    workflow_status: Mapped[str] = mapped_column(String(20), default="ACTIVE", server_default="ACTIVE", nullable=False, index=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    surge_multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    max_trip_distance_km: Mapped[float] = mapped_column(Float, default=50.0, server_default="50.0", nullable=False)
    allow_cross_area_trips: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    allow_inter_city_trips: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    allow_inter_state_trips: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    outside_destination_policy: Mapped[str] = mapped_column(String(32), default="DENY", server_default="DENY", nullable=False)
    max_outside_drop_distance_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        Index(
            "ix_geofence_zones_type_state_name_id",
            "zone_type",
            "state_code",
            "name",
            "id",
        ),
        Index(
            "ix_geofence_zones_type_bbox",
            "zone_type",
            "bbox_min_lat",
            "bbox_max_lat",
            "bbox_min_lng",
            "bbox_max_lng",
        ),
    )


@event.listens_for(GeofenceZone, "before_insert")
@event.listens_for(GeofenceZone, "before_update")
def _sync_geofence_zone_bbox(mapper, connection, target: GeofenceZone) -> None:
    """Keep bounding-box columns synchronized with coordinates_json for spatial SQL prefiltering."""
    raw = getattr(target, "coordinates_json", None)
    if not raw:
        return
    from backend.application.services.geofence_geometry import extract_geometry_bbox
    bbox = extract_geometry_bbox(raw)
    if bbox is not None:
        target.bbox_min_lat, target.bbox_max_lat, target.bbox_min_lng, target.bbox_max_lng = bbox
    else:
        target.bbox_min_lat = None
        target.bbox_max_lat = None
        target.bbox_min_lng = None
        target.bbox_max_lng = None


class SavedLocationPin(Base):
    __tablename__ = "saved_location_pins"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    pin_type: Mapped[str] = mapped_column(String(24), default="PICKUP", nullable=False)
    entrance_notes: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    entrance_code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class RoadRestriction(Base):
    __tablename__ = "road_restrictions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False)
    restriction_type: Mapped[str] = mapped_column(String(32), default="ROAD_CLOSURE")  # ROAD_CLOSURE, VIP_CORRIDOR, MONSOON_WATERLOGGING, ZERO_EMISSION_ONLY
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    radius_meters: Mapped[float] = mapped_column(Float, default=500.0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SurgeRule(Base):
    __tablename__ = "surge_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    zone_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("geofence_zones.id"), nullable=True)
    category_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=True)
    multiplier: Mapped[float] = mapped_column(Float, default=1.2)
    max_multiplier: Mapped[float] = mapped_column(Float, default=3.0)
    reason: Mapped[str] = mapped_column(String(255), default="High Demand")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class BroadcastNotification(Base):
    __tablename__ = "broadcast_notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    target_audience: Mapped[str] = mapped_column(String(30), default="ALL")  # ALL, CUSTOMERS, DRIVERS
    status: Mapped[str] = mapped_column(String(20), default="QUEUED")  # QUEUED, SENT, CANCELLED
    dispatched_count: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    channel: Mapped[str] = mapped_column(String(20), default="IN_APP", nullable=False)
    audience_filter_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    localized_content_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    delivery_success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    delivery_failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    opt_out_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_emergency: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    preview_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class RideStatusEvent(Base):
    __tablename__ = "ride_status_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    previous_status: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    new_status: Mapped[str] = mapped_column(String(30), nullable=False)
    triggered_by_user_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    trigger_actor: Mapped[str] = mapped_column(String(20), default="SYSTEM")
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ride: Mapped["Ride"] = relationship(back_populates="events")


class RideAssignment(Base):
    __tablename__ = "ride_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="OFFERED")
    offered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    responded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_accepted: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=None)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_ride_assignments_status_expires", "status", "expires_at"),
        Index("ix_ride_assignments_ride_status_expires", "ride_id", "status", "expires_at"),
    )

    ride: Mapped["Ride"] = relationship(back_populates="assignments")

class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    # Relaxed to nullable=True to support WALLET_TOPUP and GIFT_CARD_PURCHASE
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), unique=True, nullable=True, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True, index=True)
    customer_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=True, index=True)
    driver_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=True, index=True)
    
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="INR", nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), default="RIDE_FARE", index=True, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(20), default="UPI", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True, nullable=False)
    
    provider_name: Mapped[str] = mapped_column(String(30), default="RAZORPAY", nullable=False)
    merchant_account_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    provider_signature: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    order_creation_lease_owner: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    order_creation_lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    order_creation_receipt: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    refund_lease_owner: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    refund_lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    
    cash_collected_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    cash_confirmed_by_driver_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    upi_intent_uri: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    ride: Mapped[Optional["Ride"]] = relationship(back_populates="payment")

    __table_args__ = (
        CheckConstraint("amount_cents >= 0", name="ck_payments_non_negative_amount"),
        CheckConstraint("refunded_amount_cents >= 0", name="ck_payments_non_negative_refunded"),
        CheckConstraint("refunded_amount_cents <= amount_cents", name="ck_payments_refunded_lte_amount"),
    )



class DriverRating(Base):
    __tablename__ = "driver_ratings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), unique=True, nullable=False)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    feedback: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    # Part 7 Categorical Feedback, Tags & Private Notes (Features 151, 152, 153, 154, 155, 156)
    cleanliness_score: Mapped[int] = mapped_column(Integer, default=5)
    comfort_score: Mapped[int] = mapped_column(Integer, default=5)
    service_quality_score: Mapped[int] = mapped_column(Integer, default=5)
    navigation_score: Mapped[int] = mapped_column(Integer, default=5)
    feedback_tags_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    private_feedback: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tip_cents: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ride: Mapped["Ride"] = relationship(back_populates="rating")


class DeviceToken(Base):
    __tablename__ = "device_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    fcm_token: Mapped[str] = mapped_column(String(512), unique=True, index=True, nullable=False)
    device_os: Mapped[str] = mapped_column(String(20), default="ANDROID")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    user: Mapped["User"] = relationship(back_populates="device_tokens")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    data_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_status: Mapped[str] = mapped_column(String(20), default="QUEUED")
    delivery_provider_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    channel: Mapped[str] = mapped_column(String(16), default="IN_APP", nullable=False)
    critical: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    action_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_notifications_dedupe_key"),
        Index("ix_notifications_delivery_next", "delivery_status", "next_attempt_at"),
        Index("ix_notifications_user_read_created", "user_id", "is_read", "created_at"),
    )

    user: Mapped["User"] = relationship(back_populates="notifications")


class NotificationTemplate(Base):
    __tablename__ = "notification_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    template_key: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    locale: Mapped[str] = mapped_column(String(10), default="en", nullable=False)
    channel: Mapped[str] = mapped_column(String(16), default="PUSH", nullable=False)
    title_template: Mapped[str] = mapped_column(String(128), nullable=False)
    body_template: Mapped[str] = mapped_column(Text, nullable=False)
    required_variables_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
    __table_args__ = (UniqueConstraint("template_key", "locale", "channel", name="uq_notification_template_variant"),)


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    previous_token_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    rotated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    __table_args__ = (
        Index("ix_sessions_user_revoked_expires", "user_id", "is_revoked", "expires_at"),
    )

    user: Mapped["User"] = relationship(back_populates="sessions")


class AccountLockout(Base):
    __tablename__ = "account_lockouts"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lockout_tier: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)



class AdminRole(Base):
    __tablename__ = "admin_roles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="")
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AdminPermission(Base):
    __tablename__ = "admin_permissions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    permission_key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)


class AdminRolePermission(Base):
    __tablename__ = "admin_role_permissions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("admin_roles.id", ondelete="CASCADE"), nullable=False)
    permission_id: Mapped[str] = mapped_column(String(36), ForeignKey("admin_permissions.id", ondelete="CASCADE"), nullable=False)
    __table_args__ = (UniqueConstraint("role_id", "permission_id", name="uq_admin_role_permission"),)


class AdminUserRole(Base):
    __tablename__ = "admin_user_roles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("admin_roles.id", ondelete="CASCADE"), nullable=False)
    assigned_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="uq_admin_user_role"),)


class AdminInvitation(Base):
    __tablename__ = "admin_invitations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SupportEscalationPolicy(Base):
    __tablename__ = "support_escalation_policies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    sla_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    escalation_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    target_squad: Mapped[str] = mapped_column(String(50), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class BroadcastDelivery(Base):
    __tablename__ = "broadcast_deliveries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    broadcast_id: Mapped[str] = mapped_column(String(36), ForeignKey("broadcast_notifications.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    notification_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("notifications.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    language_code: Mapped[str] = mapped_column(String(10), default="en", nullable=False)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    __table_args__ = (UniqueConstraint("broadcast_id", "user_id", name="uq_broadcast_delivery_user"),)


class PooledTrip(Base):
    __tablename__ = "pooled_trips"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    service_area_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("geofence_zones.id", ondelete="RESTRICT"), nullable=True, index=True)
    vehicle_category_id: Mapped[str] = mapped_column(String(36), ForeignKey("vehicle_categories.id"), nullable=False, index=True)
    driver_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=True, index=True)
    vehicle_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("vehicles.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="OPEN", index=True)  # OPEN, ACTIVE, FULL, COMPLETED, CANCELLED
    max_seats: Mapped[int] = mapped_column(Integer, default=4)
    reserved_seats: Mapped[int] = mapped_column(Integer, default=0)
    current_occupancy: Mapped[int] = mapped_column(Integer, default=0)
    pricing_policy_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped[Optional["DriverProfile"]] = relationship()
    vehicle_category: Mapped["VehicleCategory"] = relationship()
    bookings: Mapped[List["PooledBooking"]] = relationship(back_populates="pooled_trip")
    stops: Mapped[List["PooledTripStop"]] = relationship(back_populates="pooled_trip", cascade="all, delete-orphan", order_by="PooledTripStop.sequence_order")

    __table_args__ = (
        Index("ix_pooled_trips_status_seats", "status", "max_seats", "current_occupancy"),
    )


class PooledBooking(Base):
    __tablename__ = "pooled_bookings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    pooled_trip_id: Mapped[str] = mapped_column(String(36), ForeignKey("pooled_trips.id"), nullable=False, index=True)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), unique=True, nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    seats_reserved: Mapped[int] = mapped_column(Integer, default=1)
    booking_status: Mapped[str] = mapped_column(String(30), default="PENDING", index=True)  # PENDING, CONFIRMED, BOARDED, COMPLETED, CANCELLED, NO_SHOW
    allocated_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    base_fare_split_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    distance_time_fare_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    driver_earnings_cents: Mapped[int] = mapped_column(Integer, default=0)
    platform_commission_cents: Mapped[int] = mapped_column(Integer, default=0)
    pickup_eta_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    share_stop_details_with_co_passengers: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cancellation_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    pooled_trip: Mapped["PooledTrip"] = relationship(back_populates="bookings")
    ride: Mapped["Ride"] = relationship(back_populates="pooled_booking")
    customer: Mapped["CustomerProfile"] = relationship()
    stops: Mapped[List["PooledTripStop"]] = relationship(back_populates="booking", cascade="all, delete-orphan")


class PooledTripStop(Base):
    __tablename__ = "pooled_trip_stops"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    pooled_trip_id: Mapped[str] = mapped_column(String(36), ForeignKey("pooled_trips.id"), nullable=False, index=True)
    booking_id: Mapped[str] = mapped_column(String(36), ForeignKey("pooled_bookings.id"), nullable=False, index=True)
    stop_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # PICKUP, DROPOFF
    sequence_order: Mapped[int] = mapped_column(Integer, nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    planned_arrival_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    actual_arrival_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="SCHEDULED")  # SCHEDULED, REACHED, SKIPPED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    pooled_trip: Mapped["PooledTrip"] = relationship(back_populates="stops")
    booking: Mapped["PooledBooking"] = relationship(back_populates="stops")


class PooledTripMessage(Base):
    __tablename__ = "pooled_trip_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    pooled_trip_id: Mapped[str] = mapped_column(String(36), ForeignKey("pooled_trips.id"), nullable=False, index=True)
    booking_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("pooled_bookings.id"), nullable=True, index=True)
    sender_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    sender_role: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(String(1000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class SharedRidePreference(Base):
    __tablename__ = "shared_ride_preferences"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, unique=True)
    maximum_detour_km: Mapped[float] = mapped_column(Float, nullable=False, default=5.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    actor_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    actor_role: Mapped[str] = mapped_column(String(30), default="SYSTEM", index=True)  # customer, driver, admin, SYSTEM
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_resource: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="SUCCESS")  # SUCCESS, FAILURE, REJECTED
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # sensitive data redacted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)

    __table_args__ = (
        Index("ix_audit_logs_action_time", "action", "created_at"),
    )


class SavedPaymentMethod(Base):
    __tablename__ = "saved_payment_methods"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    method_type: Mapped[str] = mapped_column(String(20), default="CARD")  # CARD, UPI_VPA, NET_BANKING
    brand: Mapped[str] = mapped_column(String(30), default="VISA")         # VISA, MASTERCARD, AMEX, RUPAY, BHIM_UPI
    last4: Mapped[str] = mapped_column(String(4), default="0000")
    exp_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    exp_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    vpa_address: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    provider_token_id: Mapped[str] = mapped_column(String(128), nullable=False)  # RBI compliant token ref
    cardholder_name_mask: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    issuer_bank: Mapped[Optional[str]] = mapped_column(String(64), default="HDFC Bank")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RideFareSplit(Base):
    __tablename__ = "ride_fare_splits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    inviter_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    payer_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    payer_name: Mapped[str] = mapped_column(String(128), nullable=False)
    payer_user_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    share_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING, ACCEPTED, PAID, DECLINED
    payment_method: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class PaymentRefund(Base):
    __tablename__ = "payment_refunds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("payments.id"), nullable=False, index=True)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True, index=True)
    customer_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_gateway_amount_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    excess_amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_partial: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="INITIATED")  # INITIATED, GATEWAY_PROCESSING, CREDITED, PROCESSED, FAILED, ANOMALY_EXCESS, PARTIALLY_APPLIED_EXCESS
    provider_refund_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    arn_reference: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # Bank ARN or legacy ref
    last_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    settled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    estimated_settlement_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approval_status: Mapped[str] = mapped_column(String(24), default="APPROVED", nullable=False)
    requested_by_admin_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    reviewed_by_admin_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint("amount_cents >= 0", name="ck_payment_refunds_non_negative_amount"),
        CheckConstraint("excess_amount_cents >= 0", name="ck_payment_refunds_non_negative_excess"),
        Index("ix_payment_refunds_payment_status", "payment_id", "status"),
    )


class RefundLiability(Base):
    """
    Explicit platform receivable / debt record for refunds where customer's
    spendable wallet balance was insufficient at the time of gateway clawback.
    """
    __tablename__ = "refund_liabilities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("payments.id"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    gateway_refund_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    refund_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    debited_from_wallet_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    outstanding_recovery_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE", nullable=False)  # ACTIVE, RECOVERED, WRITTEN_OFF
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class PaymentOrderAttempt(Base):
    """
    Preserves every Razorpay order attempt associated with an internal Payment,
    enabling safe recovery of late captures on superseded orders, concurrency lease tracking,
    and lost order responses.
    """
    __tablename__ = "payment_order_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    payment_id: Mapped[str] = mapped_column(String(36), ForeignKey("payments.id"), nullable=False, index=True)
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    receipt: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), index=True, nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="INR", nullable=False)
    merchant_account_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    lease_owner: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="CREATED", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_payment_order_attempts_payment_status", "payment_id", "status"),
        Index(
            "uq_payment_order_attempts_one_creating",
            "payment_id",
            unique=True,
            postgresql_where=text("status = 'CREATING'"),
            sqlite_where=text("status = 'CREATING'"),
        ),
    )


class PaymentReconciliationAnomaly(Base):
    """
    Dedicated financial reconciliation anomaly ledger for excess gateway refunds,
    unmatched webhook deliveries, payload/amount discrepancies, and ownership conflicts.
    """
    __tablename__ = "payment_reconciliation_anomalies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    payment_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("payments.id"), nullable=True, index=True)
    webhook_inbox_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    provider_name: Mapped[str] = mapped_column(String(32), default="RAZORPAY", nullable=False)
    provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    provider_refund_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    anomaly_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expected_amount_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    raw_gateway_amount_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    applied_amount_cents: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    excess_amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), default="INR", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="OPEN", nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    details_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("anomaly_type", "provider_refund_id", name="uq_recon_anomaly_type_refund_id"),
    )


class FareDispute(Base):
    __tablename__ = "fare_disputes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    dispute_reason: Mapped[str] = mapped_column(String(64), nullable=False)  # INCORRECT_ROUTE, EXTRA_WAIT_CHARGED, SURGE_MISTAKE, DRIVER_EARLY_STOP, OTHER
    claimed_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    customer_comment: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="SUBMITTED")  # SUBMITTED, UNDER_INVESTIGATION, RESOLVED_REFUNDED, REJECTED
    refund_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("payment_refunds.id"), nullable=True)
    admin_resolution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_by_admin_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TripShareLink(Base):
    __tablename__ = "trip_share_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    share_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    recipient_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    recipient_phone: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    hide_exact_address: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    last_accessed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    ride: Mapped["Ride"] = relationship()


class LostItemReport(Base):
    __tablename__ = "lost_item_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ticket_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customer_profiles.id"), nullable=False, index=True)
    item_type: Mapped[str] = mapped_column(String(50), nullable=False)  # PHONE, WALLET, BAG, KEYS, JEWELRY, ELECTRONICS, OTHER
    description: Mapped[str] = mapped_column(Text, nullable=False)
    seat_location: Mapped[str] = mapped_column(String(50), default="BACK_SEAT")  # BACK_LEFT, BACK_RIGHT, BOOT_LUGGAGE, FRONT_PASSENGER
    contact_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="REPORTED")  # REPORTED, DRIVER_CONTACTED, LOCATED, IN_TRANSIT, DELIVERED, CLOSED
    driver_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    concierge_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    ride: Mapped["Ride"] = relationship()


class EmergencyContact(Base):
    __tablename__ = "emergency_contacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    relationship: Mapped[str] = mapped_column(String(64), default="Family")  # Family, Spouse, Executive Assistant, Security Detail, Other
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False)
    notify_on_trip_start: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_on_arrival: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    user: Mapped["User"] = orm_relationship(back_populates="emergency_contacts")


class IncidentReport(Base):
    __tablename__ = "incident_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ticket_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True, index=True)
    reporter_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    reporter_role: Mapped[str] = mapped_column(String(20), default="CUSTOMER")  # CUSTOMER, DRIVER
    category: Mapped[str] = mapped_column(String(64), nullable=False)  # AGGRESSIVE_DRIVING, HARASSMENT_MISCONDUCT, VEHICLE_DEFECT, ROUTE_ALTERATION, CABIN_HYGIENE, PASSENGER_DISORDER, OTHER
    severity: Mapped[str] = mapped_column(String(20), default="MEDIUM")  # LOW, MEDIUM, HIGH, CRITICAL
    description: Mapped[str] = mapped_column(Text, nullable=False)
    photo_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="OPEN")  # OPEN, INVESTIGATING, ESCALATED, RESOLVED, DISMISSED
    assigned_agent_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    resolution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    follow_up_action: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)  # DRIVER_SUSPENDED, WARNING_ISSUED, REFUND_ISSUED, EXONERATED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class EmergencyAlert(Base):
    __tablename__ = "emergency_alerts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("rides.id"), nullable=True, index=True)
    triggered_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    alert_type: Mapped[str] = mapped_column(String(32), default="SOS_BUTTON")  # SOS_BUTTON, MISSED_CHECKIN, ROUTE_ANOMALY
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE")  # ACTIVE, DISPATCHED, RESOLVED, FALSE_ALARM
    contacts_notified_count: Mapped[int] = mapped_column(Integer, default=0)
    soc_agent_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    ride: Mapped["Ride"] = relationship()


class DriverOnboardingTicket(Base):
    __tablename__ = "driver_onboarding_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="OPEN")  # OPEN, IN_REVIEW, RESOLVED
    admin_response: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    driver: Mapped["DriverProfile"] = relationship()




class IncidentEvidence(Base):
    __tablename__ = "incident_evidence"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    incident_report_id: Mapped[str] = mapped_column(String(36), ForeignKey("incident_reports.id"), nullable=False, index=True)
    uploaded_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_hash_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DriverShift(Base):
    __tablename__ = "driver_shifts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    vehicle_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("vehicles.id"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE")  # ACTIVE, PAUSED_BREAK, COMPLETED
    start_odometer_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    end_odometer_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    online_minutes: Mapped[int] = mapped_column(Integer, default=0)
    on_trip_minutes: Mapped[int] = mapped_column(Integer, default=0)
    idle_minutes: Mapped[int] = mapped_column(Integer, default=0)
    break_minutes: Mapped[int] = mapped_column(Integer, default=0)
    continuous_driving_minutes: Mapped[int] = mapped_column(Integer, default=0)
    last_break_prompt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    trips_completed: Mapped[int] = mapped_column(Integer, default=0)
    shift_gross_earnings_cents: Mapped[int] = mapped_column(Integer, default=0)
    shift_net_earnings_cents: Mapped[int] = mapped_column(Integer, default=0)
    shift_commission_cents: Mapped[int] = mapped_column(Integer, default=0)
    shift_tips_cents: Mapped[int] = mapped_column(Integer, default=0)
    shift_forecast_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship()


class DriverWeeklyGoal(Base):
    __tablename__ = "driver_weekly_goals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    week_start_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD
    target_earnings_cents: Mapped[int] = mapped_column(Integer, default=2500000)  # Default ₹25,000
    current_earnings_cents: Mapped[int] = mapped_column(Integer, default=0)
    target_trips: Mapped[int] = mapped_column(Integer, default=30)
    current_trips: Mapped[int] = mapped_column(Integer, default=0)
    is_achieved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship()
    __table_args__ = (UniqueConstraint("driver_id", "week_start_date", name="uq_driver_weekly_goal"),)


class DriverPayoutAccount(Base):
    __tablename__ = "driver_payout_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    account_type: Mapped[str] = mapped_column(String(20), default="BANK_ACCOUNT")  # BANK_ACCOUNT, UPI
    bank_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    account_number_mask: Mapped[str] = mapped_column(String(32), nullable=False)
    account_number_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    upi_vpa_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ifsc_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    upi_vpa: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    beneficiary_name: Mapped[str] = mapped_column(String(128), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(30), default="PENDING_VERIFICATION")  # PENDING_VERIFICATION, VERIFIED, REJECTED
    verification_method: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)  # MANUAL_ADMIN_REVIEW
    verified_by: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_notes: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    penny_drop_reference: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    driver: Mapped["DriverProfile"] = relationship()


class DriverLedgerEntry(Base):
    __tablename__ = "driver_ledger_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(10), nullable=False)  # CREDIT, DEBIT
    category: Mapped[str] = mapped_column(String(40), nullable=False)  # RIDE_NET_FARE, RIDE_TIP, INCENTIVE_BONUS, SURGE_BONUS, TOLL_REIMBURSEMENT, PAYOUT_WITHDRAWAL, EXPENSE_DEDUCTION, ADVANCE_REPAYMENT, ADJUSTMENT
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    reference_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    driver: Mapped["DriverProfile"] = relationship()

    __table_args__ = (
        Index(
            "ix_driver_ledger_unique_category_ref",
            "driver_id",
            "category",
            "reference_id",
            unique=True,
            sqlite_where=text("category IN ('TRIP_EARNING', 'CASH_TRIP_EARNING', 'PAYOUT_HOLD', 'PAYOUT_RETRY_HOLD', 'PAYOUT_REVERSAL', 'COMMISSION', 'COMMISSION_RECEIVABLE', 'COMMISSION_PAYABLE', 'COMMISSION_SETTLEMENT', 'INCENTIVE_BONUS') AND reference_id IS NOT NULL"),
            postgresql_where=text("category IN ('TRIP_EARNING', 'CASH_TRIP_EARNING', 'PAYOUT_HOLD', 'PAYOUT_RETRY_HOLD', 'PAYOUT_REVERSAL', 'COMMISSION', 'COMMISSION_RECEIVABLE', 'COMMISSION_PAYABLE', 'COMMISSION_SETTLEMENT', 'INCENTIVE_BONUS') AND reference_id IS NOT NULL"),
        ),
    )


class DriverCommissionSettlement(Base):
    """Immutable record of commission collected from a driver's wallet at payout time."""
    __tablename__ = "driver_commission_settlements"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("driver_profiles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    payout_request_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("driver_payout_requests.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="INR", server_default=text("'INR'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))

    driver: Mapped["DriverProfile"] = relationship()
    payout_request: Mapped["DriverPayoutRequest"] = relationship()


class DriverIncentiveProgress(Base):
    __tablename__ = "driver_incentive_progress"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    program_code: Mapped[str] = mapped_column(String(64), nullable=False)  # WEEKEND_SOVEREIGN_RUSH, AIRPORT_VELOCITY_QUEST, EXCELLENCE_STREAK
    program_name: Mapped[str] = mapped_column(String(128), nullable=False)
    tier_name: Mapped[str] = mapped_column(String(32), default="BRONZE")  # BRONZE, SILVER, SOVEREIGN_GOLD
    target_trips: Mapped[int] = mapped_column(Integer, nullable=False)
    current_trips: Mapped[int] = mapped_column(Integer, default=0)
    reward_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    is_unlocked: Mapped[bool] = mapped_column(Boolean, default=False)
    is_paid: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_eligible: Mapped[bool] = mapped_column(Boolean, default=True)
    eligibility_notes: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    driver: Mapped["DriverProfile"] = relationship()


class RouteLatencyMetric(Base):
    __tablename__ = "route_latency_metrics"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    route_path: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    http_method: Mapped[str] = mapped_column(String(10), default="GET")
    avg_latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    p95_latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    p99_latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, default=1)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    time_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)





class RideLocationHistory(Base):
    __tablename__ = "ride_location_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    heading: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    speed_kmh: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    accuracy_meters: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class RideRoute(Base):
    __tablename__ = "ride_routes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    polyline: Mapped[str] = mapped_column(Text, nullable=False)
    waypoints_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    # Maneuvers are stored beside the exact selected route geometry.
    steps_json: Mapped[str] = mapped_column(Text, default="[]", server_default=text("'[]'"), nullable=False)
    distance_km: Mapped[float] = mapped_column(Float, nullable=False)
    duration_minutes: Mapped[float] = mapped_column(Float, nullable=False)
    traffic_aware: Mapped[bool] = mapped_column(Boolean, default=True)
    route_label: Mapped[str] = mapped_column(String(64), default="Mapbox Driving")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class GeofenceEvent(Base):
    __tablename__ = "geofence_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    zone_id: Mapped[str] = mapped_column(String(36), ForeignKey("geofence_zones.id"), nullable=False, index=True)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)  # ENTER, EXIT, DWELL
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class RouteDeviationEvent(Base):
    __tablename__ = "route_deviation_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    deviation_meters: Mapped[float] = mapped_column(Float, nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), default="WARNING")  # INFO, WARNING, CRITICAL
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    driver_comments: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class RideToll(Base):
    __tablename__ = "ride_tolls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id: Mapped[str] = mapped_column(String(36), ForeignKey("driver_profiles.id"), nullable=False, index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    toll_name: Mapped[str] = mapped_column(String(128), nullable=False)
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="APPROVED")  # APPROVED, PENDING_REVIEW, REJECTED
    receipt_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RideRescheduleLog(Base):
    __tablename__ = "ride_reschedule_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    previous_scheduled_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    new_scheduled_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delay_minutes: Mapped[int] = mapped_column(Integer, default=0)
    flight_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class MapApiUsageLog(Base):
    __tablename__ = "map_api_usage_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    service_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    endpoint: Mapped[str] = mapped_column(String(128), nullable=False)
    query_params_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    billable_units: Mapped[int] = mapped_column(Integer, default=1)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class LocationSharingSession(Base):
    __tablename__ = "location_sharing_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    ride_id: Mapped[str] = mapped_column(String(36), ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, index=True)
    share_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class EmergencyLocationEvent(Base):
    __tablename__ = "emergency_location_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    alert_id: Mapped[str] = mapped_column(String(36), ForeignKey("emergency_alerts.id", ondelete="CASCADE"), nullable=False, index=True)
    ride_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    speed_kmh: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    accuracy_meters: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    battery_level: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class VerifiedPlace(Base):
    __tablename__ = "verified_places"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    aliases_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    full_address: Mapped[str] = mapped_column(String(500), nullable=False)
    place_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    district: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    pincode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, index=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    h3_index: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)
    mapbox_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    osm_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    popularity_score: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    verified_trip_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="CURATED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        Index("ix_verified_places_type_city", "place_type", "city"),
        Index("ix_verified_places_h3_verified", "h3_index", "is_verified"),
    )


# =====================================================================
# ENTERPRISE PERSISTENT MODELS (GENUINE SQLALCHEMY DECLARATIVE ENTITIES)
# Replaced placeholder DroppedModelStub with fully mapped ORM classes.
# =====================================================================
from backend.domain.models.extended_models import *
