"""Backward-compatible re-export shim; use `src.products.CRMProductService` directly."""

from src.products import CRMProductService, V1DatabaseBridge

__all__ = ["CRMProductService", "V1DatabaseBridge"]
