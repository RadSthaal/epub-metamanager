"""Structured rotating application logging with automatic credential redaction."""
import logging, os, sys, threading, traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from credentials import redact_secrets

_CONFIGURED = False
_LOG_DIR = None
_LOG_FILE = None
_SECRETS_PROVIDER = None


class _SafeFormatter(logging.Formatter):
    def format(self, record):
        try:
            extras = list(_SECRETS_PROVIDER() or ()) if callable(_SECRETS_PROVIDER) else []
            return redact_secrets(super().format(record), extras)
        except Exception:
            return '[log record withheld]'


class _RedactingFilter(logging.Filter):
    def filter(self, record):
        extras = []
        if callable(_SECRETS_PROVIDER):
            try:
                extras = list(_SECRETS_PROVIDER() or [])
            except Exception:
                extras = []
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)
        cleaned = redact_secrets(formatted, extras)
        # Defense-in-depth scrubbing of personal user directories and URL query strings.
        import re
        cleaned = re.sub(r'[A-Za-z]:\\Users\\[^\\\s\'"]+', r'<HOME>', cleaned)
        cleaned = re.sub(r'/Users/[^/\s\'"]+', r'<HOME>', cleaned)
        cleaned = re.sub(r'/home/[^/\s\'"]+', r'<HOME>', cleaned)
        cleaned = re.sub(r'(https?://[^\s?\'"<>]+)\?[^\s\'"<>]+', r'\1?[REDACTED]', cleaned, flags=re.I)
        record.msg = cleaned
        record.args = ()
        return True


def log_dir(base_config_dir=None):
    if base_config_dir is not None:
        return Path(base_config_dir) / 'logs'
    if _LOG_DIR is not None:
        return _LOG_DIR
    from epub_metadata import config_dir
    return config_dir() / 'logs'


def log_file_path():
    return _LOG_FILE


def setup_logging(base_config_dir=None, level=logging.INFO, secrets_provider=None):
    """Initialize rotating per-user log file safely; never prevents startup if disk is unwritable."""
    global _CONFIGURED, _LOG_DIR, _LOG_FILE, _SECRETS_PROVIDER
    if secrets_provider is not None:
        _SECRETS_PROVIDER = secrets_provider
    ldir = log_dir(base_config_dir)
    root_log = logging.getLogger('epub_editor')
    root_log.setLevel(level)
    if _CONFIGURED and _LOG_DIR == ldir:
        return root_log
    # Close old file handlers if reconfiguring to a new directory (e.g. in tests)
    for h in list(root_log.handlers):
        root_log.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    _LOG_DIR = ldir
    _LOG_FILE = None
    filt = _RedactingFilter()
    try:
        ldir.mkdir(parents=True, exist_ok=True)
        lf = ldir / 'app.log'
        fh = RotatingFileHandler(str(lf), maxBytes=1_048_576, backupCount=3, encoding='utf-8')
        fh.setFormatter(_SafeFormatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s'))
        fh.addFilter(filt)
        root_log.addHandler(fh)
        _LOG_FILE = lf
    except OSError:
        root_log.addHandler(logging.NullHandler())

    def _excepthook(exc_type, exc_val, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_val, exc_tb)
            return
        tb = redact_secrets(''.join(traceback.format_exception(exc_type, exc_val, exc_tb)))
        root_log.error('Unhandled exception:\n%s', tb)

    def _thread_excepthook(args):
        if issubclass(args.exc_type, SystemExit):
            return
        tb = redact_secrets(''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        root_log.error('Unhandled thread exception (%s):\n%s', getattr(args.thread, 'name', '?'), tb)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    _CONFIGURED = True
    return root_log


def get_logger(name='epub_editor'):
    return logging.getLogger(f'epub_editor.{name}' if not name.startswith('epub_editor') else name)
