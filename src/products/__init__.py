"""CRM product synchronization, image caching/watermarking, and formatting."""

from src.products.crm_service import CRMProductService
from src.products.formatter import format_product_summary

V1DatabaseBridge = CRMProductService

__all__ = ["CRMProductService", "V1DatabaseBridge", "format_product_summary"]
