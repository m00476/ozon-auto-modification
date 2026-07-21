"""Cycle-free failure taxonomy for controlled Ozon submissions."""


class SubmissionRejected(RuntimeError):
    """Ozon explicitly rejected one item's request."""


class SafePreflightTemporaryError(RuntimeError):
    """A temporary failure occurred before any real replay began."""


class SubmissionContractChanged(RuntimeError):
    """The approved Seller write contract can no longer be proven."""


class FatalSubmissionError(RuntimeError):
    """The account-owned submission environment cannot continue safely."""


class SubmissionPageCleanupError(FatalSubmissionError):
    """A dedicated submission page could not be retired safely."""
