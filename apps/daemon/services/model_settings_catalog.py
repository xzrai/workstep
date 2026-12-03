"""Resolve the model descriptions shown in settings and used by the roundtable."""

# Exact model IDs from first-party model documentation. Provider aliases that
# merely resemble a documented model are left to the provider's own catalog.
BUILTIN_DESCRIPTIONS = {
    # https://developers.openai.com/api/docs/guides/model-selection
    "gpt-6.2-astra": "Complex engineering, coding, and multi-step reasoning.",
    "gpt-6.2-sol": "General coding, document drafting, and routine multi-step work.",
    "gpt-6.1-terra": "Visual reasoning, computer interaction, and focused fixes.",
    "gpt-6-luna": "Small, repeatable tasks such as focused edits and field extraction.",
    # Codex SDK's bundled model catalog (the SDK remains the primary source).
    "gpt-6.1-sol": "Earlier general-purpose model for everyday coding and routine work.",
    "gpt-6-astra": "Earlier model for complex software work and professional tasks.",
    "gpt-6-sol": "Legacy general-purpose model for routine work and coding.",
    "gpt-5.6-luna": "Legacy low-latency model for simple, well-defined tasks.",
    # https://developers.openai.com/api/docs/models/all
    "gpt-5": "Coding and multi-step reasoning with adjustable reasoning effort.",
    "gpt-5-mini": "Low-latency, high-volume work with well-defined tasks.",
    # https://platform.claude.com/docs/en/models/overview
    "claude-opus-5-5": "Complex reasoning and demanding agent workflows.",
    "claude-sonnet-5-5": "General coding and agent work with a balance of speed and capability.",
    "claude-haiku-5-5": "Fast responses for routine and high-volume tasks.",
    # https://api-docs.deepseek.com/updates/
    "deepseek-flash": "Fast coding and tool-driven workflows, with visual understanding.",
    "deepseek-v4.1-flash": "Fast coding and tool-driven workflows, with visual understanding.",
    "deepseek-v4-pro": "Longer engineering tasks involving codebase reasoning and tool use.",
    # https://www.alibabacloud.com/help/en/model-studio/qwen3-8-flash
    "qwen3.8-flash": "Coding assistance, long-document analysis, and visual understanding.",
}

UNKNOWN_DESCRIPTION = "Task suitability is undocumented."
LEGACY_CATALOG_OWNERS = {"openai", "anthropic", "google", "deepseek", "qwen", "system"}


class ModelSettingsCatalog:
    def __init__(self, store, pricing):
        self._store = store
        self._notes = {
            (item.get("provider_id"), item.get("engine_id"), item.get("model")): item["selection_note"].strip()
            for item in pricing.get("notes", [])
            if isinstance(item, dict) and isinstance(item.get("selection_note"), str)
        }

    def has_note(self, model_id, *, provider_id=None, engine_id=None):
        return bool(self._notes.get((provider_id, engine_id, model_id)))

    def description(self, model_id, original, *, provider_id=None, engine_id=None, fallback=UNKNOWN_DESCRIPTION):
        return (
            self._notes.get((provider_id, engine_id, model_id))
            or str(original or "").strip()
            or BUILTIN_DESCRIPTIONS.get(model_id)
            or fallback
        )

    def engine_models(self, engine_id, *, default_model=""):
        entries = self._store.get_engine_models(engine_id).get("models") or []
        models = self._resolve(entries, engine_id=engine_id)
        default_model = default_model.strip() if isinstance(default_model, str) else ""
        if default_model and all(model["id"] != default_model for model in models):
            models.extend(self._resolve([{"id": default_model}], engine_id=engine_id))
        return models

    def provider_models(self, provider_id, provider, *, protocol=None):
        protocols = list(dict.fromkeys([
            "", *(value for value in provider.get("protocols") or [] if isinstance(value, str)),
            *([protocol] if protocol else []),
        ]))
        owners = LEGACY_CATALOG_OWNERS | {provider_id.casefold(), str(provider.get("name") or "").casefold()}
        entries = {}
        eligible = None
        for source in protocols:
            models = self._store.get_provider_models(provider_id, source).get("models") or []
            if source == protocol:
                eligible = {
                    item["id"].strip(): item.get("supported_reasoning_efforts")
                    for item in models
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                }
            for model in models:
                if not isinstance(model, dict) or not isinstance(model.get("id"), str):
                    continue
                model_id = model["id"].strip()
                description = str(model.get("description") or "").strip()
                if description.casefold() in owners:
                    description = ""
                entry = entries.setdefault(model_id, {**model, "description": description})
                if not entry["description"] and description:
                    entry["description"] = description
        models = entries.values() if eligible is None else [
            {**entries[model_id], "supported_reasoning_efforts": efforts}
            for model_id, efforts in eligible.items()
        ]
        return self._resolve(models, provider_id=provider_id)

    def _resolve(self, entries, *, provider_id=None, engine_id=None):
        models = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            model_id = entry["id"].strip()
            if not model_id:
                continue
            description = self.description(model_id, entry.get("description"),
                                           provider_id=provider_id, engine_id=engine_id)
            models.append({
                **entry, "id": model_id, "label": str(entry.get("label") or model_id),
                "description": description,
            })
        return models
