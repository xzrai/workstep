"""Chain-based model orchestration: config, selection, and error classification."""
import pytest

from services import model_orchestration as mo
from services.model_orchestration import (
    ChainAvailability,
    OrchestrationConfigError,
    OrchestrationConflictError,
    classify_engine_error,
    normalize_config,
    quota_entry_available,
    select_chain,
)

AVAIL_ALL = ChainAvailability(
    engines=frozenset({"codex", "claude", "codebuddy"}),
    providers=frozenset({"codex-local", "codex-openai", "claude-local", "claude-api"}),
)


def chain():
    return normalize_config({
        "enabled_default": True,
        "entries": [
            {"engine_id": "codex", "enabled": True, "providers": [
                {"provider_id": "codex-local", "enabled": True, "quota_threshold": 0},
                {"provider_id": "codex-openai", "enabled": True, "quota_threshold": 0},
            ]},
            {"engine_id": "claude", "enabled": True, "providers": [
                {"provider_id": "claude-local", "enabled": True, "quota_threshold": 20},
                {"provider_id": "claude-api", "enabled": True, "quota_threshold": 0},
            ]},
            {"engine_id": "codebuddy", "enabled": True, "providers": [
                {"provider_id": "", "enabled": True, "quota_threshold": 0},
            ]},
        ],
    })


def row(engine_id, provider_id, *, status="ok", remaining=None, credits=None):
    quota = None
    if remaining is not None:
        quota = {"primary": {"remaining_percent": remaining}}
    elif credits is not None:
        quota = {"credits": credits}
    return {"engine_id": engine_id, "provider_id": provider_id, "status": status, "quota": quota}


# ── normalization ────────────────────────────────────────────────

def test_normalize_defaults_and_order():
    config = normalize_config({"entries": [{"engine_id": "codex", "providers": [
        {"provider_id": "a"}, {"provider_id": "", "enabled": False}]}]})
    entry = config["entries"][0]
    assert entry["enabled"] is True
    assert config["enabled_default"] is True
    assert entry["providers"][0] == {"provider_id": "a", "enabled": True, "quota_threshold": 0}
    assert entry["providers"][1]["enabled"] is False


@pytest.mark.parametrize("payload", [
    {"entries": "nope"},
    {"entries": [{"engine_id": ""}]},
    {"entries": [{"engine_id": "has space"}]},
    {"entries": [{"engine_id": "a"}, {"engine_id": "a"}]},
    {"entries": [{"engine_id": "a", "providers": [{"provider_id": "x"}, {"provider_id": "x"}]}]},
    {"entries": [{"engine_id": "a", "providers": [{"quota_threshold": -1}]}]},
    {"entries": [{"engine_id": "a", "providers": [{"quota_threshold": 101}]}]},
    {"entries": [{"engine_id": "a", "providers": [{"quota_threshold": 1.5}]}]},
    {"entries": [{"engine_id": "a", "providers": [{"quota_threshold": True}]}]},
    {"entries": [{"engine_id": "a", "enabled": "yes"}]},
    {"enabled_default": "yes", "entries": []},
    [],
])
def test_normalize_rejects_invalid(payload):
    with pytest.raises(OrchestrationConfigError):
        normalize_config(payload)


def test_save_revision_conflict():
    first = mo.save_config(chain())
    assert first["revision"] == 1
    stale = chain()
    with pytest.raises(OrchestrationConflictError):
        mo.save_config(stale, expected_revision=0)  # stale writer
    second = mo.save_config(chain(), expected_revision=first["revision"])
    assert second["revision"] == 2
    assert mo.get_config()["revision"] == 2


# ── quota evaluation ─────────────────────────────────────────────

@pytest.mark.parametrize("quota,threshold,expected", [
    ({"primary": {"remaining_percent": 41}}, 0, True),
    ({"primary": {"remaining_percent": 0}}, 0, False),   # fully exhausted skipped even at 0
    ({"primary": {"remaining_percent": 19.9}}, 20, False),
    ({"primary": {"remaining_percent": 20}}, 20, True),
    ({"primary": {"remaining_percent": 5}}, 0, True),    # threshold 0 only skips fully spent
    ({"individual_limit": {"remaining_percent": 0}}, 0, False),
    ({"credits": {"unlimited": True}}, 0, True),
    ({"credits": {"has_credits": False}}, 0, False),
    ({"credits": {"balance": "12.5", "unit": "¥"}}, 0, True),
    ({"credits": {"balance": "0", "unit": "¥"}}, 0, False),
    ({"credits": {"balance": None, "has_credits": None}}, 0, True),  # unknown passes
    (None, 0, True),   # missing data passes
    ({}, 0, True),
])
def test_quota_entry_available(quota, threshold, expected):
    assert quota_entry_available(quota, threshold) is expected


# ── selection ────────────────────────────────────────────────────

def test_select_follows_chain_order():
    pick = select_chain(chain(), [], AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("codex", "codex-local")


def test_select_skips_exhausted_and_threshold():
    rows = [
        row("codex", "codex-local", remaining=0),            # exhausted -> skip
        row("codex", "codex-openai", remaining=41),          # usable
    ]
    pick = select_chain(chain(), rows, AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("codex", "codex-openai")
    assert pick.path[0]["reason"] == "exhausted"


def test_select_threshold_per_entry():
    rows = [
        row("codex", "codex-local", remaining=0),
        row("codex", "codex-openai", remaining=0),
        row("claude", "claude-local", remaining=50),          # 50 >= 20 threshold
        row("claude", "claude-api", remaining=0),
    ]
    pick = select_chain(chain(), rows, AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("claude", "claude-local")


def test_select_unknown_quota_fails_open():
    rows = [row("codex", "codex-local", status="unavailable")]
    pick = select_chain(chain(), rows, AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("codex", "codex-local")


def test_select_default_account_entry():
    rows = [row("codex", "codex-local", remaining=0), row("codex", "codex-openai", remaining=0),
            row("claude", "claude-local", remaining=0), row("claude", "claude-api", remaining=0)]
    pick = select_chain(chain(), rows, AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("codebuddy", "")  # no quota row -> unknown


def test_select_skips_disabled_and_missing():
    config = chain()
    config["entries"][0]["providers"][0]["enabled"] = False
    config["entries"][0]["providers"][1]["provider_id"] = "deleted-provider"
    pick = select_chain(config, [], AVAIL_ALL)
    assert (pick.engine_id, pick.provider_id) == ("claude", "claude-local")
    reasons = [item["reason"] for item in pick.path]
    assert reasons == ["disabled", "missing"]


def test_select_after_failure_walks_forward_once():
    pick = select_chain(
        chain(), [], AVAIL_ALL, after=("codex", "codex-openai"))
    assert (pick.engine_id, pick.provider_id) == ("claude", "claude-local")
    assert pick.path[0] == {"engine_id": "codex", "provider_id": "codex-openai", "reason": "failed"}


def test_select_after_last_entry_is_exhausted():
    assert select_chain(chain(), [], AVAIL_ALL, after=("codebuddy", "")) is None


def test_select_empty_chain():
    empty = normalize_config({"entries": []})
    assert select_chain(empty, [], AVAIL_ALL) is None


# ── error classification ─────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "insufficient_quota: you have exhausted your quota",
    "429 Too Many Requests",
    "Rate limit reached for model",
    "余额不足，请充值",
    "HTTP 401 Unauthorized",
    "invalid_api_key",
])
def test_classify_degrade(message):
    assert classify_engine_error(message) == "degrade"


@pytest.mark.parametrize("message", [
    "This model's maximum context length is 200000 tokens",
    "prompt is too long: 250000 tokens",
    "Connection reset by peer",
    "Request timed out",
    "",
    "some internal engine bug",
])
def test_classify_fail(message):
    assert classify_engine_error(message) == "fail"

def test_plan_model_and_cooldown(monkeypatch):
    from services import model_orchestration as chain
    config = chain.normalize_config({"entries": [{"engine_id": "demo", "providers": [
        {"provider_id": "a", "model": "primary", "plan_model": "planner", "fast_model": "light"},
        {"provider_id": "b"}]}]})
    available = chain.ChainAvailability(frozenset({"demo"}), frozenset({"a", "b"}))
    first = chain.select_chain(config, [], available)
    assert first.model_for(True) == "planner"
    assert first.model_for(False) == "primary"
    assert first.fast_model == "light"
    monkeypatch.setattr(chain, "_cooldowns", {})
    monkeypatch.setattr(chain.time, "time", lambda: 100)
    chain.record_failure(first, RuntimeError("429 retry-after: 12"))
    assert chain.select_chain(config, [], available).provider_id == "b"
    monkeypatch.setattr(chain.time, "time", lambda: 113)
    assert chain.select_chain(config, [], available).provider_id == "a"


@pytest.mark.anyio
async def test_resolver_lazy_quota_and_snapshot(monkeypatch):
    import asyncio
    import threading
    from services import provider_quota

    thread = threading.get_ident()
    original = chain()
    seen = []

    def availability(*args):
        assert threading.get_ident() != thread
        return AVAIL_ALL

    async def quota(scope, project, engine, provider, **kwargs):
        assert not kwargs["include_accounts"]
        seen.append(provider)
        await asyncio.sleep(0)
        return {"engines": [row(engine, provider, remaining=0 if provider == "codex-local" else 60)]}

    monkeypatch.setattr(mo, "build_availability", availability)
    monkeypatch.setattr(mo, "get_config", lambda: original)
    monkeypatch.setattr(provider_quota, "account_quota_view", quota)
    monkeypatch.setattr(mo, "_cooldowns", {})
    pick = await mo.resolve_chain_endpoint("demo")
    assert pick.provider_id == "codex-openai"
    assert seen == ["codex-local", "codex-openai"]
    monkeypatch.setattr(mo, "get_config", lambda: {"entries": []})
    retry = await mo.resolve_chain_endpoint("demo", snapshot=pick.snapshot, after=("codex", "codex-openai"))
    assert retry.provider_id == "claude-local"


def test_secondary_quota_and_exhaustion_details():
    assert not quota_entry_available({"primary": {"remaining_percent": 80},
                                      "secondary": {"remaining_percent": 0}}, 0)
    assert not mo._quota_row_available({"status": "unauthenticated"}, 0)
    assert classify_engine_error("tool failed at line 4295") == "fail"
    assert classify_engine_error("file quota_report.md not found") == "fail"


@pytest.mark.anyio
async def test_config_api_round_trip_and_conflict(monkeypatch, tmp_path):
    import main
    import httpx
    from services import config
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(mo, "config_store", config.ConfigStore())
    body = chain()
    body["entries"][0]["providers"][0]["plan_model"] = "demo-plan"
    body["expected_revision"] = 0
    url = "/api/model-orchestration/config"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        saved = await client.put(url, json=body)
        assert saved.status_code == 200, saved.text
        assert (await client.put(url, json=body)).status_code == 409
        loaded = (await client.get(url)).json()
        assert loaded["entries"][0]["providers"][0]["plan_model"] == "demo-plan"
        assert loaded["revision"] == 1


@pytest.mark.anyio
async def test_resolver_skips_incompatible_and_exhausted(monkeypatch):
    from services import provider_quota
    from engines.core import registry
    from types import SimpleNamespace

    class Engine:
        capabilities = SimpleNamespace(supports_coordinator=True)
        is_installed = staticmethod(lambda: True)
        supports_provider = staticmethod(lambda p: p["id"] != "incompatible")
        resolve_provider_id = staticmethod(lambda _: "demo-default")

    config = normalize_config({"entries": [{"engine_id": "demo", "providers": [
        {"provider_id": "incompatible"}, {"provider_id": ""}, {"provider_id": "demo-default"},
        {"provider_id": "backup"}]}]})
    monkeypatch.setattr(registry, "create_engine", lambda _: Engine())
    monkeypatch.setattr(mo, "get_config", lambda: config)
    monkeypatch.setattr(mo.config_store, "get_providers", lambda: [
        {"id": name} for name in ("incompatible", "demo-default", "backup")])
    monkeypatch.setattr(mo.config_store, "is_engine_enabled", lambda _: True)
    monkeypatch.setattr(mo.config_store, "is_engine_verified", lambda _: True)
    monkeypatch.setattr(mo, "_cooldowns", {})
    calls = []

    async def quota(scope, project, engine, provider, **kwargs):
        calls.append(provider)
        return {"engines": [row(engine, provider, remaining=0 if provider == "demo-default" else 80)]}

    monkeypatch.setattr(provider_quota, "account_quota_view", quota)
    pick = await mo.resolve_chain_endpoint("demo")
    assert pick.provider_id == "backup" and calls == ["demo-default", "backup"]
    assert pick.metadata()["switch"]["from_provider"] == "demo-default"
    mo.record_failure(pick, RuntimeError("429"))
    with pytest.raises(ValueError, match="最早重试时间"):
        await mo.resolve_chain_endpoint("demo", snapshot=pick.snapshot, after=("demo", "backup"))


def test_login_clears_only_affected_provider_cooldown(monkeypatch):
    from services.engine_quota import unified_quota_service

    monkeypatch.setattr(mo, "_cooldowns", {})
    mo.record_failure(mo.ChainPick("demo", "a"), RuntimeError("401"))
    mo.record_failure(mo.ChainPick("demo", "b"), RuntimeError("429"))
    unified_quota_service.invalidate_account("a")
    assert list(mo._cooldowns) == [("demo", "b")]


def test_checked_models_are_an_account_allowlist():
    config = chain()
    providers = config["entries"][0]["providers"]
    providers[0].update(models=["main"], model="removed", fast_model="removed")
    providers[1].update(models=["plan", "main"])
    saved = normalize_config(config)
    assert saved["entries"][0]["providers"][0]["models"] == ["main"]
    pick = select_chain(saved, [], AVAIL_ALL, preferred="plan")
    assert (pick.provider_id, pick.model_for()) == ("codex-openai", "plan")
    pick = select_chain(saved, [row("codex", "codex-openai", remaining=0)], AVAIL_ALL, preferred="plan")
    assert (pick.provider_id, pick.model_for(), pick.fast_model) == ("codex-local", "main", "")
    for provider in saved["entries"][0]["providers"]:
        provider["models"] = []
    assert select_chain(saved, [], AVAIL_ALL).engine_id == "claude"


def test_shared_credit_and_balance_thresholds():
    config = normalize_config({**chain(), "thresholds": {"window": 10, "credits": 5, "balance": 1.5}})
    rows = [row("codex", "codex-local", credits={"unit": "credits", "balance": "4"}),
            row("codex", "codex-openai", credits={"unit": "USD", "balance": "1.2"})]
    assert select_chain(config, rows, AVAIL_ALL).engine_id == "claude"
    rows[1]["quota"]["credits"]["balance"] = "1.5"
    assert select_chain(config, rows, AVAIL_ALL).provider_id == "codex-openai"


def test_named_chain_isolated_from_primary_and_missing_chain_never_falls_back():
    raw = chain()
    raw["chains"] = [{"id": "second", "name": "Backup", "entries": raw["entries"][1:]}]
    config = normalize_config(raw)
    backup = mo.chain_snapshot(config, "orchestration:second")
    assert select_chain(backup, [], AVAIL_ALL).engine_id == "claude"
    assert select_chain(mo.chain_snapshot(config, "orchestration"), [], AVAIL_ALL).engine_id == "codex"
    assert mo.chain_snapshot(config, "orchestration:removed") is None
    assert "chains" not in backup
    raw["chains"].append(raw["chains"][0])
    with pytest.raises(OrchestrationConfigError):
        normalize_config(raw)


def test_follow_provider_then_group_default_only_when_checked():
    raw = chain()
    group = raw["entries"][0]
    group["default_model"] = "group"
    account = group["providers"][0]
    account.update(models=["first", "group", "account"], model="account")
    assert select_chain(normalize_config(raw), [], AVAIL_ALL).model == "account"
    assert select_chain(normalize_config(raw), [], AVAIL_ALL, preferred="first").model == "first"
    account.pop("model")
    assert select_chain(normalize_config(raw), [], AVAIL_ALL).model == "group"
    account["models"] = ["first"]
    assert select_chain(normalize_config(raw), [], AVAIL_ALL).model == "first"


@pytest.mark.anyio
async def test_last_failure_reports_earliest_retry_across_the_whole_chain(monkeypatch):
    from services import provider_quota

    config = chain()
    config["entries"] = config["entries"][:1]
    monkeypatch.setattr(mo, "build_availability", lambda _: AVAIL_ALL)
    now = mo.time.time()
    first = ("codex", "codex-local")
    last = ("codex", "codex-openai")
    monkeypatch.setattr(mo, "_cooldowns", {
        first: (now + 90, "rate_limit"),
        last: (now + 900, "auth"),
        ("claude", "claude-api"): (now + 10, "quota"),
    })

    async def unexpected_probe(*args, **kwargs):
        pytest.fail("cooling accounts must not be probed")

    monkeypatch.setattr(provider_quota, "account_quota_view", unexpected_probe)
    with pytest.raises(ValueError) as exhausted:
        await mo.resolve_chain_endpoint("demo", snapshot=config, after=last)
    with pytest.raises(ValueError) as next_turn:
        await mo.resolve_chain_endpoint("demo", snapshot=config)
    assert str(exhausted.value) == str(next_turn.value)
