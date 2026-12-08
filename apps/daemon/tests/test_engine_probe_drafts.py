"""Connectivity probes use drafts without persisting engine settings."""
from dataclasses import dataclass
from tempfile import TemporaryDirectory

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['', 'draft-provider'])
async def test_probe_pins_draft_provider_and_clears_empty_nonsecrets(monkeypatch, tmp_path, provider):
    from engines.codex_sdk import CodexSDKEngine
    from engines.core.schema import EngineConfigField
    from services.config import ConfigStore
    import services.engine_actions as actions
    @dataclass
    class Result:
        success: bool = True
        message: str = 'ok'
        duration_ms: int = 1
    captured = {}
    class Engine(CodexSDKEngine):
        def get_config_values(self):
            return {'provider_id': 'saved-provider'}

        @classmethod
        def config_schema(cls):
            return super().config_schema() + [EngineConfigField(key='api_key',label='Key',type='password',sensitive=True)]

        async def test_connection(self, **kwargs):
            captured.update(kwargs)
            captured['provider'] = self.resolve_provider_id()
            captured['merged'] = self.merge_config_overrides({'custom_config': 'old=1','api_key':'saved-key'}, kwargs['config_overrides'])
            return Result()
    engine = Engine()
    monkeypatch.setattr(actions, 'create_engine', lambda _: engine)
    monkeypatch.setattr(actions, 'refresh_registry', lambda: None)
    monkeypatch.setattr(actions, 'TemporaryDirectory', lambda **kw: TemporaryDirectory(dir=tmp_path, **kw))
    store = ConfigStore()
    store.set_engine_default_model('codex_sdk', 'saved-model')
    result = await actions.probe_engine('codex_sdk', model='draft-model',
                                        values={'provider_id': provider, 'custom_config': '', 'api_key': ''},
                                        store=store)
    assert result['success']
    assert captured['provider'] == provider
    assert captured['model'] == 'draft-model'
    assert captured['merged']['custom_config'] == ''
    assert captured['merged']['api_key'] == 'saved-key', 'masked secrets must remain available unless explicitly cleared'
    assert store.get_engine_default_model('codex_sdk') == 'saved-model'
    assert not store.is_engine_verified('codex_sdk')


async def test_native_model_probe_does_not_fall_back_to_saved_model(monkeypatch):
    import asyncio
    import threading
    from engines.core.base import EngineTestResult
    from engines.tau import TauEngine
    from services.config import config_store
    from services import engine_actions

    entered = threading.Event()
    proceed = threading.Event()
    config_store.set("providers", [{"id": "local-ai", "name": "LOCAL AI"}])
    config_store.set("tau_engine", {"provider_id": "local-ai"})
    config_store.set_engine_default_model("tau", "saved-model")
    get_values = TauEngine.get_config_values

    def slow_get_values(self):
        entered.set()
        assert proceed.wait(3), "configuration reads must run off the event loop"
        return get_values(self)

    async def connect(self, *, model, **kwargs):
        assert self.resolve_provider_runtime(model=model).model != "saved-model"
        return EngineTestResult(False, "No model selected", 1)

    monkeypatch.setattr(TauEngine, "get_config_values", slow_get_values)
    monkeypatch.setattr(TauEngine, "test_connection", connect)
    monkeypatch.setattr(engine_actions, "refresh_registry", lambda: None)
    monkeypatch.setattr(engine_actions, "create_engine", lambda _: TauEngine())
    probe = asyncio.create_task(engine_actions.probe_engine("tau", model=""))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not probe.done()
    finally:
        proceed.set()
    assert not (await probe)["success"]
    assert config_store.get_engine_default_model("tau") == "saved-model"
