"""Pydantic AI harness capabilities, persistence, and compaction receipts."""

from services.project_storage import data_directory
import asyncio
import logging
from pathlib import Path

from engines.core.events import compacted_event
from services.config import config_store

logger = logging.getLogger(__name__)


class PydanticAIHarnessRuntime:
    """Own harness configuration and session persistence for the engine."""

    # 未注册模型（如本地 GGUF）的上下文窗口兜底值。
    FALLBACK_CONTEXT_WINDOW_TOKENS = 256_000

    async def _prepare_prompt_input(self, kwargs: dict, system_prompt: str | None, *, each_turn: bool = False) -> dict:
        prepared = await super()._prepare_prompt_input(kwargs, system_prompt, each_turn=each_turn)
        instruction = prepared.get("system_prompt")
        if str(kwargs.get("prompt") or "").strip() == "/compact":
            return prepared
        history = await self._harness_continue_history(Path(kwargs["cwd"]), kwargs.get("session_id"))
        from pydantic_ai.messages import ModelRequest, SystemPromptPart

        previous = [
            part.content
            for message in history or [] if isinstance(message, ModelRequest)
            for part in message.parts if isinstance(part, SystemPromptPart)
            and part.dynamic_ref == "workstep.session.instructions"
        ]
        if not instruction and previous:
            prepared["system_prompt"] = ""  # Explicitly clear the saved WorkStep rules.
        elif not each_turn and previous == [instruction]:
            prepared.pop("system_prompt", None)
        return prepared

    @staticmethod
    def _with_session_system_prompt(history: list | None, instruction: str | None) -> list | None:
        """Keep one WorkStep system message; preserve other system messages."""
        if instruction is None:
            return history
        from dataclasses import replace
        from pydantic_ai.messages import ModelRequest, SystemPromptPart

        messages = []
        for message in history or []:
            if isinstance(message, ModelRequest):
                parts = [part for part in message.parts if not (
                    isinstance(part, SystemPromptPart)
                    and part.dynamic_ref == "workstep.session.instructions"
                )]
                if not parts:
                    continue
                message = replace(message, parts=parts)
            messages.append(message)
        if not instruction:
            return messages or None
        return [ModelRequest(parts=[SystemPromptPart(
            content=instruction, dynamic_ref="workstep.session.instructions",
        )]), *messages]

    @staticmethod
    def _retain_session_system_prompt(original: list, compacted: list) -> list:
        from pydantic_ai.messages import ModelRequest, SystemPromptPart

        def rules(messages):
            return [part for message in messages if isinstance(message, ModelRequest)
                    for part in message.parts if isinstance(part, SystemPromptPart)
                    and part.dynamic_ref == "workstep.session.instructions"]
        saved = rules(original)
        if saved and not rules(compacted):
            return [ModelRequest(parts=saved), *compacted]
        return compacted

    # --- pydantic-ai-harness 扩展（上下文压缩 / 会话持久化） ---

    @staticmethod
    def _harness_enabled() -> bool:
        """Whether the harness extension is on (config auto + installed)."""
        config = config_store.get_pydantic_ai_engine_config()
        if str(config.get("harness") or "auto") == "off":
            return False
        try:
            import pydantic_ai_harness  # noqa: F401

            return True
        except Exception:
            return False

    @staticmethod
    def _harness_store(root: Path):
        """SQLite StepPersistence store under the project .workstep dir."""
        from pydantic_ai_harness.step_persistence import SqliteStepStore

        workstep_dir = data_directory(root)
        workstep_dir.mkdir(parents=True, exist_ok=True)
        return SqliteStepStore(
            database=workstep_dir / "harness_runs.db",
            # Bound checkpoints within each run. Across turns, the SDK shares
            # message bodies via snapshot_messages / snapshot_message_refs;
            # older runs remain available for conversation search.
            max_snapshots_per_run=1,
        )

    def delete_session_persistence(self, session_id: str, cwd: str) -> None:
        """Drop this conversation's StepPersistence rows from harness_runs.db.

        ``SqliteStepStore`` (fixed dep ``pydantic-ai-harness``) exposes no
        delete API, and WorkStep's ``conversation_id == engine_session_id``,
        so purge the tables by that key directly. tool_effects has no
        conversation_id column, so it is removed via the run ids.
        """
        if not session_id or not self._harness_enabled():
            return
        import sqlite3

        db = data_directory(cwd) / "harness_runs.db"
        if not db.exists():
            return
        try:
            conn = sqlite3.connect(str(db))
            try:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute(
                    "SELECT 1 FROM runs WHERE conversation_id = ? LIMIT 1",
                    (session_id,),
                ).fetchone():
                    conn.execute(
                        "DELETE FROM tool_effects WHERE run_id IN "
                        "(SELECT run_id FROM runs WHERE conversation_id = ?)",
                        (session_id,),
                    )
                    if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'snapshot_idempotency_keys'"
                    ).fetchone():
                        conn.execute(
                            "DELETE FROM snapshot_idempotency_keys WHERE run_id IN "
                            "(SELECT run_id FROM runs WHERE conversation_id = ?)",
                            (session_id,),
                        )
                conn.execute("DELETE FROM runs WHERE conversation_id = ?", (session_id,))
                conn.execute("DELETE FROM events WHERE conversation_id = ?", (session_id,))
                conn.execute("DELETE FROM snapshots WHERE conversation_id = ?", (session_id,))
                conn.commit()
                conn.execute("VACUUM")
            finally:
                conn.close()
        except Exception:
            logger.exception(
                "Failed to purge harness_runs.db for session %s", session_id
        )

    @classmethod
    def _harness_summary_model(cls):
        """SummarizingCompaction 的摘要模型。

        优先 pydantic_ai_engine.fast_model（config.getter 已回退 coordinator
        快速模型），用当前引擎供应商的 base_url/api_key 构建模型对象；
        未配置快速模型时返回 None（摘要走 run 自身模型）。任何配置异常
        都静默降级为 None，不阻断 harness 挂载。
        """
        try:
            config = config_store.get_pydantic_ai_engine_config()
            fast_model_name = str(config.get("fast_model") or "").strip()
            if not fast_model_name:
                return None
            provider = config_store.get_provider(str(config.get("provider_id") or ""))
            if provider is None:
                return None
            return cls.build_model(provider=provider, model_name=fast_model_name)
        except Exception:
            return None

    @classmethod
    def _harness_capabilities(
        cls,
        root: Path,
        session_id: str | None,
    ) -> list | None:
        """Harness capabilities for this run, or None when disabled."""
        if not cls._harness_enabled() or root is None or not root.is_dir():
            return None
        try:
            from pydantic_ai_harness.compaction import (
                ClearToolResults,
                SlidingWindowCompaction,
                SummarizingCompaction,
                TieredCompaction,
            )
            from pydantic_ai_harness.conversation_search import (
                ConversationSearch,
                SnapshotHistorySource,
            )
            from pydantic_ai_harness.step_persistence import StepPersistence
        except Exception:
            return None
        class SessionSlidingWindowCompaction(SlidingWindowCompaction):
            async def compact(self, messages, ctx):
                compacted = await super().compact(messages, ctx)
                return cls._retain_session_system_prompt(messages, compacted)

        # StepPersistence 与 ConversationSearch 共享同一个 SQLite store：
        # 后者通过 SnapshotHistorySource 做 BM25 检索（scope=conversation，
        # 只召回同一 conversation_id 的历史 run）。
        store = cls._harness_store(root)
        return [
            TieredCompaction(
                target_fraction=0.9,
                # 未注册模型（如本地 GGUF）按 256K 兜底窗口计算压缩触发点。
                fallback_context_window=PydanticAIHarnessRuntime.FALLBACK_CONTEXT_WINDOW_TOKENS,
                tiers=[
                    ClearToolResults(max_messages=200, keep_pairs=10),
                    # 零成本层：只收窄请求窗口、不写回持久化历史，原文仍可被
                    # ConversationSearch 检索。TieredCompaction 直接驱动
                    # compact()，max_messages 仅用于满足构造校验（trigger 旁路），
                    # 实际裁剪目标是 keep_messages=60 条尾部。
                    SessionSlidingWindowCompaction(max_messages=200, keep_messages=60),
                    SummarizingCompaction(
                        max_messages=120,
                        keep_messages=30,
                        receipts=True,
                        model=cls._harness_summary_model(),
                    ),
                ],
            ),
            StepPersistence(
                store=store,
                agent_name="workstep",
            ),
            ConversationSearch(SnapshotHistorySource(store), scope="conversation"),
        ]

    @classmethod
    async def _harness_continue_history(
        cls,
        root: Path,
        session_id: str | None,
    ) -> list | None:
        """Load the persisted snapshot for this session, when available."""
        if (
            not session_id
            or not await asyncio.to_thread(cls._harness_enabled)
            or root is None
            or not await asyncio.to_thread(root.is_dir)
        ):
            return None
        try:
            store = await asyncio.to_thread(cls._harness_store, root)
            runs = await store.list_runs(conversation_id=session_id)
            # StepPersistence registers the new retry run before WorkStep asks
            # for continuation history. That newest run has no snapshot yet;
            # walk backwards so a failed turn resumes from its last durable
            # step instead of falling back to the previous successful turn.
            for run in reversed(runs):
                # include_interrupted: a tool that raised or was cancelled
                # mid-flight leaves its at-failure history as an `interrupted`
                # snapshot, and that frontier is newer than every earlier run's
                # `complete` one. Skipping it is what made the next turn redo
                # settled work — or start from nothing when no older run had a
                # snapshot, discarding even the user's original prompt.
                snapshot = await store.latest_snapshot(
                    run_id=run.run_id, include_interrupted=True,
                )
                if snapshot is None:
                    continue
                if snapshot.state == "complete":
                    return list(snapshot.messages)
                repaired = await cls._repair_interrupted_snapshot(
                    store, run.run_id, snapshot.messages,
                )
                if repaired is not None:
                    return repaired
                # Unrepairable. Fall back to this run's own settled checkpoint,
                # which is exactly what the pre-repair read path loaded.
                settled = await store.latest_snapshot(run_id=run.run_id)
                if settled is not None:
                    return list(settled.messages)
            return None
        except Exception:
            logger.exception("Harness continuation history failed for session %s", session_id)
            return None

    @staticmethod
    async def _repair_interrupted_snapshot(store, run_id: str, messages: list) -> list | None:
        """Close out an ``interrupted`` snapshot's pending tool calls, or ``None``.

        ``Agent.run`` refuses a new user prompt on top of a history whose last
        response still carries unprocessed tool calls, so an interrupted
        frontier only resumes once ``repair_messages`` has synthesized returns
        for them. Bounded to this branch on purpose: a ``complete`` snapshot is
        provider-valid by construction, and repair also merges adjacent
        messages, so running it on healthy history would only churn the stored
        shape and the provider prompt-cache prefix.
        """
        try:
            from pydantic_ai.messages import repair_messages
            from pydantic_ai_harness.step_persistence import is_provider_valid

            repaired = repair_messages(messages)
        except Exception:
            logger.exception("Could not repair interrupted snapshot for run %s", run_id)
            return None
        if not is_provider_valid(repaired):
            logger.warning(
                "Interrupted snapshot for run %s is still unsettled after repair; "
                "continuing from an older checkpoint",
                run_id,
            )
            return None
        # Diagnostic only. WorkStep never calls `annotate_tool_effect`, and a
        # tool that raises records a terminal effect, so this is usually empty;
        # gating the resume on it would disable the fix for exactly the case it
        # exists for.
        try:
            unresolved = await store.list_unresolved_tool_effects(run_id=run_id)
        except Exception:
            unresolved = []
        if unresolved:
            logger.warning(
                "Resuming run %s from its interrupted frontier; unresolved tool "
                "effects may replay: %s",
                run_id,
                ", ".join(f"{item.tool_name}({item.tool_call_id})" for item in unresolved),
            )
        else:
            logger.info("Resuming run %s from its interrupted frontier", run_id)
        return repaired

    @staticmethod
    def _open_receipt_scope(enabled: bool):
        """Open a compaction-receipt scope for the run (None when disabled)."""
        if not enabled:
            return None
        try:
            from pydantic_ai_harness.compaction._receipts import open_receipt_scope

            return open_receipt_scope()
        except Exception:
            return None

    @staticmethod
    async def _drain_compaction_receipts(scope, on_event) -> None:
        """Emit ``compacted`` events for receipts recorded during the run."""
        if scope is None:
            return
        try:
            from pydantic_ai_harness.compaction._receipts import (
                drain_receipts,
                reset_receipt_scope,
            )

            receipts = []
            try:
                receipts = drain_receipts()
            finally:
                reset_receipt_scope(scope)
            for receipt in receipts:
                await on_event(compacted_event(summary=(
                    f"{receipt.strategy} 压缩：丢弃 {receipt.dropped_messages} "
                    f"条消息、约 {receipt.dropped_tokens} tokens"
                )))
        except Exception:
            logger.exception("Failed to drain compaction receipts")
