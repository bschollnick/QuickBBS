"""QuickBBS custom middleware."""

from .compression import AsyncSafeCompressionMiddleware

__all__ = ["AsyncSafeCompressionMiddleware"]
