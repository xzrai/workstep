"""Chat-session engine handoff and native/history-backed forks."""

import asyncio
import json
import logging
from typing import Any

from agent_assistants.base import validate_provider_override
from agent_assistants.chat_row_persistence import ChatRowPersistence, _from_iso, _load_json
from agent_assistants.context_handoff import append_handoff_log, compile_handoff
from agent_assistants.session_state import provider_context_changed
from engines.core.registry import create_engine
from services.model_orchestration import is_chain
from services.business_ids import new_id
from models.chat_session import ChatMessage, ChatSession
from models.fields import utc_now
from services.chat_permissions import is_valid_permission_mode, validate_permission_selection
from services.chat_response_review import context_messages
from services.engine_efforts import is_supported_effort

logger = logging.getLogger(__name__)


class ChatSessionTransitions:
    """Session transitions; mixed into ChatSessionModule for its runtime state."""

    def get_execution_config(self, project_id: str, session_id: str) -> dict:
        """Read one shared configuration snapshot inside the project DB executor."""
        with self._project_ctx(project_id):
            row = ChatSession.get_or_none(
                ChatSession.id == session_id, ChatSession.project_id == project_id,
            )
            if row is None or row.kind != "ordinary":
                raise ValueError("Chat session not found")
            return {
                "id": row.id, "project_id": project_id,
                **{key: getattr(row, key) for key in (
                    "engine", "provider_id", "model", "fast_model", "vision_model",
                    "thinking_effort", "service_tier", "execution_config_revision", "permission_mode",
                    "model_source",
                )},
                "pending_handoff": self._pending_handoff_view(row),
                **({"response_review": _load_json(row.response_review_json, None)} if row.response_review_json else {}),
            }

    def update_execution_config(self, project_id: str, session_id: str, changes: dict) -> dict:
        """Patch only explicitly changed model/options; endpoint changes use handoff."""
        if "response_review" in changes:
            if len(changes) != 1 or not isinstance(changes["response_review"], dict):
                raise ValueError("Save review settings separately from reply engine settings.")
            return self.update_response_review(project_id, session_id, changes["response_review"])
        allowed = {"model", "fast_model", "vision_model", "thinking_effort", "service_tier", "model_source"}
        if set(changes) - allowed:
            raise ValueError("Endpoint changes require handoff")
        if changes.get("model_source") not in {None, "", "fixed"} and not is_chain(changes["model_source"]):
            raise ValueError("Invalid model source")
        if changes.get("service_tier") not in {None, "", "default", "priority", "fast", "ultrafast"}:
            raise ValueError("Invalid service tier")
        with self._project_ctx(project_id):
            row = ChatSession.get_or_none(ChatSession.id == session_id)
            if row is None or row.kind != "ordinary":
                raise ValueError("Chat session not found")
            if not is_supported_effort(changes.get("thinking_effort") or "", row.engine,
                                       changes.get("model") or row.model or "", self._config.name):
                raise ValueError("Invalid thinking effort")
            if any(state.get("session_id") == session_id and state.get("status") in {"queued", "running", "stopping"}
                   for state in self._turn_states.values()) or ChatMessage.select().where(
                       ChatMessage.session == row, ChatMessage.status == "running",
                   ).exists():
                raise ValueError("Chat session is running")
            changed = False
            for key, value in changes.items():
                if key == "model_source":
                    value = (value or "fixed").strip() or "fixed"
                    if is_chain(value) and row.model_source != value:
                        row.fork_context_json = None
                else:
                    value = (value or "").strip() or None
                if getattr(row, key) != value:
                    setattr(row, key, value)
                    changed = True
            if changed:
                row.execution_config_revision += 1
                row.updated_at = utc_now()
                row.save()
            return self.get_execution_config(project_id, session_id)

    async def publish_execution_config(self, config: dict) -> None:
        await self._event_bus.publish({
            "type": "CUSTOM", "name": "workstep.chat_execution_config", "channel": "session_chat",
            "project_id": config["project_id"], "session_id": config["id"], "value": config,
        })

    def _handoff_return_state(self, row: ChatSession) -> dict | None:
        pending = _load_json(row.fork_context_json, None)
        if not isinstance(pending, dict) or pending.get("consumed"):
            return None
        state = pending.get("return_state")
        if not isinstance(state, dict):
            return None
        # A new message commits the selected endpoint, including quick actions
        # and failed turns. Only unsent selection changes may be undone.
        if ChatMessage.select().where(ChatMessage.session == row).count() != state.get("message_count"):
            return None
        return state

    def _pending_handoff_view(self, row: ChatSession) -> dict | None:
        """Expose only the unsent endpoint boundary, never engine state or log content."""
        state = self._handoff_return_state(row)
        if state is None:
            return None
        pending = _load_json(row.fork_context_json, {})
        last = (ChatMessage.select(ChatMessage.id).where(ChatMessage.session == row)
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).first())
        return {
            "source_engine": state["engine"],
            "source_provider_id": state.get("provider_id") or "",
            "target_engine": row.engine,
            "context_mode": pending["mode"],
            "message_id": last.id if last else None,
        }

    def _restore_handoff_endpoint(
        self, project_id: str, row: ChatSession, engine: str, provider_id: str,
        permission_mode: str | None = None,
    ) -> bool:
        state = self._handoff_return_state(row)
        if state is None or (state["engine"], state["provider_id"] or "") != (engine, provider_id):
            return False
        engine_changed = row.engine != engine
        for field, value in state.items():
            if field != "message_count":
                setattr(row, field, value)
        # Restore native context, but a cross-engine switch inherits target permissions.
        if engine_changed or permission_mode is not None:
            row.permission_mode = permission_mode or None
        row.execution_config_revision += 1
        row.updated_at = utc_now()
        row.save()
        session = self._sessions.get(self._session_identity(project_id, row.id)[0])
        if session is not None:
            session.extra.pop("pending_handoff", None)
            session.engine_state = None
            ChatRowPersistence().load(session)
            session.model = row.model
            session.fast_model = row.fast_model
            session.vision_model = row.vision_model
        return True

    def handoff_session(
        self,
        project_id: str,
        session_id: str,
        *,
        engine: str,
        context_mode: str,
        model: str | None = None,
        fast_model: str | None = None,
        vision_model: str | None = None,
        provider_id: str | None = None,
        permission_mode: str | None = None,
    ) -> dict:
        """Switch engines while keeping the same visible chat session."""
        if context_mode not in {"smart", "full", "none"}:
            raise ValueError(f"Unsupported handoff context mode: {context_mode}")
        if any(
            state.get("session_id") == session_id
            and state.get("status") in {"queued", "running", "stopping"}
            for state in self._turn_states.values()
        ):
            raise ValueError("Chat session is running")
        self._validate_engine(engine)
        permission_mode = permission_mode.strip() if permission_mode is not None else None
        if permission_mode and not is_valid_permission_mode(permission_mode):
            raise ValueError(f"Unsupported permission mode: {permission_mode}")

        validate_permission_selection(engine, permission_mode or "")
        normalized_provider = validate_provider_override(
            provider_id,
            engine,
        )

        with self._project_ctx(project_id) as project:
            row = ChatSession.get_or_none(
                ChatSession.id == session_id,
            )
            if row is None or row.kind != "ordinary":
                raise ValueError("Chat session not found")
            provider_changed = (row.provider_id or "") != normalized_provider
            adapter = create_engine(engine)
            resolve_provider_id = getattr(adapter, "resolve_provider_id", None)
            effective_provider = (
                resolve_provider_id(normalized_provider)
                if callable(resolve_provider_id) else normalized_provider
            )
            if ChatMessage.select().where(
                ChatMessage.session == row,
                ChatMessage.status == "running",
            ).exists():
                raise ValueError("Chat session is running")
            same_selection = row.engine == engine and not provider_changed
            if same_selection:
                # A committed response may have been lost. Repeating the endpoint
                # request must not rebuild its thread or append another handoff.
                pending = _load_json(row.fork_context_json, {})
                if not isinstance(pending, dict):
                    pending = {}
                effective_changed = (
                    provider_context_changed(row.session_provider, effective_provider)
                    and (row.session_provider is not None or row.engine_session_id or row.engine_state_json
                         or ChatMessage.select().where(
                             ChatMessage.session == row, ChatMessage.role == "assistant",
                             ChatMessage.status.in_(["succeeded", "completed"]),
                         ).exists())
                )
                if pending and pending.get("effective_provider", effective_provider) != effective_provider:
                    effective_changed = True
                if not effective_changed and (
                    self._handoff_return_state(row) is None or pending.get("mode") == context_mode
                ):
                    return self.get_session(project_id, session_id)
            if not same_selection and self._restore_handoff_endpoint(
                project_id, row, engine, normalized_provider, permission_mode,
            ):
                return self.get_session(project_id, session_id)
            return_state = self._handoff_return_state(row)
            if return_state is None:
                return_state = {
                    field: getattr(row, field)
                    for field in (
                        "engine", "provider_id", "model", "fast_model", "vision_model",
                        "thinking_effort", "service_tier", "permission_mode",
                        "engine_session_id", "engine_state_json", "session_provider",
                        "fork_context_mode", "fork_context_json",
                    )
                }
                return_state["message_count"] = ChatMessage.select().where(ChatMessage.session == row).count()
            source_engine = row.engine
            source_provider = row.session_provider if row.session_provider is not None else (row.provider_id or "")
            messages = ChatRowPersistence()._load_messages(row, context_only=True)
            metadata = append_handoff_log(
                project.workstep_dir,
                session_id,
                context_messages(messages),
                source_engine=source_engine,
                target_engine=engine,
                mode=context_mode,
                source_provider=source_provider,
                target_provider=effective_provider,
            )
            metadata["effective_provider"] = effective_provider
            if not same_selection:
                metadata["return_state"] = return_state
            row.engine = engine
            row.model = model or None
            row.fast_model = fast_model or None
            row.vision_model = vision_model or None
            row.provider_id = normalized_provider or None
            row.thinking_effort = None
            row.service_tier = None
            row.execution_config_revision += 1
            if permission_mode is not None or source_engine != engine:
                row.permission_mode = permission_mode or None
            row.engine_session_id = None
            row.engine_state_json = None
            row.session_provider = None
            row.fork_context_mode = context_mode
            row.fork_context_json = json.dumps(metadata, ensure_ascii=False)
            row.updated_at = utc_now()
            row.save()

        memory_key, _ = self._session_identity(project_id, session_id)
        session = self._sessions.get(memory_key)
        if session is not None:
            session.engine = engine
            session.model = model or None
            session.fast_model = fast_model or None
            session.vision_model = vision_model or None
            session.resolved_session_id = None
            session.engine_state = None
            session.session_provider = None
            session.extra["pending_handoff"] = metadata
        result = self.get_session(project_id, session_id)
        if result is None:
            raise ValueError("Chat session not found")
        return result

    async def fork_session(
        self,
        project_id: str,
        source_session_id: str,
        *,
        title: str,
        engine: str,
        context_mode: str,
        model: str | None = None,
        fast_model: str | None = None,
        vision_model: str | None = None,
        provider_id: str | None = None,
        permission_mode: str | None = None,
        fork_message_id: str | None = None,
    ) -> dict:
        """Fork one stable chat session through a native or handoff strategy."""
        title = (title or "").strip()
        if not title:
            raise ValueError("Session title cannot be empty")
        if context_mode not in {"native", "smart", "full", "none"}:
            raise ValueError(f"Unsupported fork context mode: {context_mode}")
        source_running = any(
            state.get("session_id") == source_session_id
            and state.get("status") in {"queued", "running", "stopping"}
            for state in self._turn_states.values()
        )
        # A stable historical cutoff can be copied while the source keeps running.
        # Native forks and tail snapshots require an idle source engine.
        if source_running and (not fork_message_id or context_mode == "native"):
            raise ValueError("Chat session is running")
        def load_source():
            source = ChatSession.get_or_none(
                ChatSession.id == source_session_id,
            )
            if source is None or source.kind != "ordinary":
                raise ValueError("Chat session not found")
            persisted_running = ChatMessage.select().where(
                ChatMessage.session == source,
                ChatMessage.status == "running",
            ).exists()
            if persisted_running and (not fork_message_id or context_mode == "native"):
                raise ValueError("Chat session is running")
            messages = ChatRowPersistence()._load_messages(source, context_only=True)
            fork_at_tail = True
            if fork_message_id:
                selected_index = next(
                    (
                        index
                        for index, item in enumerate(messages)
                        if item.get("id") == fork_message_id
                    ),
                    None,
                )
                if selected_index is None:
                    raise ValueError("Fork message not found")
                fork_at_tail = selected_index == len(messages) - 1
                messages = messages[: selected_index + 1]
            if any(item.get("status") == "running" for item in messages):
                raise ValueError("Chat session is running")
            fork_point = messages[-1].get("id") if messages else None
            source_engine = source.engine
            source_engine_session_id = source.engine_session_id
            source_workflow_id = source.workflow_id
            source_model = source.model
            source_fast_model = source.fast_model
            source_vision_model = source.vision_model
            source_provider_id = source.provider_id
            source_permission_mode = source.permission_mode
            return {
                "messages": messages,
                "fork_at_tail": fork_at_tail,
                "fork_point": fork_point,
                "engine": source_engine,
                "engine_session_id": source_engine_session_id,
                "session_provider": source.session_provider,
                "workflow_id": source_workflow_id,
                "model": source_model,
                "fast_model": source_fast_model,
                "vision_model": source_vision_model,
                "provider_id": source_provider_id,
                "permission_mode": source_permission_mode,
            }

        source_data = await self._project_manager.run_db(
            project_id, lambda _project: load_source()
        )
        messages = source_data["messages"]
        fork_at_tail = source_data["fork_at_tail"]
        fork_point = source_data["fork_point"]
        source_engine = source_data["engine"]
        source_engine_session_id = source_data["engine_session_id"]
        source_workflow_id = source_data["workflow_id"]
        source_model = source_data["model"]
        source_fast_model = source_data["fast_model"]
        source_vision_model = source_data["vision_model"]
        source_provider_id = source_data["provider_id"]
        source_permission_mode = source_data["permission_mode"]

        await asyncio.to_thread(self._validate_engine, engine)
        effective_context_mode = context_mode
        native_engine_session_id: str | None = None
        package: dict[str, Any] | None = None
        adapter = None
        if context_mode == "native":
            if not fork_at_tail:
                raise ValueError("Native fork only supports the latest message; use smart handoff")
            if not messages and not source_engine_session_id:
                effective_context_mode = "none"
            elif engine != source_engine:
                raise ValueError("Native fork requires the same engine")
            elif (provider_id or "").strip() and (provider_id or "").strip() != (source_provider_id or "").strip():
                # 引擎会话端点与供应商绑定：换供应商时不能直接 fork 原生会话。
                raise ValueError("Native fork requires the same provider; use smart handoff")
            else:
                adapter = await asyncio.to_thread(create_engine, engine)
                if adapter is None or not adapter.supports_session_fork:
                    raise ValueError("Selected engine does not support native session fork")
            if effective_context_mode == "native" and not source_engine_session_id:
                if messages:
                    raise ValueError("Source engine session is unavailable; use smart handoff")
                effective_context_mode = "none"
        else:
            package = compile_handoff(
                context_messages(messages),
                context_mode,
                source_session_id=source_session_id,
                forked_from_message_id=fork_point,
            )

        if engine == source_engine:
            model = source_model if model is None else model
            fast_model = source_fast_model if fast_model is None else fast_model
            vision_model = source_vision_model if vision_model is None else vision_model
            provider_id = source_provider_id if provider_id is None else provider_id

        created = await self._project_manager.run_db(
            project_id,
            lambda _project: self.create_session(
                project_id,
                source_workflow_id,
                title=title,
                engine=engine,
                model=model,
                fast_model=fast_model,
                vision_model=vision_model,
                provider_id=provider_id,
                permission_mode=(permission_mode if permission_mode is not None
                                 else source_permission_mode if engine == source_engine else None),
            ),
        )
        new_session_id = created["id"]
        try:
            if package and effective_context_mode != "none":
                target_adapter = await asyncio.to_thread(create_engine, engine)
                resolve_provider_id = getattr(target_adapter, "resolve_provider_id", None)
                configured_provider = created.get("provider_id") or ""
                package["effective_provider"] = (
                    await asyncio.to_thread(resolve_provider_id, configured_provider)
                    if callable(resolve_provider_id) else configured_provider
                )

            def persist_fork():
                with ChatSession._meta.database.atomic():
                    target = ChatSession.get_by_id(new_session_id)
                    target.parent_session_id = source_session_id
                    target.forked_from_message_id = fork_point
                    target.fork_context_mode = effective_context_mode
                    target.fork_context_json = (
                        json.dumps(package, ensure_ascii=False) if package else None
                    )
                    target.engine_session_id = None
                    target.engine_state_json = None
                    target.fork_status = (
                        "pending"
                        if effective_context_mode == "native" and source_engine_session_id
                        else "ready"
                    )
                    target.save()
                    if effective_context_mode != "none":
                        copied_ids = {item["id"]: new_id(project_id) for item in messages}
                        for item in messages:
                            review = item.get("response_review")
                            if review:
                                review = {**review, **{key: copied_ids.get(review[key], review[key])
                                                      for key in ("turn_id", "reply_id") if key in review}}
                            ChatMessage.create(
                                id=copied_ids[item["id"]],
                                session=target,
                                role=item["role"],
                                content=item.get("content", ""),
                                author_id=item.get("author_id"),
                                author_username=item.get("author_username"),
                                author_name=item.get("author_name"),
                                author_type=item.get("author_type"),
                                initiated_by_user_id=item.get("initiated_by_user_id"),
                                initiated_by_username=item.get("initiated_by_username"),
                                initiated_by_name=item.get("initiated_by_name"),
                                identity_source=item.get("identity_source"),
                                access_source=item.get("access_source"),
                                author_device_id=item.get("author_device_id"),
                                author_device_name=item.get("author_device_name"),
                                status=item.get("status"),
                                engine=item.get("engine"),
                                model=item.get("model"),
                                response_review_json=json.dumps(review) if review else None,
                                created_at=_from_iso(item.get("created_at")) or utc_now(),
                                ended_at=_from_iso(item.get("ended_at")),
                            )
            await self._project_manager.run_db(
                project_id, lambda _project: persist_fork()
            )
            if effective_context_mode == "native" and source_engine_session_id:
                resolve_provider_id = getattr(adapter, "resolve_provider_id", None)
                native_provider = (
                    await asyncio.to_thread(resolve_provider_id, provider_id)
                    if callable(resolve_provider_id) else (provider_id or "")
                )
                if source_data["session_provider"] not in (None, native_provider):
                    raise ValueError("Native fork requires the same provider; use smart handoff")
                native_engine_session_id = await adapter.fork_session(
                    source_engine_session_id,
                    await asyncio.to_thread(self._cwd, project_id),
                    fork_point=fork_point,
                    model=model,
                    provider_id=native_provider or None,
                )
                if not native_engine_session_id:
                    raise ValueError("Native session fork failed")
                def mark_ready():
                    ChatSession.update(
                        engine_session_id=native_engine_session_id,
                        session_provider=native_provider,
                        fork_status="ready",
                    ).where(ChatSession.id == new_session_id).execute()
                await self._project_manager.run_db(
                    project_id, lambda _project: mark_ready()
                )
        except Exception:
            def discard_fork():
                ChatMessage.delete().where(ChatMessage.session == new_session_id).execute()
                ChatSession.delete().where(ChatSession.id == new_session_id).execute()
            await self._project_manager.run_db(
                project_id, lambda _project: discard_fork()
            )
            if native_engine_session_id and adapter is not None:
                try:
                    await adapter.close_session(
                        native_engine_session_id,
                        await asyncio.to_thread(self._cwd, project_id),
                    )
                except Exception:
                    logger.exception("Failed to clean up native fork %s", native_engine_session_id)
            raise
        return await self._project_manager.run_db(
            project_id,
            lambda _project: self.get_session(project_id, new_session_id),
        )
