"""Native CodeBuddy account login through its ACP transport.

The CLI advertises its available sign-in methods on `initialize` and exposes
`authenticate({methodId})` plus a read-only `_codebuddy.ai/getUserInfo`.
Only non-secret account metadata is ever placed in a login snapshot.
"""
import asyncio
import os

from engines.core.login import EngineLoginSession


_TIMEOUT_SECONDS = 180


class CodeBuddyLogin(EngineLoginSession):
    LOGIN_METHOD = 'native'

    def __init__(self, command, *, timeout=_TIMEOUT_SECONDS):
        super().__init__()
        self.command = list(command)
        self.timeout = timeout
        self.task: asyncio.Task | None = None
        self._context = None
        self._selected_method: str | None = None
        self.methods: list[dict] = []
        self.account_name: str | None = None
        self.authenticated = False

    def select_method(self, method_id):
        if isinstance(method_id, str) and method_id.strip():
            self._selected_method = method_id.strip()[:100]

    def snapshot(self):
        """Expose selectable methods and the account name alongside the base state."""
        return {
            **super().snapshot(),
            'authenticated': self.authenticated,
            'methods': [dict(method) for method in self.methods],
            'account_name': self.account_name,
        }

    @staticmethod
    def _client_info():
        from settings import settings
        return {'name': 'WorkStep', 'version': settings.version}

    @staticmethod
    def _account_name(info):
        if not isinstance(info, dict):
            return None
        for key in ('userNickname', 'userName', 'userEmail'):
            value = info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
        return None

    @staticmethod
    def _methods(response):
        methods = []
        raw = getattr(response, 'auth_methods', None)
        if raw is None and isinstance(response, dict):
            raw = response.get('authMethods')
        for item in raw or []:
            if isinstance(item, dict):
                method_id, name = item.get('id'), item.get('name') or item.get('id')
                description = item.get('description')
            else:
                method_id = getattr(item, 'id', None)
                name = getattr(item, 'name', None) or method_id
                description = getattr(item, 'description', None)
            if not isinstance(method_id, str) or not method_id or not isinstance(name, str):
                continue
            methods.append({
                'id': method_id[:100],
                'name': name[:200],
                'description': description[:300] if isinstance(description, str) else None,
            })
        return methods

    async def _connect(self):
        import acp
        from engines.core.acp_streaming_client import ACPStreamingClient

        handler = ACPStreamingClient()
        context = acp.spawn_agent_process(
            handler, self.command[0], *self.command[1:],
            cwd=os.getcwd(), env=dict(os.environ),
        )
        client, _process = await context.__aenter__()
        self._context = context
        response = await client.initialize(
            protocol_version=acp.PROTOCOL_VERSION,
            client_info=self._client_info(),
        )
        return client, response

    async def _close(self):
        context, self._context = self._context, None
        if context is not None:
            try:
                await asyncio.shield(context.__aexit__(None, None, None))
            except Exception:
                pass

    async def _read_status(self, client, response):
        self.methods = self._methods(response)
        self.account_name = None
        info = None
        try:
            result = await client.ext_method('codebuddy.ai/getUserInfo', {})
            info = result.get('userInfo') if isinstance(result, dict) else None
        except Exception:
            pass
        self.account_name = self._account_name(info)
        return bool(self.account_name)

    async def refresh_status(self):
        """Refresh available methods and account name without signing in."""
        try:
            async with asyncio.timeout(15):
                client, response = await self._connect()
                self.authenticated = await self._read_status(client, response)
        except Exception:
            pass
        finally:
            await self._close()

    async def start(self):
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        phase, error = 'failed', 'login_failed'
        try:
            async with asyncio.timeout(self.timeout):
                client, response = await self._connect()
                self.methods = self._methods(response)
                known = {method['id'] for method in self.methods}
                selected = self._selected_method if self._selected_method in known else None
                if selected is None:
                    selected = self.methods[0]['id'] if self.methods else 'external'
                result = await client.authenticate(method_id=selected)
                info = getattr(result, 'field_meta', None) or {}
                if not isinstance(info, dict):
                    info = {}
                user = info.get('codebuddy.ai/userinfo') or info.get('userInfo')
                name = self._account_name(user)
                if not name:
                    raise RuntimeError('Authentication did not return an account')
                self.account_name = name
                self.authenticated = True
                phase, error = 'succeeded', None
        except TimeoutError:
            error = 'login_timeout'
        except asyncio.CancelledError:
            phase, error = 'cancelled', None
        except Exception:
            pass
        finally:
            await self._close()
            self.state.phase, self.state.error = phase, error
            self.state.authorization_url = None
            self.state.verification_code = None

    async def submit(self, code):
        raise ValueError('Complete CodeBuddy sign-in in the browser')

    async def cancel(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await asyncio.shield(asyncio.gather(self.task, return_exceptions=True))
            except Exception:
                pass
        if self.state.active:
            self.state.phase = 'cancelled'
