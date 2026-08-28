"""Exception hierarchy for the SAP DPR submission agent.

Every failure mode the agent can hit gets its own type so the orchestrator can
decide what is retryable, what needs a human, and what should abort the run
before anything is written to SAP.
"""

from __future__ import annotations


class DprAgentError(Exception):
    """Base class for every error raised by this package."""

    #: When True the orchestrator may retry the operation.
    retryable: bool = False


class ConfigError(DprAgentError):
    """The YAML configuration is missing, malformed, or internally inconsistent."""


class CredentialError(DprAgentError):
    """A required credential could not be resolved from its reference."""


class MailError(DprAgentError):
    """Generic Outlook/mail failure."""

    retryable = True


class MailNotFoundError(MailError):
    """No DPR mail matching the search criteria was found in the window."""

    retryable = False


class AttachmentError(MailError):
    """The mail was found but its attachment could not be used."""

    retryable = False


class WorkbookError(DprAgentError):
    """The DPR workbook could not be opened."""


class ParseError(DprAgentError):
    """The workbook was opened but its contents could not be understood."""


class ValidationError(DprAgentError):
    """Parsed data failed a business validation rule."""


class WellMappingError(ValidationError):
    """A well from the workbook has no SAP counterpart."""


class SapError(DprAgentError):
    """Generic SAP GUI scripting failure."""


class SapConnectionError(SapError):
    """Could not attach to or launch a scriptable SAP GUI session."""

    retryable = True


class SapLoginError(SapError):
    """SAP rejected the logon (bad credentials, locked user, wrong client)."""


class SapScriptingDisabledError(SapError):
    """SAP GUI scripting is switched off on the client or the application server."""


class ElementNotFoundError(SapError):
    """A screen element referenced by the field map does not exist on the screen."""


class TransactionError(SapError):
    """The DPR transaction reported an error message."""


class SubmissionRejectedError(TransactionError):
    """SAP refused to save the document; the status bar carried an E/A message."""


class AlreadySubmittedError(DprAgentError):
    """The ledger says this production date was already submitted successfully."""
