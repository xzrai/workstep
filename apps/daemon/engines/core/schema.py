"""Engine config schema — backend-defined form templates.

Each engine class exposes a declarative config schema. The settings UI
renders the matching controls (select / text / password / ...) directly from
this JSON, so per-engine configuration stays decoupled from the frontend.
"""

import base64
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Accepted by the assistant configuration envelope across engines. This is
# not a model capability list; adapters decide which values they can execute.
ASSISTANT_THINKING_EFFORTS = (
    "auto", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra",
)


@dataclass(frozen=True)
class EngineConfigOption:
    value: str
    label: str
    label_key: str = ""
    native_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        item: dict[str, Any] = {"value": self.value, "label": self.label}
        if self.label_key:
            item["label_key"] = self.label_key
        if self.native_label:
            item["native_label"] = self.native_label
        return item


@dataclass(frozen=True)
class EngineConfigField:
    key: str
    label: str
    type: str = "text"  # text | password | select | textarea | json | number | checkbox | model_map
    placeholder: str = ""
    options: tuple[EngineConfigOption, ...] | None = None
    required: bool = False
    help: str = ""
    default: Any = ""
    sensitive: bool = False
    # Select values that require explicit user confirmation before saving
    confirm_values: tuple[str, ...] = ()
    # 数值字段的闭区间边界，供前端做即时校验；None 表示不限制。
    number_min: int | None = None
    number_max: int | None = None
    # 结构化编辑类字段（如 model_map）暂不支持步骤级覆盖：步骤表单没有对应控件，
    # 且 merge_config_overrides 会整段替换全局值，语义不可控。
    step_hidden: bool = False
    # Optional capability metadata; does not restrict engine-wide choices.
    model_capability: str = ""
    # ACP session config category. Permission controls belong to the adapter.
    category: str = ""
    # Whether editing this field invalidates connectivity verification.
    # Defaults to False for permission/mode fields and True for other fields.
    affects_connection: bool | None = None
    # Declarative UI localization & menu visibility metadata.
    label_key: str = ""
    show_native_value: bool = False
    settings_hidden_values: tuple[str, ...] = ()
    chat_menu_hidden_values: tuple[str, ...] = ()
    chat_menu_visible: bool = True
    chat_menu_include_default: bool = True
    settings_hidden: bool = False

    def __post_init__(self) -> None:
        if self.affects_connection is None:
            object.__setattr__(self, "affects_connection", self.category != "mode")

    def to_dict(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "placeholder": self.placeholder,
            "options": (
                tuple(option.to_dict() for option in self.options)
                if self.options is not None
                else None
            ),
            "required": self.required,
            "help": self.help,
            "default": self.default,
            "sensitive": self.sensitive,
            "confirm_values": self.confirm_values,
            "step_hidden": self.step_hidden,
            "model_capability": self.model_capability,
            "category": self.category,
            "affects_connection": self.affects_connection,
        }
        if self.number_min is not None:
            item["number_min"] = self.number_min
        if self.number_max is not None:
            item["number_max"] = self.number_max
        if self.label_key:
            item["label_key"] = self.label_key
        if self.show_native_value:
            item["show_native_value"] = True
        if self.settings_hidden_values:
            item["settings_hidden_values"] = list(self.settings_hidden_values)
        if self.chat_menu_hidden_values:
            item["chat_menu_hidden_values"] = list(self.chat_menu_hidden_values)
        if not self.chat_menu_visible:
            item["chat_menu_visible"] = False
        if not self.chat_menu_include_default:
            item["chat_menu_include_default"] = False
        if self.settings_hidden:
            item["settings_hidden"] = True
        return item


@dataclass(frozen=True, slots=True)
class EngineImage:
    """One image attachment passed to an engine call.

    ``path`` points to a local file (absolute); ``url`` may be an http(s)
    URL or a data: URL. Exactly one of the two should be set.
    """

    path: str | None = None
    url: str | None = None
    description: str = ""

    @property
    def reference(self) -> str:
        """Human/markdown-usable reference to this image."""
        return self.path or self.url or ""

    def to_data_url(self) -> str:
        """Return an http(s)/data URL usable by multimodal providers."""
        if self.url:
            return self.url
        if not self.path:
            raise ValueError("EngineImage has neither path nor url")
        data = Path(self.path).read_bytes()
        media_type = mimetypes.guess_type(self.path)[0] or "application/octet-stream"
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{media_type};base64,{encoded}"


def validate_api_base_url(base_url: str) -> str | None:
    """Validate that a provider base URL is a complete HTTP(S) URL."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "API 地址必须是完整的 http:// 或 https:// URL"
    return None
