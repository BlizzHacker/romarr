"""Unified PC storefront authentication, library discovery, installation, and launching."""
from __future__ import annotations

from .base import StoreGame, StorefrontProvider
from .manager import StorefrontManager
from .vault import CredentialVault

__all__ = ["CredentialVault", "StoreGame", "StorefrontManager", "StorefrontProvider"]
