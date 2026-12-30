"""
Async-safe wrapper around django-compression-middleware's CompressionMiddleware.

Compresses only the content types that shrink when compressed.
"""

from compression_middleware.middleware import CompressionMiddleware
from django.http import HttpRequest, HttpResponseBase

# Content types to compress, in addition to text/* and the +json and +xml types.
# JPEG, PNG, video, archive, PDF and WOFF data is already compressed.
COMPRESSIBLE_CONTENT_TYPES = frozenset(
    {
        "application/javascript",
        "application/json",
        "application/wasm",
        "application/xml",
        "font/otf",
        "font/ttf",
    }
)


def _is_compressible(content_type: str) -> bool:
    """Return True if data with this Content-Type header value shrinks when compressed."""
    media_type = content_type.partition(";")[0].strip().lower()
    return media_type.startswith("text/") or media_type.endswith(("+json", "+xml")) or media_type in COMPRESSIBLE_CONTENT_TYPES


class AsyncSafeCompressionMiddleware(CompressionMiddleware):  # pylint: disable=too-few-public-methods
    """
    CompressionMiddleware that compresses only text-like responses that are neither async nor byte-range files.

    Images, video, archives and PDFs are sent as they are, which also keeps
    their Content-Length header.

    django-compression-middleware 0.5.0's stream compressors
    (zstd_compress_stream / brotli / gzip) are synchronous generators that
    iterate ``for item in sequence``. Wrapping an async iterator — e.g. the
    file downloads built by frontend.serve_up.build_ranged_response — raises
    ``TypeError: 'async_generator' object is not iterable`` when the ASGI
    handler consumes the response.

    Skipping these responses is correct, not just safe: they are media file
    downloads (images/video/archives) that gain nothing from recompression,
    and compressing a 206 Partial Content body would corrupt Range semantics
    (Content-Range offsets refer to the unencoded file bytes).
    """

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        """
        Compress the response if its content type shrinks and it is not an async stream.

        Args:
            request: The incoming Django request.
            response: The outgoing response, possibly streaming.

        Returns:
            The response untouched when it is an async streaming response, offers
            byte ranges, or its content type does not shrink, otherwise whatever CompressionMiddleware.process_response returns
            (the response, compressed when the client and content allow it).
        """
        if getattr(response, "streaming", False) and getattr(response, "is_async", False):
            return response
        if response.has_header("Accept-Ranges"):
            return response
        if not _is_compressible(response.get("Content-Type", "")):
            return response
        return super().process_response(request, response)
