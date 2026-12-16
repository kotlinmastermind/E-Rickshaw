"""Shared mobile authentication session lifetime policy."""
from datetime import timedelta

# Mobile sessions end 60 days after sign-in; refresh rotation does not slide this deadline.
MOBILE_SESSION_LIFETIME = timedelta(days=60)
