"""Resolve the same Codex account for authentication and execution."""

from engines.core.base import ProviderRuntimeConfig
from engines.core.provider_accounts import ProviderAuth, account_directory

CODEX_LOGIN = ProviderAuth('codex-login', 'Codex · ChatGPT', 'login', quota=True)


def codex_api_home(provider):
    """Isolated Codex home for API providers.

    The default home carries desktop configuration -- MCP servers, plugins and
    features -- which Codex forwards to the model as an ``additional_tools``
    item. Responses endpoints that validate input items strictly reject it, so
    API sessions start from a home holding nothing but WorkStep's own provider
    configuration. ChatGPT logins keep the default home untouched.
    """
    return str(account_directory('codex', f"api-{provider['id']}"))


def codex_account_runtime(provider, model=None):
    directory = account_directory('codex', provider['id'])
    return ProviderRuntimeConfig(
        provider_id=provider['id'], model=model,
        env={'CODEX_HOME': str(directory), 'CODEX_SQLITE_HOME': str(directory),
             'WORKSTEP_CODEX_ACCOUNT': provider['id']},
        unset_env={'OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_BASE_URL', 'CHATGPT_BASE_URL'},
        engine_config=('cli_auth_credentials_store="file"',),
    )


async def read_cli_account_quota(binary, cwd, runtime=None):
    """Read app-server quota without requiring the optional Python SDK."""
    import asyncio
    import json
    from contextlib import suppress

    from engines.core.process_cleanup import finish_cleanup, terminate_owned_process
    from engines.core.quota import QuotaAuthenticationRequired, QuotaUnavailable
    from engines.core.stream_lines import ChunkedLineReader
    from version import APP_VERSION

    flags = [arg for item in runtime.engine_config for arg in ('-c', item)] if runtime else []
    env = runtime.child_env() if runtime else None
    launch = asyncio.create_task(asyncio.create_subprocess_exec(
        binary, *flags, 'app-server', cwd=cwd or None, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    ))

    async def request(message):
        process.stdin.write((json.dumps(message) + '\n').encode())
        await process.stdin.drain()

    try:
        process = await asyncio.shield(launch)
        await request({'id': 1, 'method': 'initialize', 'params': {
            'clientInfo': {'name': 'workstep', 'version': APP_VERSION},
        }})
        async for line in ChunkedLineReader(process.stdout, max_line_bytes=256 * 1024):
            message = json.loads(line)
            if message.get('id') not in (1, 2):
                continue
            if message.get('error'):
                error = message['error']
                if isinstance(error, dict) and error.get('code') == 401:
                    raise QuotaAuthenticationRequired()
                if isinstance(error, dict) and error.get('code') == 429:
                    raise QuotaUnavailable('rate_limited')
                raise QuotaUnavailable('command_failed')
            if message['id'] == 1:
                await request({'method': 'initialized'})
                await request({'id': 2, 'method': 'account/rateLimits/read'})
                continue
            return _cli_quota_snapshot(message['result']['rateLimits'])
        raise QuotaUnavailable('invalid_report')
    finally:
        async def cleanup():
            with suppress(Exception):
                child = await launch
                await terminate_owned_process(child)
        await finish_cleanup(cleanup())


def _cli_quota_snapshot(data):
    result = {}
    for key in ('primary', 'secondary'):
        window = data.get(key)
        if isinstance(window, dict):
            result[key] = {'used_percent': window.get('usedPercent'),
                           'resets_at': window.get('resetsAt'),
                           'window_duration_mins': window.get('windowDurationMins')}
    result.update(
        limit_id=data.get('limitId'), limit_name=data.get('limitName'), plan_type=data.get('planType')
    )
    credits = data.get('credits')
    if isinstance(credits, dict):
        result['credits'] = {'balance': credits.get('balance'), 'has_credits': credits.get('hasCredits'),
                             'unlimited': credits.get('unlimited', False)}
    limit = data.get('individualLimit')
    if isinstance(limit, dict):
        result['individual_limit'] = {'limit': limit.get('limit'), 'used': limit.get('used'),
                                      'remaining_percent': limit.get('remainingPercent'),
                                      'resets_at': limit.get('resetsAt')}
    return result
