"""Cross-platform API credential storage with optional AES-256-GCM + Scrypt encryption.

Local encryption protects credentials at rest on disk, but does not protect against
malware or an attacker with access to the running, unlocked application.
"""
import base64, json, os, re
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from epub_metadata import config_path

MODES = ('session', 'plaintext', 'pin', 'password')
ENCRYPTED_MODES = ('pin', 'password')
MODE_RANK = {'session': 0, 'plaintext': 1, 'pin': 2, 'password': 3}
FORMAT_VERSION = 1

# Memory-hard Scrypt parameters (32 MiB) and safe validation bounds for untrusted files
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
KEY_LEN = 32
SALT_LEN = 16
NONCE_LEN = 12

MIN_SCRYPT_N, MAX_SCRYPT_N = 2 ** 12, 2 ** 17
MIN_SCRYPT_R, MAX_SCRYPT_R = 1, 16
MIN_SCRYPT_P, MAX_SCRYPT_P = 1, 8


class CredentialError(Exception):
    pass


class InvalidSecretError(CredentialError):
    pass


class CorruptCredentialsError(CredentialError):
    pass


class CredentialsLockedError(CredentialError):
    pass


def validate_pin(pin):
    """PIN must be 4-12 ASCII digits, preserving leading zeros."""
    if not isinstance(pin, str) or not re.fullmatch(r'[0-9]{4,12}', pin):
        raise ValueError('PIN must be 4 to 12 ASCII digits (0-9).')
    return pin


def validate_password(password):
    """Password must be at least 12 characters; Unicode, spaces, and symbols allowed."""
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError('Password must be at least 12 characters long.')
    return password


def password_guidance(password):
    """Return concise length and basic strength guidance without rigid composition rules."""
    n = len(password or '')
    if n == 0:
        return 'Enter a unique password or passphrase (12+ characters).'
    if n < 12:
        return f'{n} chars — needs at least 12 characters.'
    if n < 16:
        return f'{n} chars — acceptable; a longer unique passphrase is stronger.'
    return f'{n} chars — good length (ensure it is unique and unpredictable).'


def redact_secrets(text, secrets=None):
    """Redact API keys, Bearer tokens, and explicit secret values from text/URLs."""
    s = str(text or '')
    s = re.sub(r'((?:^|[?&\s,;(\'"])(?:api_?key|key|access_?token|token)\s*[=:]\s*)[^&\s\'"\],)]+', r'\1[REDACTED]', s, flags=re.I)
    s = re.sub(r'(Authorization["\']?\s*[:=]\s*["\']?(?:Bearer\s+)?)[^\s,\'"}\]]+', r'\1[REDACTED]', s, flags=re.I)
    s = re.sub(r'(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}', r'\1[REDACTED]', s, flags=re.I)
    for sec in secrets or ():
        if sec and len(sec) >= 4:
            s = s.replace(sec, '[REDACTED]')
    return s


def _aad_bytes(version, auth_type, scrypt_params):
    meta = {'version': version, 'auth_type': auth_type, 'kdf': 'scrypt', 'scrypt': scrypt_params}
    return json.dumps(meta, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _validate_envelope(env):
    if not isinstance(env, dict):
        raise CorruptCredentialsError('Encrypted credentials file is not a JSON object.')
    if env.get('version') != FORMAT_VERSION:
        raise CorruptCredentialsError(f'Unsupported credentials format version: {env.get("version")}')
    auth_type = env.get('auth_type')
    if auth_type not in ENCRYPTED_MODES:
        raise CorruptCredentialsError('Invalid authentication type in credentials file.')
    if env.get('kdf') != 'scrypt':
        raise CorruptCredentialsError('Unsupported key derivation function.')
    sp = env.get('scrypt')
    if not isinstance(sp, dict):
        raise CorruptCredentialsError('Missing Scrypt parameters.')
    n, r, p = sp.get('n'), sp.get('r'), sp.get('p')
    if not (isinstance(n, int) and isinstance(r, int) and isinstance(p, int)):
        raise CorruptCredentialsError('Non-integer Scrypt parameters.')
    if not (MIN_SCRYPT_N <= n <= MAX_SCRYPT_N and (n & (n - 1)) == 0):
        raise CorruptCredentialsError('Scrypt N parameter is out of safe bounds.')
    if not (MIN_SCRYPT_R <= r <= MAX_SCRYPT_R and MIN_SCRYPT_P <= p <= MAX_SCRYPT_P):
        raise CorruptCredentialsError('Scrypt r/p parameters are out of safe bounds.')
    try:
        salt = base64.b64decode(env['salt'], validate=True)
        nonce = base64.b64decode(env['nonce'], validate=True)
        ct = base64.b64decode(env['ciphertext'], validate=True)
    except Exception as e:
        raise CorruptCredentialsError('Malformed base64 fields in credentials file.') from e
    if not (16 <= len(salt) <= 64) or len(nonce) != NONCE_LEN or len(ct) < 16:
        raise CorruptCredentialsError('Invalid salt, nonce, or ciphertext length.')
    return auth_type, {'n': n, 'r': r, 'p': p}, salt, nonce, ct


def _derive_key(secret, salt, scrypt_params):
    kdf = Scrypt(salt=salt, length=KEY_LEN, n=scrypt_params['n'], r=scrypt_params['r'], p=scrypt_params['p'])
    return kdf.derive(secret.encode('utf-8'))


def encrypt_payload(creds_dict, secret, auth_type, scrypt_n=SCRYPT_N):
    if auth_type == 'pin':
        validate_pin(secret)
    elif auth_type == 'password':
        validate_password(secret)
    else:
        raise ValueError(f'Not an encrypted mode: {auth_type}')
    sp = {'n': scrypt_n, 'r': SCRYPT_R, 'p': SCRYPT_P}
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(secret, salt, sp)
    aad = _aad_bytes(FORMAT_VERSION, auth_type, sp)
    pt = json.dumps({'version': FORMAT_VERSION, 'credentials': creds_dict}, ensure_ascii=False).encode('utf-8')
    ct = AESGCM(key).encrypt(nonce, pt, aad)
    return {
        'version': FORMAT_VERSION,
        'auth_type': auth_type,
        'kdf': 'scrypt',
        'scrypt': sp,
        'salt': base64.b64encode(salt).decode('ascii'),
        'nonce': base64.b64encode(nonce).decode('ascii'),
        'ciphertext': base64.b64encode(ct).decode('ascii'),
    }


def decrypt_payload(env, secret):
    auth_type, sp, salt, nonce, ct = _validate_envelope(env)
    if not isinstance(secret, str) or not secret:
        raise InvalidSecretError('Secret cannot be empty.')
    key = _derive_key(secret, salt, sp)
    aad = _aad_bytes(FORMAT_VERSION, auth_type, sp)
    try:
        pt = AESGCM(key).decrypt(nonce, ct, aad)
    except InvalidTag as e:
        raise InvalidSecretError('Incorrect PIN/password or corrupted credentials file.') from e
    try:
        data = json.loads(pt.decode('utf-8'))
        creds = data.get('credentials')
        if not isinstance(creds, dict):
            raise ValueError('Missing credentials object')
        return {str(k): str(v) for k, v in creds.items() if v}
    except Exception as e:
        raise CorruptCredentialsError('Decrypted payload is malformed.') from e


class CredentialConflictError(CredentialError):
    """Raised when concurrent credential updates conflict on the same key or encrypted store."""


def _atomic_write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    from persistence import sibling
    with sibling(path, 'credentials') as tmp:
        with tmp.open('w', encoding='utf-8') as stream:
            json.dump(obj, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)


class CredentialStore:
    """Manages API credentials across session, plaintext, PIN, and password modes."""
    def __init__(self, config_dir=None, mode='session', scrypt_n=SCRYPT_N):
        self.dir = Path(config_dir) if config_dir else config_path().parent
        self.enc_path = self.dir / 'credentials.enc'
        self.plain_path = self.dir / 'credentials.json'
        self._scrypt_n = scrypt_n
        self.mode = mode if mode in MODES else 'session'
        self._creds = {}
        self._base_creds = {}
        self._disk_snapshot = None
        self._unlocked = False
        self._sync_from_disk()

    def _read_snapshot(self, path):
        if not path.exists():
            return None
        from persistence import Snapshot
        return Snapshot.read(path)

    def _sync_from_disk(self):
        """Detect active credential files on disk and initialize unlocked state."""
        if self.enc_path.exists():
            auth_type = self.stored_auth_type()
            if auth_type in ENCRYPTED_MODES:
                self.mode = auth_type
            self._creds = {}
            self._base_creds = {}
            self._disk_snapshot = self._read_snapshot(self.enc_path)
            self._unlocked = False
        elif self.plain_path.exists():
            self.mode = 'plaintext'
            try:
                self._disk_snapshot = self._read_snapshot(self.plain_path)
                data = json.loads(self.plain_path.read_text('utf-8'))
                raw = data.get('credentials', data) if isinstance(data, dict) else {}
                self._creds = {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v}
            except (OSError, ValueError):
                self._creds = {}
                self._disk_snapshot = None
            self._base_creds = dict(self._creds)
            self._unlocked = True
        else:
            if self.mode not in ('session', 'plaintext'):
                self.mode = 'session'
            self._creds = {}
            self._base_creds = {}
            self._disk_snapshot = None
            self._unlocked = True

    def stored_auth_type(self):
        """Read auth_type ('pin' or 'password') from credentials.enc without decrypting."""
        if not self.enc_path.exists():
            return None
        try:
            env = json.loads(self.enc_path.read_text('utf-8'))
            auth_type, _, _, _, _ = _validate_envelope(env)
            return auth_type
        except (OSError, ValueError, CorruptCredentialsError):
            return None

    @property
    def is_encrypted(self):
        return self.mode in ENCRYPTED_MODES and self.enc_path.exists()

    @property
    def is_locked(self):
        return self.is_encrypted and not self._unlocked

    def has_credentials(self):
        return bool(self._creds) or self.is_encrypted

    def get(self, provider_id):
        if self.is_locked:
            raise CredentialsLockedError('Credentials are locked.')
        return self._creds.get(provider_id, '')

    def all_secrets(self):
        return [v for v in self._creds.values() if v]

    def _merge_disjoint_or_conflict(self, disk_creds, cleaned):
        """Apply our intended per-key delta onto newer disk_creds, or raise CredentialConflictError on same-key conflict."""
        base = self._base_creds
        changed_or_added = {k: v for k, v in cleaned.items() if base.get(k) != v}
        removed = {k for k in base if k not in cleaned}
        touched = set(changed_or_added) | removed
        for k in touched:
            if disk_creds.get(k) != base.get(k) and disk_creds.get(k) != cleaned.get(k):
                raise CredentialConflictError(
                    f'Credential "{k}" was modified concurrently by another instance; reload settings before saving.'
                )
        merged = dict(disk_creds)
        for k in removed:
            merged.pop(k, None)
        merged.update(changed_or_added)
        return merged

    def set_credentials(self, creds_dict, secret=None):
        """Update credentials in current mode with cross-process locking and revision/conflict checks."""
        cleaned = {str(k): str(v).strip() for k, v in creds_dict.items() if str(v or '').strip()}
        if self.mode == 'session':
            self._creds = cleaned
            self._base_creds = dict(cleaned)
            self._unlocked = True
            return
        from persistence import directory_lock
        self.dir.mkdir(parents=True, exist_ok=True)
        with directory_lock(self.dir):
            if self.mode == 'plaintext':
                cur_snap = self._read_snapshot(self.plain_path)
                to_write = cleaned
                if cur_snap != self._disk_snapshot:
                    if cur_snap is not None:
                        try:
                            data = json.loads(self.plain_path.read_text('utf-8'))
                            raw = data.get('credentials', data) if isinstance(data, dict) else {}
                            disk_creds = {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v}
                        except (OSError, ValueError) as e:
                            raise CredentialConflictError(f'Concurrent credential file is unreadable: {e}') from e
                        to_write = self._merge_disjoint_or_conflict(disk_creds, cleaned)
                    elif self._disk_snapshot is not None:
                        raise CredentialConflictError('Credentials file was removed concurrently by another instance.')
                _atomic_write_json(self.plain_path, {'version': FORMAT_VERSION, 'credentials': to_write})
                self._disk_snapshot = self._read_snapshot(self.plain_path)
                self._creds = dict(to_write)
                self._base_creds = dict(to_write)
                self._unlocked = True
                return
            if self.mode in ENCRYPTED_MODES:
                if secret is None:
                    raise InvalidSecretError('PIN or password is required to save encrypted credentials.')
                cur_snap = self._read_snapshot(self.enc_path)
                to_write = cleaned
                if cur_snap != self._disk_snapshot:
                    if cur_snap is not None:
                        try:
                            disk_env = json.loads(self.enc_path.read_text('utf-8'))
                            disk_creds = decrypt_payload(disk_env, secret)
                        except Exception as e:
                            raise CredentialConflictError(
                                'Encrypted credentials were updated concurrently by another instance; reload before saving.'
                            ) from e
                        to_write = self._merge_disjoint_or_conflict(disk_creds, cleaned)
                    elif self._disk_snapshot is not None:
                        raise CredentialConflictError('Encrypted credentials file was removed concurrently by another instance.')
                env = encrypt_payload(to_write, secret, self.mode, scrypt_n=self._scrypt_n)
                # Verify round-trip before replacing active file
                if decrypt_payload(env, secret) != to_write:
                    raise CredentialError('Verification of encrypted credentials failed.')
                _atomic_write_json(self.enc_path, env)
                self._disk_snapshot = self._read_snapshot(self.enc_path)
                self._creds = dict(to_write)
                self._base_creds = dict(to_write)
                self._unlocked = True

    def unlock(self, secret):
        """Decrypt credentials.enc into memory. Never modifies or deletes file on failure."""
        if not self.enc_path.exists():
            self._unlocked = True
            return dict(self._creds)
        try:
            snap = self._read_snapshot(self.enc_path)
            env = json.loads(self.enc_path.read_text('utf-8'))
        except (OSError, ValueError) as e:
            raise CorruptCredentialsError(f'Cannot read credentials file: {e}') from e
        creds = decrypt_payload(env, secret)
        self._disk_snapshot = snap
        self._creds = creds
        self._base_creds = dict(creds)
        self._unlocked = True
        return dict(self._creds)

    def lock(self):
        """Discard in-memory decrypted credentials; keep encrypted file intact."""
        if self.is_encrypted:
            self._creds.clear()
            self._creds = {}
            self._unlocked = False

    def verify_current_secret(self, current_secret):
        """Authenticate against credentials.enc before security-level changes or secret rotation."""
        if not self.is_encrypted:
            return True
        self.unlock(current_secret)
        return True

    def change_secret(self, current_secret, new_secret):
        """Change PIN or Password while keeping the same encrypted mode."""
        if self.mode not in ENCRYPTED_MODES:
            raise CredentialError('Current mode is not encrypted.')
        from persistence import directory_lock
        self.dir.mkdir(parents=True, exist_ok=True)
        with directory_lock(self.dir):
            if self.enc_path.exists():
                self.unlock(current_secret)
            env = encrypt_payload(self._creds, new_secret, self.mode, scrypt_n=self._scrypt_n)
            if decrypt_payload(env, new_secret) != self._creds:
                raise CredentialError('Verification of new encrypted credentials failed.')
            _atomic_write_json(self.enc_path, env)
            self._disk_snapshot = self._read_snapshot(self.enc_path)
            self._base_creds = dict(self._creds)
            self._unlocked = True

    def migrate(self, target_mode, current_secret=None, new_secret=None, creds_override=None):
        """Safely migrate between any of the four modes: session, plaintext, pin, password."""
        if target_mode not in MODES:
            raise ValueError(f'Unknown mode: {target_mode}')
        from persistence import directory_lock
        self.dir.mkdir(parents=True, exist_ok=True)
        with directory_lock(self.dir):
            # Authenticate if leaving an existing encrypted store
            if self.enc_path.exists():
                if not current_secret:
                    raise InvalidSecretError('Current PIN or password is required to change security level.')
                self.unlock(current_secret)
            creds = dict(self._creds if creds_override is None else creds_override)
            creds = {str(k): str(v).strip() for k, v in creds.items() if str(v or '').strip()}

            if target_mode in ENCRYPTED_MODES:
                env = encrypt_payload(creds, new_secret, target_mode, scrypt_n=self._scrypt_n)
                # Verify decryption succeeds before committing and removing old storage
                if decrypt_payload(env, new_secret) != creds:
                    raise CredentialError('Encrypted migration verification failed.')
                _atomic_write_json(self.enc_path, env)
                if self.plain_path.exists():
                    self.plain_path.unlink()
                self.mode = target_mode
                self._disk_snapshot = self._read_snapshot(self.enc_path)
                self._creds = creds
                self._base_creds = dict(creds)
                self._unlocked = True
            elif target_mode == 'plaintext':
                _atomic_write_json(self.plain_path, {'version': FORMAT_VERSION, 'credentials': creds})
                if self.enc_path.exists():
                    self.enc_path.unlink()
                self.mode = target_mode
                self._disk_snapshot = self._read_snapshot(self.plain_path)
                self._creds = creds
                self._base_creds = dict(creds)
                self._unlocked = True
            elif target_mode == 'session':
                if self.enc_path.exists():
                    self.enc_path.unlink()
                if self.plain_path.exists():
                    self.plain_path.unlink()
                self.mode = 'session'
                self._disk_snapshot = None
                self._creds = creds
                self._base_creds = dict(creds)
                self._unlocked = True

    def reset(self):
        """Delete stored credential files and return to Session Only mode. Does not touch other files."""
        from persistence import directory_lock
        self.dir.mkdir(parents=True, exist_ok=True)
        with directory_lock(self.dir):
            for p in (self.enc_path, self.plain_path):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
            self._creds.clear()
            self._creds = {}
            self._base_creds = {}
            self._disk_snapshot = None
            self.mode = 'session'
            self._unlocked = True

    def migrate_legacy_settings(self, settings):
        """Move any legacy plaintext keys out of settings.json into this store and strip them from settings."""
        legacy = {}
        for s_key, p_id in (('google_books_api_key', 'googlebooks'), ('hardcover_api_token', 'hardcover')):
            val = settings.pop(s_key, None)
            if isinstance(val, str) and val.strip():
                legacy[p_id] = val.strip()
        if legacy and not self.enc_path.exists() and not self.plain_path.exists():
            # Keep in session by default (never silently persist plaintext) unless already plaintext
            self._creds.update(legacy)
            return True
        return bool(legacy)
