"""Shared, bounded, revision-aware archive service for EPUB MetaManager.

Provides unified container identification, security policy enforcement, lazy/hybrid
resource access, optional isolated libarchive/bsdtar support for CB7/CBR, and
lossless comic archive conversion with independent ordered digest verification.
"""

from .backends import open_archive, probe_optional_archive_backend
from .converter import (
    BatchConversionItem,
    BatchConversionPlan,
    ConversionResult,
    NON_PRESERVED_CONTAINER_NOTES,
    SUPPORTED_CONVERSION_TARGETS,
    convert_archive,
    convert_archive_batch,
    plan_archive_batch,
)
from .model import (
    ArchiveCapabilities,
    ArchiveDiagnostic,
    ArchiveEntry,
    ArchiveHandle,
    DEFAULT_CACHE,
    RevisionBoundedCache,
)
from .policy import (
    ArchiveBackendUnavailableError,
    ArchiveCancelledError,
    ArchiveEncryptedError,
    ArchiveError,
    ArchiveLimitError,
    ArchiveLimits,
    ArchiveSecurityError,
    ArchiveUnsupportedError,
    DEFAULT_LIMITS,
    canonical_collision_key,
    detect_container_signature,
    detect_rar_flags,
    hash_stream_bounded,
    read_compressed_stream_bounded,
    read_stream_bounded,
    validate_entry_path,
)
from .session import ArchiveSession, SessionStats, open_archive_session

__all__ = [
    'ArchiveBackendUnavailableError',
    'ArchiveCancelledError',
    'ArchiveCapabilities',
    'ArchiveDiagnostic',
    'ArchiveEncryptedError',
    'ArchiveEntry',
    'ArchiveError',
    'ArchiveHandle',
    'ArchiveLimitError',
    'ArchiveLimits',
    'ArchiveSecurityError',
    'ArchiveSession',
    'ArchiveUnsupportedError',
    'BatchConversionItem',
    'BatchConversionPlan',
    'ConversionResult',
    'DEFAULT_CACHE',
    'DEFAULT_LIMITS',
    'NON_PRESERVED_CONTAINER_NOTES',
    'RevisionBoundedCache',
    'SUPPORTED_CONVERSION_TARGETS',
    'SessionStats',
    'canonical_collision_key',
    'convert_archive',
    'convert_archive_batch',
    'detect_container_signature',
    'detect_rar_flags',
    'hash_stream_bounded',
    'open_archive',
    'open_archive_session',
    'plan_archive_batch',
    'probe_optional_archive_backend',
    'read_compressed_stream_bounded',
    'read_stream_bounded',
    'validate_entry_path',
]
