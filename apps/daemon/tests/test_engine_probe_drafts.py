"""Connectivity probes use drafts without persisting engine settings."""
from dataclasses import dataclass
from tempfile import TemporaryDirectory

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['', 'draft-provider'])
async def test_probe_pins_draft_provider_and_clears_empty_nonsecrets(monkeypatch, tmp_path, provider):
    from engines.codex_sdk import CodexSDKEngine
    from engines.core.schema import EngineConfigField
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
    class Store:
        def set_engine_verified(self, *args): pass
    result = await actions.probe_engine('codex_sdk', values={'provider_id': provider, 'custom_config': '', 'api_key': ''}, store=Store())
    assert result['success']
    assert captured['provider'] == provider
    assert captured['merged']['custom_config'] == ''
    assert captured['merged']['api_key'] == 'saved-key', 'masked secrets must remain available unless explicitly cleared'
