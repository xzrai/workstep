"""Account directories for Antigravity runtimes with isolated file storage."""

import re
from functools import lru_cache
from pathlib import Path

from engines.core.base import ProviderRuntimeConfig
from engines.core.quota import QuotaAuthenticationRequired
from engines.core.provider_accounts import ProviderAuth, account_directory
from engines.antigravity.runtime import binary_version

ANTIGRAVITY_LOGIN = ProviderAuth('antigravity-login', 'Antigravity · Google', 'login', quota=True)


@lru_cache(maxsize=16)
def _supports_file_storage(binary, stamp):
    version = binary_version(Path(binary))
    match = re.fullmatch(r'1\.5\.(\d+)', version or '')
    # Only enable versions verified to honor the isolated file-storage settings.
    return bool(match and int(match[1]) in {22, 23, 24, 25, 27})


def supports_isolated_account(binary):
    try:
        metadata = Path(binary).stat() if binary else None
        return bool(metadata and _supports_file_storage(binary, (metadata.st_mtime_ns, metadata.st_size)))
    except OSError:
        return False


def account_runtime(binary, provider, model=None, *, require_login=True):
    if not supports_isolated_account(binary):
        raise ValueError('This Antigravity version does not support isolated account storage')
    directory = account_directory('antigravity', provider['id'])
    gemini = directory / '.gemini'
    runtime = ProviderRuntimeConfig(
        provider_id=provider['id'], model=model,
        env={
            'HOME': str(directory), 'USERPROFILE': str(directory), 'GEMINI_HOME': str(gemini),
            'AGY_CLI_FORCE_FILE_TOKEN_STORAGE': '1',
        },
        unset_env={'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS',
                   'AGY_ADC_AUTH', 'CLOUDSDK_CONFIG'},
        engine_config=('--gemini-dir', str(gemini), '--app-data-dir', 'antigravity-cli'),
    )
    if require_login and not has_account(runtime):
        raise QuotaAuthenticationRequired('Sign in to this Antigravity supplier first')
    return runtime


def has_account(runtime):
    token = Path(runtime.env['GEMINI_HOME']) / 'antigravity-cli' / 'antigravity-oauth-token'
    return token.is_file() and token.resolve() == token
