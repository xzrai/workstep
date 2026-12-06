"""Engine-owned provider credentials and their stable local directories."""

import re
from dataclasses import dataclass

from services.config import CONFIG_DIR


@dataclass(frozen=True)
class ProviderAuth:
    kind: str
    label: str
    credential: str
    quota: bool = False


def auth_methods(engine):
    return getattr(engine, 'PROVIDER_AUTH', ())


def available_auth_methods(engine):
    probe = getattr(engine, "available_provider_auth", None)
    return probe() if probe else auth_methods(engine)


def auth_method(engine, provider):
    return next((item for item in auth_methods(engine) if item.kind == provider.get('auth_kind')), None)


async def list_openai_account_models(provider):
    from services.providers import fetch_models

    key = provider.get("api_key")
    if not key:
        return []
    return await fetch_models({"type": "openai", "base_url": "https://api.openai.com/v1", "api_key": key})


def account_directory(family, provider_id):
    for component in (family, provider_id):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', component):
            raise ValueError('Invalid provider home')
    directory = CONFIG_DIR.resolve()
    for component in ('provider-homes', family, provider_id):
        directory = directory / component
        if directory.is_symlink():
            raise ValueError('Invalid provider home')
        directory.mkdir(mode=0o700, exist_ok=True)
    return directory
