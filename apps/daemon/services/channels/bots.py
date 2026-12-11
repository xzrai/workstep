"""Global bot registry and routing into existing project/task conversations."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
import uuid
from typing import Awaitable, Callable
from weakref import WeakValueDictionary

from models.task import Task
from models.chat_session import ChatSession
from services.config import config_store
from services.remote_access import ActorSnapshot, actor_context


logger = logging.getLogger(__name__)
CONFIG_KEY = "channel_bots"


from services.channels.base import IncomingMessage, ChannelAdapter
from services.channels.registry import discover_channels
from services.channels.responder import ChatSessionResponder
from services.channels.reply_failure import AssistantReplyError, ReplyWaitTimeout, failure_notice, send_failure_notice


def _sender_actor(message: IncomingMessage, platform: str) -> ActorSnapshot:
    label = discover_channels()[platform].DISPLAY_NAME
    sender_id = message.sender_id.strip() or message.conversation_id
    return ActorSnapshot(
        actor_id=f"channel:{platform}:{sender_id}",
        user_name=message.sender_name.strip() or sender_id,
        username=sender_id,
        device_id=f"channel:{message.bot_id}",
        device_name=label,
        source="channel",
    )


AdapterFactory = Callable[[dict, Callable[[IncomingMessage], Awaitable[None]], Callable[[str, str], Awaitable[None]]], object]


class BotManager:
    def __init__(
        self, store, project_manager, event_bus, coordinator, responder,
        adapter_factories: dict[str, AdapterFactory] | None = None,
        *, workflow_runtime=None,
    ):
        self._store = store
        self._project_manager = project_manager
        self._event_bus = event_bus
        self._coordinator = coordinator
        self._responder = responder
        self._digital_person = None
        self._factories = adapter_factories
        self._registered_channels = None
        self._adapters: dict[str, object] = {}
        self._statuses: dict[str, dict] = {}
        from services.channels.reply_forwarder import ChannelReplyForwarder
        self._reply_forwarder = ChannelReplyForwarder(
            event_bus, project_manager, self._load, self._adapters,
        )
        from services.channels.task_forwarder import ChannelTaskForwarder
        from services.channels.sender import ChannelMessageSender
        self._message_sender = ChannelMessageSender(project_manager, self._load, self._adapters)
        from services.channels.directory import ChannelDirectoryService
        self.directory = ChannelDirectoryService(self._directory_provider)
        self._config_lock = asyncio.Lock()
        self._chat_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = WeakValueDictionary()
        from services.channels.controls import ChannelControls
        self._controls = ChannelControls(store, self._load, self._adapters, coordinator, responder, self._submit_card_answer, workflow_runtime=workflow_runtime, projects=project_manager)
        self._task_forwarder = ChannelTaskForwarder(event_bus, project_manager, self._load, self._adapters, controls=self._controls)
        from services.channels.task_controls import ChannelTaskControls
        self._task_controls = ChannelTaskControls(event_bus, project_manager, self._load, self._controls,
                                                  forwarder=self._task_forwarder)
        self._card_answer_tasks = set()
        self._private_users: dict[str, dict[str, dict]] = {}
        from services.channels.weixin_login import WeixinLogin
        self.weixin_login = WeixinLogin()

    def set_digital_person(self, runtime):
        self._digital_person = runtime
        if isinstance(self._responder, ChatSessionResponder):
            self._responder.set_main_chat(runtime.chats)

    async def _ensure_factories(self) -> None:
        if self._registered_channels is None:
            self._registered_channels = await asyncio.to_thread(discover_channels)
            if self._factories is None:
                self._factories = self._registered_channels

    async def _load(self) -> dict:
        await self._ensure_factories()
        data = await asyncio.to_thread(self._store.get, CONFIG_KEY, {})
        return {
            "bots": list(data.get("bots", [])),
            "groups": list(data.get("groups", [])),
            "sessions": dict(data.get("sessions", {})),
            "session_sources": dict(data.get("session_sources", {})),
            "processed": list(data.get("processed", [])),
            "recent_groups": list(data.get("recent_groups", [])),
        }

    async def _save(self, data: dict) -> None:
        await asyncio.to_thread(self._store.set, CONFIG_KEY, data)

    @staticmethod
    def _public(bot: dict, status: dict | None = None) -> dict:
        return {
            **{key: value for key, value in bot.items() if key not in {"secret", "app_token", "weixin_user_id", "weixin_base_url", "directory_secret", "unlinked_groups"}},
            "has_secret": bool(bot.get("secret")),
            "has_app_token": bool(bot.get("app_token")),
            "has_directory_secret": bool(bot.get("directory_secret")),
            "protocol_version": 1,
            "capabilities": {
                "receive": sorted(discover_channels()[bot["platform"]].CAPABILITIES.receive),
                "send": sorted(discover_channels()[bot["platform"]].CAPABILITIES.send),
                "waiting": discover_channels()[bot["platform"]].CAPABILITIES.waiting,
                "streaming": discover_channels()[bot["platform"]].CAPABILITIES.streaming,
                "cards": discover_channels()[bot["platform"]].CAPABILITIES.cards,
                "directory": discover_channels()[bot["platform"]].CAPABILITIES.directory,
                "directory_fields": list(discover_channels()[bot["platform"]].DIRECTORY_PROVIDER.fields) if discover_channels()[bot["platform"]].DIRECTORY_PROVIDER else [],
                "max_image_bytes": discover_channels()[bot["platform"]].CAPABILITIES.max_image_bytes,
                "max_file_bytes": discover_channels()[bot["platform"]].CAPABILITIES.max_file_bytes,
                "file_extensions": sorted(discover_channels()[bot["platform"]].CAPABILITIES.file_extensions or []),
            },
            "status": (status or {}).get("status", "disabled" if not bot["enabled"] else "connecting"),
            "error": (status or {}).get("error", ""),
        }

    async def list_channel_sessions(self, project_id: str) -> dict:
        return await self._message_sender.sessions(project_id)

    def _directory_provider(self, bot):
        provider = self._registered_channels[bot['platform']].DIRECTORY_PROVIDER
        return provider(bot, self.directory.work).fetch_snapshot if provider else None

    async def directory_bot(self, bot_id, project_id=None):
        from services.channels.directory import DirectoryError
        data = await self._load()
        bot = next((row for row in data['bots'] if row['id'] == bot_id), None)
        if bot is None:
            raise LookupError('Robot does not exist')
        if project_id is not None and bot['default_project_id'] != project_id:
            raise PermissionError('The robot does not belong to this project')
        if not self._registered_channels[bot['platform']].DIRECTORY_PROVIDER:
            raise DirectoryError('directory_unsupported', 'This channel does not support the address book')
        return bot

    def _validate_directory(self, bot):
        if not bot.get('directory_enabled'):
            return
        provider = self._registered_channels[bot['platform']].DIRECTORY_PROVIDER
        if provider is None:
            raise ValueError('This channel does not support the address book')
        if not all(str(bot.get(key) or '').strip() for key in provider.fields):
            raise ValueError('Please provide complete credentials for the contacts application')

    async def send_message(self, **values) -> dict:
        user_name, contact_id = values.pop('user_name', None), values.pop('contact_id', None)
        if user_name or contact_id:
            bot = await self.directory_bot(values.get('bot_id'), values['project_id'])
            values['user_id'] = await self.directory.resolve(bot, user_name=user_name, contact_id=contact_id)
        return await self._message_sender.send(**values)

    async def send_schedule_notification(self, **values) -> dict:
        return await self._message_sender.send_schedule_notification(**values)

    async def list_bots(self) -> list[dict]:
        data = await self._load()
        bindings = [dict(row) for row in data["groups"]]
        by_project: dict[str, list[dict]] = {}
        for row in bindings:
            row["task_title"] = row["task_id"]
            row["project_name"] = row["project_id"]
            project = self._project_manager.get_project_by_id(row["project_id"])
            if project:
                row["project_name"] = project.name
                by_project.setdefault(project.id, []).append(row)

        async def load_tasks(project_id, rows):
            ids = {row["task_id"] for row in rows}
            def operation(_project):
                return {task.id: task.title for task in Task.select(Task.id, Task.title).where(Task.id.in_(ids))}
            titles = await self._project_manager.run_db(project_id, operation)
            for row in rows:
                row["task_title"] = titles.get(row["task_id"], row["task_id"])

        await asyncio.gather(*(load_tasks(project_id, rows) for project_id, rows in by_project.items()))
        return [{**self._public(bot, self._statuses.get(bot["id"])),
                 "task_bindings": [row for row in bindings if row["bot_id"] == bot["id"]]}
                for bot in data["bots"]]

    async def private_whitelist(self, bot_id: str, *, scope: str = "private") -> dict:
        data = await self._load()
        bot = next((row for row in data["bots"] if row["id"] == bot_id), None)
        if bot is None:
            raise LookupError("Robot does not exist")
        config = bot.get(f"{scope}_whitelist", {"enabled": False, "users": []})
        if scope == "group":
            recent = await self.recent_groups(bot_id)
            candidates = {row["group_id"]: {
                "group_id": row["group_id"],
                "group_name": row.get("group_name") or row.get("conversation_title", ""),
            } for row in recent}
            groups = []
            for row in config.get("groups", []):
                current = candidates.get(row["group_id"], {})
                resolved = {"group_id": row["group_id"], "group_name": current.get("group_name") or row.get("group_name", "")}
                candidates[row["group_id"]] = resolved
                groups.append(resolved)
            return {"enabled": config["enabled"], "groups": groups, "candidates": list(candidates.values())}
        candidates = dict(self._private_users.get(bot_id, {}))
        candidates.update({user["sender_id"]: user for user in config["users"]})
        return {**config, "candidates": list(candidates.values())}

    async def save_private_whitelist(self, bot_id: str, enabled: bool, users: list[dict], *, scope: str = "private") -> dict:
        id_field, name_field = ("group_id", "group_name") if scope == "group" else ("sender_id", "sender_name")
        normalized = {}
        for user in users:
            sender_id = user[id_field].strip()
            if not sender_id:
                raise ValueError("User identifier cannot be empty")
            normalized[sender_id] = {id_field: sender_id, name_field: user.get(name_field, "").strip()}
        async with self._config_lock:
            data = await self._load()
            bot = next((row for row in data["bots"] if row["id"] == bot_id), None)
            if bot is None:
                raise LookupError("Robot does not exist")
            bot[f"{scope}_whitelist"] = {"enabled": enabled, "groups" if scope == "group" else "users": list(normalized.values())}
            await self._save(data)
        return await self.private_whitelist(bot_id, scope=scope)

    async def _validate_target(self, kind: str, project_id: str, task_id: str) -> None:
        if kind not in {"", "project", "task"}:
            raise ValueError("Invalid binding target type")
        if not kind:
            return
        if not self._project_manager.get_project_by_id(project_id):
            raise ValueError("Project not found")
        if kind == "task":
            if not task_id:
                raise ValueError("Please select a task")
            exists = await self._project_manager.run_db(
                project_id,
                lambda _project: Task.get_or_none(Task.id == task_id) is not None,
            )
            if not exists:
                raise ValueError("Task not found")

    async def create_bot(self, values: dict) -> dict:
        await self._ensure_factories()
        platform = str(values.get("platform") or "")
        login_id = str(values.get('login_id') or '')
        if platform == 'weixin':
            values = {**values, **self.weixin_login.credentials(login_id)}
        name = str(values.get("name") or "").strip()
        app_id = str(values.get("app_id") or "").strip()
        secret = str(values.get("secret") or "").strip()
        app_token = str(values.get("app_token") or "").strip()
        if platform == "telegram":
            app_id = secret.partition(":")[0]
            if not app_id.isdecimal() or not secret.partition(":")[2]:
                raise ValueError("Invalid Telegram Bot Token format")
        if platform == "slack" and not app_token:
            raise ValueError("Slack App-Level Token is required")
        kind = str(values.get("default_target_type") or "")
        project_id = str(values.get("default_project_id") or "")
        task_id = str(values.get("default_task_id") or "")
        if platform not in self._factories or not name or not app_id or not secret:
            raise ValueError("Platform, name, and credentials are all required")
        await self._validate_target(kind, project_id, task_id)
        bot = {
            "id": str(uuid.uuid4()), "platform": platform, "name": name,
            "app_id": app_id, "secret": secret,
            **({key: values[key] for key in ('weixin_user_id', 'weixin_base_url')} if platform == 'weixin' else {}),
            **({"app_token": app_token} if platform == "slack" else {}),
            "card_template_id": str(values.get("card_template_id") or "").strip(),
            "review_card_template_id": str(values.get("review_card_template_id") or "").strip(),
            "directory_enabled": bool(values.get("directory_enabled", False)),
            **{key: str(values.get(key) or "").strip() for key in ("directory_corp_id", "directory_agent_id", "directory_secret")},
            "enabled": bool(values.get("enabled", False)),
            "default_target_type": kind,
            "default_project_id": project_id if kind else "",
            "default_task_id": task_id if kind == "task" else "",
        }
        self._validate_directory(bot)
        async with self._config_lock:
            data = await self._load()
            if any(row["platform"] == platform and row["app_id"] == app_id for row in data["bots"]):
                raise ValueError("A bot for this platform has already been added")
            data["bots"].append(bot)
            await self._save(data)
            if platform == 'weixin':
                self.weixin_login.consume(login_id)
        if bot["enabled"]:
            await self._start_bot(bot)
        return self._public(bot, self._statuses.get(bot["id"]))

    async def update_bot(self, bot_id: str, values: dict) -> dict:
        async with self._config_lock:
            data = await self._load()
            bot = next((row for row in data["bots"] if row["id"] == bot_id), None)
            if bot is None:
                raise LookupError("Robot does not exist")
            updated = dict(bot)
            login_id = str(values.get('login_id') or '')
            if bot['platform'] == 'weixin':
                if login_id:
                    credentials = self.weixin_login.credentials(login_id, bot_id)
                    if credentials['weixin_user_id'] != bot.get('weixin_user_id'):
                        raise ValueError('Please rescan with the originally bound WeChat; for other WeChats, please add a new bot')
                    updated.update(credentials)
                # Weixin credentials can only come from a completed server-side QR receipt.
                values = {key: value for key, value in values.items() if key not in {'app_id', 'secret'}}
            for key in ("name", "app_id", "default_target_type", "default_project_id", "default_task_id", "enabled", "card_template_id", "review_card_template_id", "directory_enabled", "directory_corp_id", "directory_agent_id"):
                if key in values:
                    updated[key] = values[key]
            if str(values.get("directory_secret") or "").strip():
                updated["directory_secret"] = str(values["directory_secret"]).strip()
            if str(values.get("secret") or "").strip():
                updated["secret"] = str(values["secret"]).strip()
            if bot["platform"] == "slack":
                if str(values.get("app_token") or "").strip():
                    updated["app_token"] = str(values["app_token"]).strip()
                if not updated.get("app_token"):
                    raise ValueError("Slack App-Level Token is required")
            if bot["platform"] == "telegram":
                updated["app_id"] = updated["secret"].partition(":")[0]
                if not updated["app_id"].isdecimal() or not updated["secret"].partition(":")[2]:
                    raise ValueError("Invalid Telegram Bot Token format")
            updated["name"] = str(updated["name"]).strip()
            updated["app_id"] = str(updated["app_id"]).strip()
            updated["default_target_type"] = str(updated["default_target_type"] or "")
            updated["default_project_id"] = str(updated["default_project_id"] or "")
            updated["default_task_id"] = str(updated["default_task_id"] or "")
            updated["enabled"] = bool(updated["enabled"])
            for key in ("directory_corp_id", "directory_agent_id"):
                updated[key] = str(updated.get(key) or "").strip()
            updated["card_template_id"] = str(updated.get("card_template_id") or "").strip()
            updated["review_card_template_id"] = str(updated.get("review_card_template_id") or "").strip()
            if not updated["default_target_type"]:
                updated["default_project_id"] = ""
            if updated["default_target_type"] != "task":
                updated["default_task_id"] = ""
            if not updated["name"] or not updated["app_id"]:
                raise ValueError("Name and platform application identifier cannot be empty")
            await self._validate_target(
                updated["default_target_type"], updated["default_project_id"],
                updated["default_task_id"],
            )
            if any(row["id"] != bot_id and row["platform"] == bot["platform"] and row["app_id"] == updated["app_id"] for row in data["bots"]):
                raise ValueError("A bot for this platform has already been added")
            self._validate_directory(updated)
            data["bots"] = [updated if row["id"] == bot_id else row for row in data["bots"]]
            await self._save(data)
            if bot['platform'] == 'weixin' and login_id:
                self.weixin_login.consume(login_id)
        await self._stop_bot(bot_id)
        self.directory.configure(updated)
        if bot['platform'] == 'weixin' and bot['app_id'] != updated['app_id']:
            from services.channels.weixin_state import WeixinState
            await WeixinState(bot).delete()
        if updated["enabled"]:
            await self._start_bot(updated)
        return self._public(updated, self._statuses.get(bot_id))

    async def delete_bot(self, bot_id: str) -> None:
        async with self._config_lock:
            data = await self._load()
            if not any(row["id"] == bot_id for row in data["bots"]):
                raise LookupError("Robot does not exist")
            removed = next(row for row in data['bots'] if row['id'] == bot_id)
            data["bots"] = [row for row in data["bots"] if row["id"] != bot_id]
            data["groups"] = [row for row in data["groups"] if row["bot_id"] != bot_id]
            data["sessions"] = {key: value for key, value in data["sessions"].items() if not key.startswith(f"{bot_id}:")}
            await self._save(data)
        await self._stop_bot(bot_id)
        self.directory.remove(bot_id)
        if removed['platform'] == 'weixin':
            from services.channels.weixin_state import WeixinState
            await WeixinState(removed).delete()
        self._statuses.pop(bot_id, None)
        self._private_users.pop(bot_id, None)

    async def bind_session_group(self, session_id: str, project_id: str, task_id: str) -> dict:
        data = await self._load()
        key = next((key for key, mapped in data["sessions"].items() if mapped == session_id), "")
        if not key:
            raise LookupError("Channel session does not exist or has been reset")
        bot_id, conversation_type, group_id = key.split(":", 2)
        if conversation_type != "group":
            raise ValueError("Only group chat sessions can be bound to tasks")
        source = data["session_sources"].get(session_id, {})
        if source.get("project_id") != project_id:
            raise ValueError("The task must belong to the project of the current channel session")
        return await self.bind_group(project_id, task_id, bot_id, group_id, source_session_id=session_id)

    async def bind_group(self, project_id: str, task_id: str, bot_id: str, group_id: str, group_name: str | None = None, *, source_session_id: str = "") -> dict:
        group_id = group_id.strip()
        if not group_id:
            raise ValueError("Group ID cannot be empty")
        await self._validate_target("task", project_id, task_id)
        async with self._config_lock:
            data = await self._load()
            bot = next((row for row in data["bots"] if row["id"] == bot_id), None)
            if source_session_id:
                key = f"{bot_id}:group:{group_id}"
                if data["sessions"].get(key) != source_session_id or data["session_sources"].get(source_session_id, {}).get("project_id") != project_id:
                    raise LookupError("Channel session does not exist or has been reset")
                if not bot or bot.get("default_project_id") != project_id:
                    raise ValueError("Channel bot has been re-bound to the project")
            if bot is None:
                raise ValueError("Robot does not exist")
            if bot['platform'] == 'weixin':
                raise ValueError('WeChat ClawBot only supports private chats and cannot be bound to group chats')
            conflict = next((row for row in data["groups"] if row["bot_id"] == bot_id and row["group_id"] == group_id), None)
            if conflict and (conflict["project_id"], conflict["task_id"]) != (project_id, task_id):
                raise ValueError("This bot group is already linked to another task")
            binding = {"bot_id": bot_id, "group_id": group_id, "project_id": project_id, "task_id": task_id}
            recent = next((row for row in data["recent_groups"] if row["bot_id"] == bot_id and row["group_id"] == group_id), {})
            binding["group_name"] = (group_name.strip() if group_name is not None else
                (conflict or recent).get("group_name", ""))
            if group_id in bot.get("unlinked_groups", []):
                bot["unlinked_groups"].remove(group_id)
            if conflict:
                conflict.update(binding)
            else:
                data["groups"].append(binding)
            await self._save(data)
            return binding

    async def list_task_groups(self, project_id: str, task_id: str) -> list[dict]:
        data = await self._load()
        rows = [dict(row) for row in data["groups"] if row["project_id"] == project_id and row["task_id"] == task_id]
        bot_ids = {row["bot_id"] for row in rows if not row.get("group_name")}
        recent = await asyncio.gather(*(self.recent_groups(bot_id) for bot_id in bot_ids))
        names = {(row["bot_id"], row["group_id"]): row.get("group_name") or row.get("conversation_title", "")
                 for groups in recent for row in groups}
        for row in rows:
            if not row.get("group_name"):
                row["group_name"] = names.get((row["bot_id"], row["group_id"]), "")
        return rows

    async def remove_task_bindings(self, project_id: str, task_id: str, *,
                                   notify_group: tuple[str, str] | None = None) -> str | None:
        removed_origin = False
        async with self._config_lock:
            data = await self._load()
            origin_binding = next((row for row in data['groups']
                                   if (row['bot_id'], row['group_id']) == notify_group), None) if notify_group else None
            if origin_binding is not None:
                removed_origin = (origin_binding['project_id'], origin_binding['task_id']) == (project_id, task_id)
            data["groups"] = [row for row in data["groups"] if (row["project_id"], row["task_id"]) != (project_id, task_id)]
            for bot in data["bots"]:
                if (bot["default_target_type"] == "task" and bot["default_project_id"] == project_id
                        and bot["default_task_id"] == task_id):
                    if notify_group and bot['id'] == notify_group[0] and origin_binding is None:
                        removed_origin = True
                    bot.update(default_target_type="project", default_task_id="")
            adapter = self._adapters.get(notify_group[0]) if notify_group and removed_origin else None
            await self._save(data)
        if notify_group is None:
            return None
        if not removed_origin:
            return 'skipped'
        return await self._send_binding_notice(adapter, *notify_group, 'This WorkStep task has been archived.')

    async def unbind_group(self, project_id: str, task_id: str, bot_id: str, group_id: str, *, notify: bool = False) -> str | None:
        async with self._config_lock:
            data = await self._load()
            remaining = [row for row in data["groups"] if (row["project_id"], row["task_id"], row["bot_id"], row["group_id"]) != (project_id, task_id, bot_id, group_id)]
            if len(remaining) == len(data["groups"]):
                return "skipped" if notify else None
            bot = next(row for row in data["bots"] if row["id"] == bot_id)
            bot.setdefault("unlinked_groups", []).append(group_id)
            data["groups"] = remaining
            adapter = self._adapters.get(bot_id) if notify else None
            await self._save(data)
            # In-flight and queued handlers retain this lock and can detect revocation
            # even if the group is immediately bound again.
            self._chat_locks.pop((bot_id, "group", group_id), None)
        if not notify:
            return None
        return await self._send_binding_notice(adapter, bot_id, group_id, "This group has been unlinked from its WorkStep task.")

    async def _send_binding_notice(self, adapter, bot_id: str, group_id: str, text: str) -> str:
        if adapter is None:
            return "failed"
        recipient = IncomingMessage(bot_id=bot_id, message_id=str(uuid.uuid4()), conversation_type="group",
                                    conversation_id=group_id, sender_id="", text="")
        try:
            await asyncio.wait_for(adapter.send_text(recipient, text), timeout=15)
        except Exception as exc:
            logger.warning("Failed to send task binding notice for bot %s: %s", bot_id, type(exc).__name__)
            return "failed"
        return "sent"

    async def recent_groups(self, bot_id: str) -> list[dict]:
        data = await self._load()
        rows = [dict(row) for row in data["recent_groups"] if row["bot_id"] == bot_id]
        bot = next((row for row in data["bots"] if row["id"] == bot_id), {})
        lookups: dict[str, list[tuple[dict, str]]] = {}
        for row in rows:
            session_id = data["sessions"].get(f"{bot_id}:group:{row['group_id']}")
            source = data["session_sources"].get(session_id, {})
            project_id = source.get("project_id") or bot.get("default_project_id")
            if session_id and project_id and self._project_manager.get_project_by_id(project_id):
                lookups.setdefault(project_id, []).append((row, session_id))
        async def load_titles(project_id, items):
            ids = [session_id for _, session_id in items]
            def operation(_project):
                return {session.id: session.title for session in ChatSession.select(ChatSession.id, ChatSession.title).where(ChatSession.id.in_(ids))}
            titles = await self._project_manager.run_db(project_id, operation)
            for row, session_id in items:
                row["conversation_title"] = titles.get(session_id, "")
        await asyncio.gather(*(load_titles(project_id, items) for project_id, items in lookups.items()))
        return rows

    async def start(self) -> None:
        await self._reply_forwarder.start()
        await self._task_forwarder.start()
        await self._task_controls.start()
        data = await self._load()
        for bot in data["bots"]:
            if bot["enabled"]:
                await self._start_bot(bot)

    async def shutdown(self) -> None:
        await self.directory.close()
        await self.weixin_login.close()
        await self._task_controls.shutdown()
        await self._task_forwarder.shutdown()
        await self._reply_forwarder.shutdown()
        for task in tuple(self._card_answer_tasks):
            task.cancel()
        if self._card_answer_tasks:
            await asyncio.gather(*self._card_answer_tasks, return_exceptions=True)
        for bot_id in tuple(self._adapters):
            await self._stop_bot(bot_id)
        shutdown = getattr(self._responder, "shutdown", None)
        if shutdown:
            await shutdown()

    async def _start_bot(self, bot: dict) -> None:
        self.directory.configure(bot)
        bot_id = bot["id"]
        factory = self._factories[bot["platform"]]
        adapter = factory(
            bot,
            self.handle_message,
            lambda status, error, bot_id=bot_id: self._state_changed(bot_id, status, error),
        )
        self._adapters[bot_id] = adapter
        if isinstance(adapter, ChannelAdapter):
            adapter.set_action_handler(self._handle_card_action)
        await self._state_changed(bot_id, "connecting", "")
        try:
            await adapter.start()
        except Exception as exc:
            logger.exception("Failed to start channel bot %s", bot_id)
            await self._state_changed(bot_id, "error", str(exc))

    async def _stop_bot(self, bot_id: str) -> None:
        adapter = self._adapters.pop(bot_id, None)
        if adapter is not None:
            await adapter.stop()
        await self._state_changed(bot_id, "disabled", "")

    async def _state_changed(self, bot_id: str, status: str, error: str) -> None:
        self._statuses[bot_id] = {"status": status, "error": error}
        await self._event_bus.publish({
            "type": "CUSTOM", "name": "channel.bot_state",
            "value": {"bot_id": bot_id, "status": status, "error": error},
            "channel": "channel_bots",
        })

    async def _submit_card_answer(self, message):
        # Ordinary answers may queue; platform callback ACKs must return first.
        task = asyncio.create_task(self.handle_message(message))
        self._card_answer_tasks.add(task)
        task.add_done_callback(self._card_answer_tasks.discard)

    async def _handle_card_action(self, click, on_claimed=None):
        try:
            return await self._controls.handle(click, on_claimed=on_claimed)
        except Exception:
            logger.exception("Channel button action failed")
            return "操作失败，请重试，或到 WorkStep 查看当前状态。"

    async def handle_message(self, message: IncomingMessage) -> None:
        key = (message.bot_id, message.conversation_type, message.conversation_id)
        lock = self._chat_locks.setdefault(key, asyncio.Lock())
        await self._route_message(message, lock)

    async def _route_message(self, message: IncomingMessage, lock: asyncio.Lock) -> None:
        if not message.message_id or not message.conversation_id or (not message.text.strip() and not message.attachments and message.quote is None):
            return
        def route_active():
            return self._chat_locks.get((message.bot_id, message.conversation_type, message.conversation_id)) is lock

        async with self._config_lock:
            data = await self._load()
            bot = next((row for row in data["bots"] if row["id"] == message.bot_id), None)
            if not bot or not bot["enabled"] or message.bot_id not in self._adapters:
                return
            if message.conversation_type == "group" and message.conversation_id in bot.get("unlinked_groups", []):
                return
            if message.sender_id:
                self._private_users.setdefault(message.bot_id, {})[message.sender_id] = {
                    "sender_id": message.sender_id, "sender_name": message.sender_name or message.sender_id,
                }
            if message.conversation_type == "group":
                previous = next((row for row in data["recent_groups"] if row["bot_id"] == message.bot_id and row["group_id"] == message.conversation_id), {})
                bound = next((row for row in data["groups"] if row["bot_id"] == message.bot_id and row["group_id"] == message.conversation_id), {})
                name = bound.get("group_name") or message.conversation_name or previous.get("group_name", "")
                message = replace(message, conversation_name=name)
                recent = {"bot_id": message.bot_id, "group_id": message.conversation_id, "group_name": name,
                          "sender_id": message.sender_id, "sender_name": message.sender_name or message.sender_id}
                data["recent_groups"] = [recent] + [row for row in data["recent_groups"]
                    if (row["bot_id"], row["group_id"]) != (message.bot_id, message.conversation_id)][:49]
            whitelist = bot.get("group_whitelist" if message.conversation_type == "group" else "private_whitelist", {})
            if whitelist.get("enabled"):
                if message.conversation_type == "group":
                    if message.conversation_id not in {row["group_id"] for row in whitelist.get("groups", [])}:
                        await self._save(data)
                        return
                elif not message.sender_id or message.sender_id not in {user["sender_id"] for user in whitelist.get("users", [])}:
                    return
            dedupe_key = f"{message.bot_id}:{message.message_id}"
            if dedupe_key in data["processed"]:
                return
            self.directory.observe_sender(message.bot_id, message.sender_id)
            data["processed"].append(dedupe_key)
            data["processed"] = data["processed"][-1000:]
            await self._save(data)
        adapter = self._adapters.get(message.bot_id)
        if adapter is None:
            return
        kind = project_id = task_id = ""
        stage = "processing"
        try:
            binding = next((row for row in data["groups"] if row["bot_id"] == message.bot_id and row["group_id"] == message.conversation_id), None) if message.conversation_type == "group" else None
            kind = "task" if binding else bot["default_target_type"]
            project_id = binding["project_id"] if binding else bot["default_project_id"]
            task_id = binding["task_id"] if binding else bot["default_task_id"]
            # Explicit task groups keep their existing owner. Digital-person bindings
            # only redirect selected peers; unrelated conversations retain the bot route.
            from services.digital_person_channels import get_bindings
            from services.digital_person import get_profile
            profile, peers = await asyncio.gather(asyncio.to_thread(get_profile), asyncio.to_thread(get_bindings))
            digital_peer = next((peer for peer in peers if
                peer['bot_id'] == message.bot_id and peer['conversation_type'] == message.conversation_type
                and peer['conversation_id'] == message.conversation_id), None)
            use_main_session = bool(kind != 'task' and profile.enabled and digital_peer
                                    and digital_peer.get('use_main_session') and message.conversation_type == 'single')
            if kind != 'task' and profile.enabled and digital_peer:
                from services.customization_workspace import ensure_default_workspace
                home = await ensure_default_workspace(self._project_manager)
                kind, project_id, task_id = 'project', home.id, ''
            if not kind or not project_id:
                return
            from agent_assistants.context_commands import reset_command
            review_reply = (None if reset_command(message.text) is not None
                            else await self._controls.review_message(message))
            if not route_active():
                return
            if review_reply is not None:
                stage = "delivery"
                await adapter.send_text(message, review_reply)
                return
            start_reply = (adapter.start_reply if adapter.CAPABILITIES.waiting else None) if isinstance(adapter, ChannelAdapter) else getattr(adapter, "start_reply", None)
            if start_reply is not None:
                try:
                    await start_reply(message)
                except Exception:
                    logger.warning("Failed to start channel waiting reply", exc_info=True)
            from services.channels.reply_stream import ChannelReplyStream
            from services.channels.file_links import ChannelFileLinks
            file_links = ChannelFileLinks(self._project_manager.get_project_by_id(project_id))
            async def send_progress(converted):
                if route_active():
                    await adapter.update_reply(message, converted)

            stream = ChannelReplyStream(lambda text: file_links.send_progress(send_progress, text)) if (
                isinstance(adapter, ChannelAdapter) and adapter.supports_streaming_reply(message)
                and (kind != "task" or not self._task_forwarder.running)
            ) else None
        except Exception as exc:
            if route_active():
                await self._report_reply_failure(adapter, message, exc, stage=stage, project_id=project_id, task_id=task_id)
            return
        control_scope = session_id = reply_message_id = None
        previous_failure = ""
        try:
            async with lock:
                try:
                    if not route_active():
                        return
                    if message.attachments or message.quote is not None:
                        from services.channels.media import incoming_content
                        project = self._project_manager.get_project_by_id(project_id)
                        if project is None:
                            raise ValueError("Project not found")
                        remainder = reset_command(message.text)
                        media_message = replace(message, text=remainder) if remainder is not None else message
                        content = await incoming_content(project, adapter, media_message)
                        # Quote wrappers must not hide a leading host control.
                        if remainder is not None:
                            content = f"/clear\n{content}".strip()
                        message = replace(message, text=content, quote=None)
                    if kind == "task":
                        await self._validate_target("task", project_id, task_id)
                        reply = await self._task_reply(
                            project_id, task_id, message, bot["platform"], route_active,
                            on_progress=stream.update if stream else None,
                        )
                    else:
                        session_key = f"{message.bot_id}:{message.conversation_type}:{message.conversation_id}"
                        async with self._config_lock:
                            latest = await self._load()
                        session_id = latest["sessions"].get(session_key)
                        if use_main_session:
                            if self._digital_person is None:
                                raise ValueError('Digital hub main session is unavailable')
                            session_id = (await self._digital_person.main_session())['id']
                        source_project = latest["session_sources"].get(session_id, {}).get("project_id")
                        if source_project and source_project != project_id:
                            session_id = None
                        reported_group_name = message.conversation_name
                        if session_id and message.conversation_type == "group" and not reported_group_name:
                            def existing_title(_project):
                                return ChatSession.select(ChatSession.title).where(ChatSession.id == session_id).scalar() or ""
                            title = await self._project_manager.run_db(project_id, existing_title)
                            message = replace(message, conversation_name=title)
                        async def on_accepted(accepted_session_id: str) -> None:
                            nonlocal session_id, previous_failure
                            session_id = accepted_session_id
                            if use_main_session:
                                # Preserve the independent route for switching back. Do not
                                # make the main chat a channel route or overwrite its source.
                                return
                            async with self._config_lock:
                                current = await self._load()
                                current["sessions"][session_key] = accepted_session_id
                                previous_source = current["session_sources"].get(accepted_session_id, {})
                                previous_failure = previous_source.get("last_reply_failure") or ""
                                current["session_sources"][accepted_session_id] = {
                                    "project_id": project_id,
                                    **({"last_reply_failure": previous_failure} if previous_failure else {}),
                                    "conversation_type": message.conversation_type,
                                    "conversation_id": message.conversation_id,
                                    "peer_name": (message.sender_name or message.sender_id)
                                    if message.conversation_type == "single" else (message.conversation_name or message.conversation_id),
                                    "group_name": reported_group_name,
                                    "sender_id": message.sender_id,
                                    "sender_name": message.sender_name or message.sender_id,
                                    "initiator_id": previous_source.get("initiator_id", message.sender_id),
                                    "initiator_name": previous_source.get("initiator_name", message.sender_name or message.sender_id),
                                }
                                await self._save(current)
                            await self._event_bus.publish({
                                "type": "CUSTOM", "name": "channel.session_changed",
                                "channel": "channel_bots", "project_id": project_id,
                            })
                        async def on_started(accepted_session_id, assistant_message_id, turn_id):
                            nonlocal control_scope, reply_message_id
                            reply_message_id = assistant_message_id
                            if not route_active():
                                return
                            control_scope = await self._controls.begin(message, project_id,
                                session_id=accepted_session_id, assistant_message_id=assistant_message_id, turn_id=turn_id)
                        async def on_event(event):
                            if control_scope:
                                await self._controls.event(control_scope, event)
                        with actor_context(_sender_actor(message, bot["platform"])):
                            if isinstance(self._responder, ChatSessionResponder):
                                session_id, reply = await self._responder(
                                    project_id, session_id, message.text, "chat_session" if use_main_session else "channel_chat", "",
                                    on_accepted=on_accepted,
                                    on_progress=stream.update if stream else None,
                                    on_started=on_started, on_event=on_event,
                                    title=(message.conversation_name if message.conversation_type == "group"
                                           else message.sender_name or message.sender_id),
                                    **({'message_context': {'channel_source': {
                                        'platform': bot['platform'], 'bot_id': bot['id'], 'bot_name': bot['name'],
                                        'conversation_type': message.conversation_type, 'conversation_id': message.conversation_id,
                                        'sender_id': message.sender_id, 'sender_name': message.sender_name or message.sender_id,
                                        'use_main_session': True,
                                    }}} if use_main_session else {}),
                                )
                            else:
                                session_id, reply = await self._responder(
                                    project_id, session_id, message.text, "chat_session" if use_main_session else "channel_chat", "",
                                )
                                await on_accepted(session_id)
                    if stream:
                        await stream.close()
                    if reply or (start_reply is not None and kind != "task"):
                        stage = "delivery"
                        text = reply or "处理完成，暂无回复内容。"
                        if isinstance(adapter, ChannelAdapter):
                            from services.channels.media import outgoing_content
                            project = self._project_manager.get_project_by_id(project_id)
                            outgoing = await outgoing_content(project, adapter, text, file_links=file_links)
                            if route_active():
                                await adapter.send(message, outgoing)
                        else:
                            converted = await file_links.convert(text)
                            if route_active():
                                await adapter.send_text(message, converted)
                    if session_id and previous_failure:
                        await self._remember_reply_failure(session_id, "")
                except Exception as exc:
                    if stream:
                        await stream.close()
                    if not route_active():
                        return
                    await self._report_reply_failure(
                        adapter, message, exc, stage=stage, project_id=project_id,
                        task_id=task_id if kind == "task" else "", session_id=session_id,
                        reply_message_id=reply_message_id,
                    )
        finally:
            if stream:
                await stream.close()
            if control_scope:
                await self._controls.finish(control_scope)
            if isinstance(adapter, ChannelAdapter):
                adapter.release_reply(message)

    async def _remember_reply_failure(self, session_id, text):
        try:
            async with self._config_lock:
                current = await self._load()
                source = current["session_sources"].get(session_id)
                if source is not None and (source.get("last_reply_failure") or "") != text:
                    if text:
                        source["last_reply_failure"] = text
                    else:
                        source.pop("last_reply_failure", None)
                    await self._save(current)
        except Exception:
            logger.exception("Failed to record channel reply outcome for session %s", session_id)

    async def _report_reply_failure(
        self, adapter, message, exc, *, stage, project_id, task_id, session_id=None, reply_message_id=None,
    ):
        if isinstance(exc, (AssistantReplyError, ReplyWaitTimeout)) and stage != "delivery":
            stage = "execution"
        text = failure_notice(exc, stage, task=bool(task_id))
        logger.error("Channel reply failed at %s for %s message %s",
                     stage, message.bot_id, message.message_id, exc_info=exc)
        if session_id:
            await self._remember_reply_failure(session_id, text)
        delivered = await send_failure_notice(adapter, message, text)
        await self._event_bus.publish({
            "type": "CUSTOM", "name": "channel_bots.reply_error", "channel": "channel_bots",
            "project_id": project_id, "task_id": task_id or None, "session_id": session_id,
            "value": {"message_id": reply_message_id, "bot_id": message.bot_id, "stage": stage,
                      "error": text, "notice_delivered": delivered},
        })

    async def _task_reply(
        self, project_id: str, task_id: str, message: IncomingMessage, platform: str, route_active: Callable[[], bool],
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        queue = self._event_bus.subscribe(lambda event: (
            event.get("project_id") == project_id
            and event.get("task_id") == task_id
            and event.get("channel") == "coordinator"
        ))
        control_scope = None
        try:
            actor = _sender_actor(message, platform)
            with actor_context(actor):
                from services.channels.source_prompt import message_source
                accepted = await self._coordinator.submit_message(
                    project_id, task_id, message.text,
                    f"channel:{message.bot_id}:{message.message_id}",
                    author_name=actor.user_name,
                    channel_source=message_source(message, platform),
                )
            if not route_active():
                return ""
            forwarded = self._task_forwarder.register_origin(project_id, task_id, accepted.assistant_message_id, message)
            control_scope = await self._controls.begin(message, project_id, task_id=task_id,
                assistant_message_id=accepted.assistant_message_id, turn_id=getattr(accepted, "turn_id", ""), title='@协调')
            reply = ""
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=600)
                except TimeoutError as exc:
                    raise ReplyWaitTimeout from exc
                if not route_active():
                    return ""
                if event.get("messageId") != accepted.assistant_message_id:
                    continue
                await self._controls.event(control_scope, event)
                if event.get("type") == "TEXT_MESSAGE_CHUNK":
                    reply += str(event.get("delta") or "")
                    if on_progress is not None:
                        on_progress(reply)
                elif event.get("type") == "TEXT_MESSAGE_CONTENT":
                    reply = str(event.get("content") or "")
                    if on_progress is not None:
                        on_progress(reply)
                elif event.get("type") == "TEXT_MESSAGE_END":
                    if forwarded:
                        await self._task_forwarder.wait(project_id, task_id, accepted.assistant_message_id)
                        return ""
                    if event.get("status") in {"stopped", "cancelled"}:
                        return "已停止。"
                    if event.get("status") != "succeeded":
                        raise AssistantReplyError(str(event.get("error") or ""))
                    if event.get("content") is not None:
                        reply = str(event["content"])
                    return reply
                # Engine cancellation may emit RUN_ERROR before the coordinator
                # persists and publishes TEXT_MESSAGE_END(status="stopped").
                # Only that final message status decides this request's outcome.
        finally:
            if control_scope:
                await self._controls.finish(control_scope)
            self._event_bus.unsubscribe(queue)
