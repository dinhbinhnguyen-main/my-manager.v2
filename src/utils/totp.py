"""TOTP 2FA generator helper."""

import pyotp


def get_totp(raw_secret: str) -> str:
    """Computes current 6-digit TOTP code from a base32 secret string."""
    clean_secret = str(raw_secret or "").replace(" ", "").strip().upper()
    if not clean_secret:
        raise ValueError("Secret key cannot be empty.")
    return pyotp.TOTP(clean_secret).now()


__all__ = ["get_totp"]
