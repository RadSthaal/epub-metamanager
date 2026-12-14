import io, json, sys, urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import credentials as cr
from epub_metadata import Book
from genres import GenreCatalog
from providers import (GoogleBooksProvider, HardcoverProvider, OpenLibraryProvider, PROVIDER_GUIDES, ProviderManager,
                       STATUS_AUTH_REQ, STATUS_DENIED, STATUS_DISABLED, STATUS_INVALID, STATUS_LOCKED, STATUS_NETWORK,
                       STATUS_OK, STATUS_QUOTA, STATUS_RATE, STATUS_READY)

# Use minimum valid Scrypt N (2**12) in unit tests for fast execution while testing full Scrypt+AES-256-GCM path
TEST_N = cr.MIN_SCRYPT_N
DUMMY_CREDS = {'googlebooks': 'DUMMY_GB_KEY_12345', 'hardcover': 'DUMMY_HC_TOKEN_67890'}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_session_only_default_never_persists(tmp_path):
    store = cr.CredentialStore(tmp_path, mode='session', scrypt_n=TEST_N)
    store.set_credentials(DUMMY_CREDS)
    assert store.get('googlebooks') == DUMMY_CREDS['googlebooks']
    assert not store.enc_path.exists() and not store.plain_path.exists()
    # Restart -> empty
    store2 = cr.CredentialStore(tmp_path, mode='session', scrypt_n=TEST_N)
    assert store2.get('googlebooks') == ''


def test_plaintext_storage_separate_file(tmp_path):
    store = cr.CredentialStore(tmp_path, mode='plaintext', scrypt_n=TEST_N)
    store.set_credentials(DUMMY_CREDS)
    assert store.plain_path.exists() and not store.enc_path.exists()
    store2 = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    assert store2.mode == 'plaintext' and store2.get('hardcover') == DUMMY_CREDS['hardcover']


def test_pin_validation_and_leading_zeros(tmp_path):
    for bad in ('', '123', '1234567890123', '12ab', '12 34', '٠١٢٣'):
        with pytest.raises(ValueError):
            cr.validate_pin(bad)
    assert cr.validate_pin('00042') == '00042'
    store = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    store.migrate('pin', new_secret='00042', creds_override=DUMMY_CREDS)
    assert store.enc_path.exists() and store.stored_auth_type() == 'pin'
    # Secret must never appear on disk
    raw = store.enc_path.read_text('utf-8')
    assert '00042' not in raw and DUMMY_CREDS['googlebooks'] not in raw

    store2 = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    assert store2.is_locked and store2.stored_auth_type() == 'pin'
    with pytest.raises(cr.InvalidSecretError):
        store2.unlock('42')  # leading zeros matter!
    store2.unlock('00042')
    assert store2.get('googlebooks') == DUMMY_CREDS['googlebooks']


def test_password_validation_and_unicode(tmp_path):
    with pytest.raises(ValueError):
        cr.validate_password('short11char')
    uni_pw = 'låst lösenord 📚 med mellanslag!'
    assert cr.validate_password(uni_pw) == uni_pw
    store = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    store.migrate('password', new_secret=uni_pw, creds_override=DUMMY_CREDS)
    store2 = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    assert store2.stored_auth_type() == 'password'
    store2.unlock(uni_pw)
    assert store2.get('hardcover') == DUMMY_CREDS['hardcover']


def test_random_salts_and_nonces():
    e1 = cr.encrypt_payload(DUMMY_CREDS, '01234567', 'pin', scrypt_n=TEST_N)
    e2 = cr.encrypt_payload(DUMMY_CREDS, '01234567', 'pin', scrypt_n=TEST_N)
    assert e1['salt'] != e2['salt']
    assert e1['nonce'] != e2['nonce']
    assert e1['ciphertext'] != e2['ciphertext']


def test_wrong_secret_and_corrupted_ciphertext_never_overwrite(tmp_path):
    store = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    store.migrate('pin', new_secret='98765432', creds_override=DUMMY_CREDS)
    orig_bytes = store.enc_path.read_bytes()

    store2 = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    for _ in range(3):
        with pytest.raises(cr.InvalidSecretError):
            store2.unlock('11111111')
    assert store2.enc_path.read_bytes() == orig_bytes  # never overwritten or deleted

    # Tamper with authenticated metadata (auth_type) -> GCM tag fails
    env = json.loads(orig_bytes.decode('utf-8'))
    env['auth_type'] = 'password'
    store.enc_path.write_text(json.dumps(env), 'utf-8')
    with pytest.raises(cr.InvalidSecretError):
        cr.CredentialStore(tmp_path, scrypt_n=TEST_N).unlock('98765432')

    # Corrupt ciphertext
    env = json.loads(orig_bytes.decode('utf-8'))
    env['ciphertext'] = 'AAAA' + env['ciphertext'][4:]
    store.enc_path.write_text(json.dumps(env), 'utf-8')
    with pytest.raises(cr.InvalidSecretError):
        cr.CredentialStore(tmp_path, scrypt_n=TEST_N).unlock('98765432')


def test_malformed_encryption_parameters_rejected_before_kdf():
    base = cr.encrypt_payload(DUMMY_CREDS, '01234567', 'pin', scrypt_n=TEST_N)
    bad_cases = [
        {**base, 'version': 99},
        {**base, 'auth_type': 'plaintext'},
        {**base, 'kdf': 'md5'},
        {**base, 'scrypt': {'n': 2 ** 30, 'r': 8, 'p': 1}},  # DoS N rejected immediately
        {**base, 'scrypt': {'n': 5000, 'r': 8, 'p': 1}},     # non power-of-2
        {**base, 'scrypt': {'n': TEST_N, 'r': 99, 'p': 1}},
        {**base, 'nonce': 'AAAA'},
        {**base, 'salt': 'AAAA'},
    ]
    for env in bad_cases:
        with pytest.raises(cr.CorruptCredentialsError):
            cr.decrypt_payload(env, '01234567')


def test_change_secret_and_all_mode_migrations(tmp_path):
    store = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    # Session -> Plaintext
    store.migrate('plaintext', creds_override=DUMMY_CREDS)
    assert store.plain_path.exists() and not store.enc_path.exists()

    # Plaintext -> PIN (plaintext file removed)
    store.migrate('pin', new_secret='00778899')
    assert store.enc_path.exists() and not store.plain_path.exists() and store.mode == 'pin'

    # Change PIN
    store.change_secret('00778899', '11223344')
    store.lock()
    with pytest.raises(cr.InvalidSecretError):
        store.unlock('00778899')
    store.unlock('11223344')
    assert store.get('googlebooks') == DUMMY_CREDS['googlebooks']

    # PIN -> Password
    store.migrate('password', current_secret='11223344', new_secret='my strong unicode passphrase!')
    assert store.stored_auth_type() == 'password' and store.mode == 'password'

    # Failed migration (wrong current secret) leaves existing store intact
    before = store.enc_path.read_bytes()
    with pytest.raises(cr.InvalidSecretError):
        store.migrate('plaintext', current_secret='wrong-password')
    assert store.enc_path.read_bytes() == before and store.mode == 'password'

    # Password -> PIN
    store.migrate('pin', current_secret='my strong unicode passphrase!', new_secret='44556677')
    assert store.stored_auth_type() == 'pin'

    # PIN -> Plaintext
    store.migrate('plaintext', current_secret='44556677')
    assert store.plain_path.exists() and not store.enc_path.exists()

    # Plaintext -> Session Only
    store.migrate('session')
    assert not store.plain_path.exists() and not store.enc_path.exists()
    assert store.get('googlebooks') == DUMMY_CREDS['googlebooks']  # still in memory this session


def test_lock_unlock_and_reset_preserves_other_files(tmp_path):
    from test_metadata import EPUB2, make_epub
    epub_p = make_epub(tmp_path / 'book.epub', EPUB2)
    cat = GenreCatalog(tmp_path / 'genres.json')
    cat.add_genre('My Custom Genre')
    settings_p = tmp_path / 'settings.json'
    settings_p.write_text('{"backup": true}', 'utf-8')

    store = cr.CredentialStore(tmp_path, scrypt_n=TEST_N)
    store.migrate('pin', new_secret='12345678', creds_override=DUMMY_CREDS)
    store.lock()
    assert store.is_locked
    with pytest.raises(cr.CredentialsLockedError):
        store.get('googlebooks')

    # Offline EPUB editing & Open Library work while credentials are locked!
    b = Book(epub_p)
    b.fields['publisher'] = 'Offline Pub'
    assert b.save(backup=False)
    ol = OpenLibraryProvider(min_interval=0, opener=lambda req, timeout=10: FakeResp(
        json.dumps({'docs': [{'key': '/works/OL1W', 'title': 'Dune', 'author_name': ['Frank Herbert'], 'subject': ['Sci-Fi']}]}).encode()
    ))
    mgr = ProviderManager(providers={'openlibrary': ol, 'hardcover': HardcoverProvider()}, cred_store=store)
    mgr.order = ['openlibrary', 'hardcover']
    mgr.enabled = {'openlibrary': True, 'hardcover': True}
    assert mgr.provider_status('openlibrary') == STATUS_READY
    assert mgr.provider_status('hardcover') == STATUS_LOCKED
    res = mgr.lookup('Dune', ['Frank Herbert'], [])
    assert res.status == 'ok' and res.source == 'Open Library'

    # Reset deletes only credential files
    store.reset()
    assert not store.enc_path.exists() and store.mode == 'session'
    assert epub_p.exists() and settings_p.exists() and GenreCatalog(tmp_path / 'genres.json').resolve('my custom genre')


def test_redaction_and_connection_tests(tmp_path):
    sec = 'SUPER_SECRET_API_KEY_999'
    s = cr.redact_secrets(f'HTTP error on https://api.example/v?q=1&key={sec} with Authorization: Bearer {sec}', [sec])
    assert sec not in s and '[REDACTED]' in s

    # Verify all 3 provider setup guides are defined and complete
    for pid in ('openlibrary', 'googlebooks', 'hardcover'):
        g = PROVIDER_GUIDES[pid]
        assert g['name'] and g['description'] and g['docs_url'].startswith('https://') and g['setup_steps']
    assert 'Gemini' in PROVIDER_GUIDES['googlebooks']['notes']

    # Connection test status mapping + no credential leak
    gb_ok = GoogleBooksProvider(api_key=sec, min_interval=0,
                                opener=lambda req, timeout=10: FakeResp(b'{"kind":"books#volumes","totalItems":1}'))
    assert gb_ok.test_connection()[0] == STATUS_OK

    gb_403 = GoogleBooksProvider(api_key=sec, min_interval=0,
                                 opener=lambda req, timeout=10: (_ for _ in ()).throw(
                                     urllib.error.HTTPError(f'https://x?key={sec}', 403, 'Forbidden', {}, io.BytesIO(b'permission denied'))))
    st, msg = gb_403.test_connection()
    assert st == STATUS_DENIED and sec not in msg

    gb_429 = GoogleBooksProvider(api_key='', min_interval=0,
                                 opener=lambda req, timeout=10: (_ for _ in ()).throw(
                                     urllib.error.HTTPError('https://x', 429, 'Quota', {}, io.BytesIO(b'Queries per day quota'))))
    assert gb_429.test_connection()[0] == STATUS_QUOTA

    hc_none = HardcoverProvider(api_token='', min_interval=0)
    assert hc_none.test_connection()[0] == STATUS_AUTH_REQ

    hc_401 = HardcoverProvider(api_token=sec, min_interval=0,
                               opener=lambda req, timeout=10: (_ for _ in ()).throw(
                                   urllib.error.HTTPError('https://x', 401, 'Unauthorized', {}, io.BytesIO(b'invalid token'))))
    st, msg = hc_401.test_connection()
    assert st == STATUS_INVALID and sec not in msg

    ol_net = OpenLibraryProvider(min_interval=0,
                                 opener=lambda req, timeout=10: (_ for _ in ()).throw(urllib.error.URLError('offline')))
    assert ol_net.test_connection()[0] == STATUS_NETWORK
