"""Own login sessions without knowing any vendor's authentication protocol."""
import asyncio

from engines.core.login import EngineLoginSession


class EngineLoginManager:
    def __init__(self):
        self.sessions: dict[str | tuple[str, str], EngineLoginSession] = {}
        self._lock = asyncio.Lock()

    def status(self, engine_id):
        session = self.sessions.get(engine_id)
        return session.snapshot() if session else None

    async def poll(self, engine_id):
        session = self.sessions.get(engine_id)
        if session and session.state.active:
            refresh = getattr(session, 'refresh_status', None)
            if refresh:
                async with self._lock:
                    if self.sessions.get(engine_id) is session and session.state.active:
                        await refresh()
                        if not session.state.active:
                            await self._invalidate_provider(engine_id)
        return self.status(engine_id)

    @staticmethod
    async def _invalidate_provider(key):
        if isinstance(key, tuple):
            from services.engine_quota import unified_quota_service
            from engines.core.registry import list_all_engines
            from services.config import config_store

            def clear_models():
                for engine_id in list_all_engines():
                    config_store.clear_engine_models(f'{engine_id}:{key[1]}')

            unified_quota_service.invalidate_account(key[1])
            await asyncio.to_thread(clear_models)

    async def remove_provider(self, provider_id):
        async with self._lock:
            for key in list(self.sessions):
                if isinstance(key, tuple) and key[1] == provider_id:
                    session = self.sessions.pop(key)
                    await session.cancel()

    async def start(self, engine_id, engine, provider=None, *, quota=False, method_id=None):
        async with self._lock:
            old = self.sessions.get(engine_id)
            if old and old.state.active:
                return old.snapshot()
            if old:
                await old.cancel()
            if quota:
                if not engine.SUPPORTS_QUOTA_LOGIN:
                    raise ValueError('This engine does not support separate quota login')
                create = engine.create_quota_login_session
            elif engine.SUPPORTS_LOGIN or provider is not None:
                create = engine.create_login_session
            else:
                raise ValueError('This engine does not support interactive login')
            args = (provider,) if provider is not None else ()
            session = await asyncio.to_thread(create, *args)
            if method_id is not None:
                select = getattr(session, 'select_method', None)
                if select is not None:
                    await asyncio.to_thread(select, method_id)
            self.sessions[engine_id] = session
            try:
                await session.start()
            except BaseException:
                await session.cancel()
                raise
            return session.snapshot()

    def _current(self, engine_id, session_id):
        session = self.sessions.get(engine_id)
        if not session or session.state.id != session_id:
            raise ValueError('Login session expired; start again')
        return session

    async def submit(self, engine_id, session_id, code):
        async with self._lock:
            session = self._current(engine_id, session_id)
            await session.submit(code)
            if session.snapshot()["phase"] == "succeeded":
                await self._invalidate_provider(engine_id)
            return session.snapshot()

    async def cancel(self, engine_id, session_id):
        async with self._lock:
            session = self._current(engine_id, session_id)
            await session.cancel()
            return session.snapshot()

    async def shutdown(self):
        async with self._lock:
            await asyncio.gather(*(session.cancel() for session in self.sessions.values()))
            self.sessions.clear()


login_manager = EngineLoginManager()
