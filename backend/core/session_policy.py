"""Shared mobile authentication session lifetime policy."""
from datetime import timedelta

# A mobile session ends 24 hours after sign-in; token rotation does not slide this deadline.
MOBILE_SESSION_LIFETIME = timedelta(hours=24)
