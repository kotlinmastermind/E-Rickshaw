"""Fail-closed, shared provider-backed driver safety eligibility rules."""
from sqlalchemy import false, func

from backend.domain.models import DriverProfile

VERIFIED_BACKGROUND_STATUSES = frozenset({"VERIFIED", "VERIFIED_POLICE_CLEARED"})

# Intentionally disabled until real provider adapters, credentials, signed
# callbacks, and auditable verification evidence are implemented and deployed.
IDENTITY_PROVIDER_CONFIGURED = False
BACKGROUND_PROVIDER_CONFIGURED = False


def driver_safety_eligibility_filters():
    """SQL predicates required before a driver can receive or accept a ride."""
    if not IDENTITY_PROVIDER_CONFIGURED or not BACKGROUND_PROVIDER_CONFIGURED:
        return (false(),)
    return (
        DriverProfile.identity_verified.is_(True),
        DriverProfile.identity_reverification_due.is_(False),
        func.upper(DriverProfile.background_check_status).in_(VERIFIED_BACKGROUND_STATUSES),
    )


def is_driver_safety_verified(driver: DriverProfile) -> bool:
    """In-memory equivalent of the provider-backed dispatch safety gate."""
    return bool(
        IDENTITY_PROVIDER_CONFIGURED
        and BACKGROUND_PROVIDER_CONFIGURED
        and driver
        and driver.identity_verified is True
        and driver.identity_reverification_due is False
        and str(driver.background_check_status or "").strip().upper()
        in VERIFIED_BACKGROUND_STATUSES
    )
