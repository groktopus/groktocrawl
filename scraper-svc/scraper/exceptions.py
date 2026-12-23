"""Custom exception hierarchy for the GroktoCrawl scraper service.

Mirrors the agent-svc exception hierarchy so both services produce
consistent JSON error responses.
"""


class GroktoCrawlError(Exception):
    """Base exception for all GroktoCrawl scraper errors."""

    status_code: int = 500
    error_code: str = "INTERNAL_ERROR"
    detail: str = "An unexpected error occurred"
    details: dict | None = None

    def __init__(self, detail: str | None = None, details: dict | None = None):
        if detail is not None:
            self.detail = detail
        if details is not None:
            self.details = details
        super().__init__(self.detail)


class NotFoundError(GroktoCrawlError):
    status_code = 404
    error_code = "NOT_FOUND"
    detail = "Resource not found"


class InvalidRequestError(GroktoCrawlError):
    status_code = 400
    error_code = "INVALID_REQUEST"
    detail = "Invalid request"


class PrivateURLBlockedError(InvalidRequestError):
    error_code = "PRIVATE_URL_BLOCKED"
    detail = "Private or internal URL"


class SourceResponseLimitError(GroktoCrawlError):
    status_code = 413
    error_code = "SOURCE_RESPONSE_TOO_LARGE"
    detail = "The source proxy returned more text than the configured limit"


class DestinationValidationUnavailableError(GroktoCrawlError):
    status_code = 503
    error_code = "SOURCE_DESTINATION_VALIDATION_UNAVAILABLE"
    detail = "Source destination validation is temporarily unavailable"


class ScrapeError(GroktoCrawlError):
    status_code = 502
    error_code = "SCRAPE_FAILED"
    detail = "Scrape failed"


class CaptchaError(GroktoCrawlError):
    status_code = 502
    error_code = "CAPTCHA_UNRESOLVED"
    detail = "CAPTCHA challenge could not be resolved"


class BarrierDetectedError(GroktoCrawlError):
    status_code = 502
    error_code = "BARRIER_DETECTED"
    detail = "Barrier or challenge content could not be resolved"


class BrowserError(GroktoCrawlError):
    status_code = 502
    error_code = "BROWSER_ERROR"
    detail = "Browser service error"


class UpstreamError(GroktoCrawlError):
    status_code = 502
    error_code = "UPSTREAM_ERROR"
    detail = "Upstream service error"


class SearchError(GroktoCrawlError):
    status_code = 502
    error_code = "SEARCH_ERROR"
    detail = "Search failed"
