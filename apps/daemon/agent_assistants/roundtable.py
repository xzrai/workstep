"""Roundtable orchestration layered over the shared assistant runtime."""

import asyncio
import json
import logging
from copy import deepcopy
from dataclasses import dataclass, field

from pydantic import ValidationError

from agent_assistants import roundtable_evidence as evidence
from agent_assistants import roundtable_store as store
from agent_assistants.base import validate_provider_override
from agent_assistants.roundtable_continuation import grounded_answer, grounded_deferral, is_continuation_nudge, pending_direct_work, unfinished_work
from agent_assistants.roundtable_model import ModelResult, RoundtableModelRuntime
from agent_assistants.roundtable_handoff import _source_current
from models import ChatMessage, ChatSession, RoundtableRound, RoundtableInsertReceipt
from agent_assistants.event_replay import _detail_agui_events
from models.fields import utc_now
from services.business_ids import new_id
from services.prompt_sections import prompt_context, prompt_section

logger = logging.getLogger(__name__)
MAX_DRAFTS = 32
MAX_FOLLOW_UPS = 4
MAX_PARALLEL_MEMBERS = 4
MAX_MEMBERS = 12
MAX_INPUT = 4096


class RoundChanged(Exception):
    """The persisted round or member no longer owns the result."""


@dataclass
class ActiveCall:
    round_id: str
    stage: str
    member: dict
    task: asyncio.Task
    insert_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    insert_targets: set[str] = field(default_factory=set)
    live_ids: set[str] = field(default_factory=set)
    live_enabled: bool = False
    live_queue: asyncio.Queue = field(default_factory=asyncio.Queue)


class RoundtableModule:
    def __init__(self, event_bus, project_manager):
        self._bus = event_bus
        self._projects = project_manager
        self._workers = {}
        self._inflight = {}
        self._runtime = RoundtableModelRuntime(event_bus, project_manager, self._inflight, self._live_delivery)
        self._closing = False

    async def start(self):
        projects = self._projects.list_project_catalog()
        for project in projects:
            try:
                await self._projects.run_db(project["id"], store.recover)
            except Exception:
                logger.exception("Could not recover roundtables for project %s", project["id"])

    async def shutdown(self):
        self._closing = True
        workers = list(self._workers.values())
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await self._runtime.shutdown()

    async def snapshot(self, project_id, session_id):
        key = (project_id, session_id)
        previous = dict(self._inflight.get(key, {}))
        result = await self._projects.run_db(project_id, lambda _: store.snapshot(project_id, session_id))
        active_calls = dict(self._inflight.get(key, {}))
        persisted = {message["id"] for message in result["messages"]}
        for agent_id, call in previous.items():
            details = call.member["_message_details"]
            if call is not active_calls.get(agent_id) and call.stage == "member" and details.get("live_content") and (
                call.round_id == result["active_round_id"] and details["message_id"] not in persisted
            ):
                active_calls[agent_id] = call
        live_messages = []
        stage = None
        for active in active_calls.values():
            if active.round_id != result["active_round_id"] or (active.stage != "member" and active.task.done()):
                continue
            member = active.member
            details = member["_message_details"]
            live = {
                "id": details["message_id"], "role": "assistant", "status": "running",
                "agent_id": member["id"], "author_id": member["id"], "author_name": member["name"],
                "round_id": active.round_id, "created_at": details["started_at"], "started_at": details["started_at"],
                "engine": member.get("engine"), "model": member.get("model"), "content": details.get("live_content", ""),
                "prompt": details.get("prompt"), **store.relations(details),
                "events": _detail_agui_events(details["events"][-200:], project_id=project_id,
                                              session_id=session_id, message_id=details["message_id"],
                                              engine=member.get("engine"), channel="roundtable"),
            }
            if live["id"] not in persisted:
                live_messages.append(live)
                stage = stage or active.stage
        live = next(iter(live_messages), None)
        return {
            **result, "active_messages": live_messages, "active_agent_id": live["agent_id"] if live else None,
            "active_stage": stage, "active_message": live,
        }

    async def _changed(self, key):
        project_id, session_id = key
        await self._bus.publish({
            "type": "CUSTOM", "name": "roundtable.changed", "channel": "roundtable",
            "project_id": project_id, "session_id": session_id, "value": {"session_id": session_id},
        })

    async def _update(self, key, operation, *, notify=True):
        result = await self._projects.run_db(key[0], lambda _: store.update(*key, operation))
        if notify:
            await self._changed(key)
        return result

    @staticmethod
    def _agent(state, agent_id):
        entry = state["members"].get(agent_id)
        if entry is None:
            raise ValueError("Roundtable member not found")
        return entry

    @staticmethod
    def _validate_input(content):
        if not content or not content.strip() or len(content.encode()) > MAX_INPUT:
            raise ValueError("Roundtable message must contain 1–4096 UTF-8 bytes")
        return content

    async def submit(self, project_id, session_id, key, content=None, target_agent_id=None,
                     draft_id=None, author_name=None, pending_for_message_id=None, *, draft_ids=None):
        if draft_ids:
            draft_id = draft_ids[0]
        scope = (project_id, session_id)
        active_calls = self._inflight.get(scope, {})
        active = active_calls.get(target_agent_id or store.HOST) if pending_for_message_id else None
        if draft_id and active_calls:
            def recipient(_):
                _, _, state = store.load(*scope)
                return next((item.get("target_agent_id") or store.HOST for item in state["drafts"] if item["id"] == draft_id), None)
            active = self._inflight.get(scope, {}).get(await self._projects.run_db(project_id, recipient))
        live_item = None
        accepting = False

        def submit(session, state):
            nonlocal live_item
            existing = RoundtableRound.get_or_none(
                (RoundtableRound.session == session_id) & (RoundtableRound.key == key)
            )
            if existing is not None:
                return {"round_id": existing.id, "message_id": existing.message_id}
            receipt = RoundtableInsertReceipt.get_or_none(
                (RoundtableInsertReceipt.session == session_id) & (RoundtableInsertReceipt.key == key)
            )
            if receipt:
                return {"draft_id": receipt.id, "pending_for_message_id": receipt.target_message_id}
            if pending_for_message_id:
                if not accepting or state["active_round_id"] != active.round_id or state["paused"]:
                    raise ValueError("Roundtable active message changed")
                if len(state["drafts"]) >= MAX_DRAFTS:
                    raise ValueError("Too many roundtable drafts")
                draft = {"id": new_id(project_id), "content": self._validate_input(content),
                         "author_name": author_name, "created_at": utc_now().isoformat(), "target_agent_id": active.member["id"],
                         "pending_for_message_id": pending_for_message_id, "pending_round_id": active.round_id}
                state["drafts"].append(draft)
                RoundtableInsertReceipt.create(id=draft["id"], session=session_id, key=key,
                                              target_message_id=pending_for_message_id)
                return {"draft_id": draft["id"], "pending_for_message_id": pending_for_message_id}
            text, target = content, target_agent_id
            submitted_at, sender = None, author_name
            if draft_id:
                draft = next((item for item in state["drafts"] if item["id"] == draft_id), None)
                if draft is None:
                    if draft_ids and any(item["id"] in draft_ids for item in state["drafts"]):
                        raise ValueError("Roundtable draft selection changed")
                    delivered = ChatMessage.get_or_none(ChatMessage.session == session_id, ChatMessage.id == draft_id,
                                                        ChatMessage.role == "user")
                    if delivered:
                        return {"message_id": draft_id, "round_id": json.loads(delivered.context_json)["round_id"],
                                "status": "delivered"}
                    raise ValueError("Roundtable draft not found")
                queued = {"message_id": draft_id, "round_id": draft.get("live_round_id", draft.get("pending_round_id")),
                          "status": "queued"}
                if draft_ids and draft.get("batch_key") == key and draft.get("delivery_unconfirmed"):
                    return {**queued, "status": "delivery_unconfirmed"}
                if draft.get("live_requested"):
                    if draft_ids and draft.get("batch_key") != key:
                        raise ValueError("Roundtable insert is being processed")
                    return queued
                selected = self._select_drafts(state, target_agent_id, draft_ids) if draft_ids else [draft]
                if draft_ids and [item["id"] for item in selected] != draft_ids:
                    raise ValueError("Roundtable draft selection changed")
                text = draft["content"]
                if draft_ids:
                    text = self._validate_input("\n\n".join(item["content"].strip() for item in selected))
                live_entries = [item for item in selected if item.get("pending_round_id") and
                                item["pending_round_id"] == state["active_round_id"]]
                if live_entries:
                    if any(item.get("processing") for item in selected):
                        raise ValueError("Roundtable insert is being processed")
                    if not accepting or active.member["id"] != (draft.get("target_agent_id") or store.HOST) or any(
                        item["pending_for_message_id"] not in active.insert_targets
                        for item in live_entries
                    ):
                        raise ValueError("Roundtable active message changed")
                    if not active.live_enabled:
                        raise ValueError("Roundtable engine does not support live insertion")
                    for item in selected:
                        item.update(processing=True, live_requested=True, live_group_id=draft_id, live_round_id=active.round_id)
                        item.pop("delivery_unconfirmed", None)
                    if draft_ids:
                        draft.update(batch_key=key, batch_content=text)
                    live_item = (draft_id, text)
                    return {**queued, "round_id": active.round_id}
                target = draft["target_agent_id"]
                submitted_at, sender = draft.get("created_at"), draft.get("author_name") or author_name
                for item in selected:
                    state["drafts"].remove(item)
            displayed_target = target
            if target == store.HOST:
                target = None
            if target:
                self._agent(state, target)
            text = self._validate_input(text)
            round_id = new_id(project_id)
            message = store.add_message(
                session, "user", text, round_id=round_id, author_name=sender, target_agent_id=displayed_target,
                created_at=submitted_at,
            )
            RoundtableRound.create(
                id=round_id, session=session_id, key=key, message_id=message.id,
                target_agent_id=target, topic_id=state["topic_id"],
            )
            return {"round_id": round_id, "message_id": message.id}

        if active:
            async with active.insert_lock:
                accepting = self._inflight.get(scope, {}).get(active.member["id"]) is active and not active.task.done()
                if pending_for_message_id:
                    accepting = accepting and active.member["id"] == (target_agent_id or store.HOST) and (
                        active.member["_message_details"]["message_id"] == pending_for_message_id
                    )
                    if accepting:
                        active.insert_targets.add(pending_for_message_id)
                accepted = await self._update(scope, submit, notify=False)
                if live_item:
                    active.live_ids.add(live_item[0])
                    active.live_queue.put_nowait(live_item)
                await self._changed(scope)
                return accepted
        accepted = await self._update(scope, submit)
        self._kick(scope)
        return accepted

    async def add_draft(self, project_id, session_id, content, target_agent_id):
        def add(_session, state):
            if target_agent_id:
                self._agent(state, target_agent_id)
            if len(state["drafts"]) >= MAX_DRAFTS:
                raise ValueError("Too many roundtable drafts")
            draft = {"id": new_id(project_id), "content": self._validate_input(content),
                     "target_agent_id": target_agent_id}
            state["drafts"].append(draft)
            return draft
        return await self._update((project_id, session_id), add)

    async def _live_delivery(self, scope, active, message_id, status):
        details = active.member["_message_details"]

        def record(session, state):
            draft = next((item for item in state["drafts"] if item["id"] == message_id
                          and item.get("live_requested") and item.get("live_round_id", item.get("pending_round_id")) == active.round_id), None)
            if not draft:
                return
            group = [item for item in state["drafts"] if item.get("live_group_id", item["id"]) == message_id]
            content = draft.get("batch_content", draft["content"])
            if status == "delivered":
                if (details.get("live_content") or details.get("events") or details.get("prompt")) and not (
                    store.has_call_message(session.id, active.round_id, active.member["id"], details["started_at"])
                ):
                    store.add_message(session, "assistant", details.get("live_content", ""), round_id=active.round_id,
                                      actor=active.member, details=details, created_at=details["started_at"])
                store.add_message(session, "user", content, round_id=active.round_id,
                                  target_agent_id=draft["target_agent_id"], author_name=draft.get("author_name"),
                                  details={"message_id": draft["id"]}, created_at=draft.get("created_at"))
                for item in group:
                    state["drafts"].remove(item)
                return content, {"message_id": draft["id"], "name": draft.get("author_name") or "", "agent_id": None}
            for item in group:
                self._release_live_draft(item)
        async with active.insert_lock:
            if message_id not in active.live_ids:
                return
            receipt = await self._update(scope, record, notify=False)
            active.live_ids.discard(message_id)
            if receipt is not None:
                content, reference = receipt
                relation = store.relations(details)
                relation["references"] = [*relation.get("references", []), reference]
                active.member["_references"] = relation["references"]
                details.clear()
                details.update(relation)
                details.update(message_id=new_id(scope[0]), started_at=utc_now().isoformat(), events=[], prompt=content)
                active.member["_live_user_request"] = content
        await self._changed(scope)

    @staticmethod
    def _release_live_draft(draft):
        for field in ("processing", "live_requested", "live_group_id", "live_round_id", "batch_content"):
            draft.pop(field, None)

    async def _release_unconfirmed(self, scope, active):
        # Only inputs still in our own queue are known not to have reached the engine.
        unsent = set()
        while not active.live_queue.empty():
            message_id, _ = active.live_queue.get_nowait()
            unsent.add(message_id)

        def release(_session, state):
            for draft in state["drafts"]:
                group_id = draft.get("live_group_id", draft["id"])
                if group_id in active.live_ids:
                    self._release_live_draft(draft)
                    if group_id not in unsent:
                        draft["delivery_unconfirmed"] = True
        await self._update(scope, release)

    @staticmethod
    def _select_drafts(state, recipient, ids):
        requested = set(ids)
        selected = [item for item in state["drafts"] if item["id"] in requested
                    and (item.get("target_agent_id") or store.HOST) == recipient]
        if len(selected) != len(ids):
            raise ValueError("Roundtable draft selection changed")
        if any(store.draft_processing(state, item) for item in selected):
            raise ValueError("Roundtable insert is being processed")
        return selected

    async def change_drafts(self, project_id, session_id, action, recipient, ids):
        def change(_session, state):
            selected = self._select_drafts(state, recipient, ids)
            by_id = {item["id"]: item for item in selected}
            if action == "clear":
                state["drafts"] = [item for item in state["drafts"] if item["id"] not in by_id]
            else:
                if any((item.get("target_agent_id") or store.HOST) == recipient and item["id"] not in by_id
                       for item in state["drafts"]):
                    raise ValueError("Roundtable draft selection changed")
                ordered = iter(by_id[id_] for id_ in ids)
                state["drafts"] = [next(ordered) if item["id"] in by_id else item for item in state["drafts"]]
            return {"updated": True}
        return await self._update((project_id, session_id), change)

    async def edit_draft(self, project_id, session_id, draft_id, content):
        def edit(_session, state):
            draft = next((item for item in state["drafts"] if item["id"] == draft_id), None)
            if not draft:
                raise ValueError("Roundtable draft not found")
            if store.draft_processing(state, draft):
                raise ValueError("Roundtable insert is being processed")
            draft["content"] = self._validate_input(content)
            return draft
        return await self._update((project_id, session_id), edit)

    async def delete_draft(self, project_id, session_id, draft_id):
        def remove(_session, state):
            draft = next((item for item in state["drafts"] if item["id"] == draft_id), None)
            if draft and store.draft_processing(state, draft):
                raise ValueError("Roundtable insert is being processed")
            if draft:
                state["drafts"].remove(draft)
        await self._update((project_id, session_id), remove)
        return {"deleted": True}

    async def configure(self, project_id, session_id, agent_id, expected_version, changes):
        from agent_assistants.roundtable_model import validate_roundtable_engine

        def edit(session, state):
            member = self._agent(state, agent_id)
            if member["version"] != expected_version:
                raise ValueError("Roundtable member version changed")
            updated = dict(changes)
            engine = updated.get("engine", member.get("engine", "tau"))
            engine_changed = engine != member.get("engine", "tau")
            if engine_changed:
                validate_roundtable_engine(engine)
                for field in store.MODEL_OPTIONS:
                    updated.setdefault(field, None)
                updated.setdefault("provider_id", None)
            provider_changed = "provider_id" in updated and updated["provider_id"] != member["provider_id"]
            if provider_changed or (engine_changed and updated.get("provider_id")):
                validate_provider_override(updated["provider_id"], engine)
            context_changed = engine_changed or provider_changed or any(
                field in updated and updated[field] != member.get(field) for field in ("prompt", "model")
            )
            member.update(updated)
            member["version"] += 1
            session_fields = updated.keys() & {"engine", "provider_id", *store.MODEL_OPTIONS}
            if agent_id == store.HOST and session_fields:
                for field in session_fields:
                    setattr(session, field, member.get(field))
                session.save(only=[getattr(ChatSession, field) for field in session_fields])
            if context_changed:
                self._invalidate(member)
            return context_changed
        key = (project_id, session_id)
        changed = await self._update(key, edit)
        if changed:
            self._cancel_member(key, agent_id)
        return await self.snapshot(*key)

    @staticmethod
    def _invalidate(member):
        member["generation"] += 1
        for field in ("_native_id", "_native_provider", "_native_calls", "_native_topic", "_native_stage", "_native_board", "_short", "_short_topic"):
            member.pop(field, None)

    def _cancel_member(self, key, agent_id):
        running = self._inflight.get(key, {}).get(agent_id)
        if running:
            running.task.cancel()

    async def reset(self, project_id, session_id, agent_id, expected_version):
        def reset(_session, state):
            members = [self._agent(state, agent_id)] if agent_id else state["members"].values()
            for member in members:
                if expected_version is not None and member["version"] != expected_version:
                    raise ValueError("Roundtable member version changed")
                self._invalidate(member)
                member["version"] += 1
            if not agent_id:
                self._pause(state, "interrupted")
        key = (project_id, session_id)
        await self._update(key, reset)
        if agent_id:
            self._cancel_member(key, agent_id)
        else:
            self._cancel_round(key)
        return await self.snapshot(*key)

    @staticmethod
    def _pause(state, status):
        if round_id := state["active_round_id"]:
            state["last_finished_round_id"] = round_id
            RoundtableRound.update(status=status).where(
                (RoundtableRound.id == round_id) & (RoundtableRound.status == "running")
            ).execute()
        state["active_round_id"] = None
        state["paused"] = True
        state.pop("paused_for_user", None)

    async def stop(self, project_id, session_id):
        key = (project_id, session_id)
        active_members = [
            (active.round_id, deepcopy(active.member)) for active in self._inflight.get(key, {}).values()
            if active.stage == "member" or not active.task.done()
        ]

        def stop(session, state):
            for round_id, member in active_members:
                if state["active_round_id"] != round_id:
                    continue
                details = member["_message_details"]
                if not store.has_call_message(session.id, round_id, member["id"], details["started_at"]):
                    store.add_message(
                        session, "assistant", details.get("live_content", ""), round_id=round_id, actor=member,
                        details=details, status="stopped",
                    )
            self._pause(state, "stopped")

        await self._update(key, stop, notify=False)
        self._cancel_round(key)
        await self._changed(key)
        return await self.snapshot(*key)

    def _cancel_round(self, key):
        worker = self._workers.get(key)
        if worker is not None and not worker.done() and not worker.cancelling():
            worker.cancel()

    async def resume(self, project_id, session_id, from_round_id=None):
        key = (project_id, session_id)
        def resume(session, state):
            source_id = store.resume_round_id(session.id, state)
            if from_round_id and source_id != from_round_id:
                return
            state["paused"] = False
            waiting_for_user = state.pop("paused_for_user", False)
            if not source_id or state.get("continuation_round_id"):
                return
            # A reply sent while waiting for user input must be read before
            # resuming old assignments. Stopped or failed work takes priority otherwise.
            if waiting_for_user and RoundtableRound.select().where(
                RoundtableRound.session == session.id, RoundtableRound.status == "queued",
            ).exists():
                return
            source = RoundtableRound.get((RoundtableRound.id == source_id) & (RoundtableRound.session == session.id))
            retry_id = new_id(project_id)
            RoundtableRound.create(id=retry_id, session=session.id, key=retry_id, message_id=source.message_id,
                                   target_agent_id=source.target_agent_id, topic_id=state["topic_id"])
            state["continuation_round_id"] = retry_id

        await self._update(key, resume)
        worker = self._workers.get(key)
        if worker is not None and worker.cancelling():
            await asyncio.gather(worker, return_exceptions=True)
        self._kick(key)
        return await self.snapshot(*key)

    def _kick(self, key):
        if self._closing or key in self._workers:
            return
        worker = asyncio.create_task(self._consume(key), name=f"roundtable:{key[1]}")
        self._workers[key] = worker
        worker.add_done_callback(lambda done: self._worker_done(key, done))

    def _worker_done(self, key, worker):
        if self._workers.get(key) is worker:
            del self._workers[key]
        if not worker.cancelled() and worker.exception() is not None:
            logger.error("Roundtable scheduler failed", exc_info=worker.exception())

    async def _consume(self, key):
        from engines.tau import TauRoundtableBudget

        while True:
            claimed = await self._update(key, self._claim, notify=False)
            if claimed is None:
                # Drop ownership before yielding so a concurrent submit starts
                # a successor even when this worker just saw an empty queue.
                if self._workers.get(key) is asyncio.current_task():
                    del self._workers[key]
                # A request may have arrived while the DB completion was scheduled.
                if await self._projects.run_db(key[0], lambda _: self._has_pending(key)):
                    self._kick(key)
                return
            await self._changed(key)
            if claimed.get("stale"):
                continue
            budget = TauRoundtableBudget()
            try:
                async with asyncio.timeout(budget.WALL_SECONDS * budget.MAX_COORDINATOR_REQUESTS):
                    partial = await self._run_round(key, claimed, budget)
                await self._finish(key, claimed["id"], "partial" if partial else "succeeded")
            except asyncio.CancelledError:
                await self._finish(key, claimed["id"], "interrupted")
                raise
            except RoundChanged:
                await self._finish(key, claimed["id"], "interrupted")
            except TimeoutError:
                await self._finish(key, claimed["id"], "partial", "roundtable_budget")
            except (ValueError, ValidationError):
                await self._finish(key, claimed["id"], "partial", "roundtable_result")
            except Exception as exc:
                logger.exception("Roundtable turn failed")
                detail = str(exc).lower()
                if "request budget exhausted" in detail:
                    await self._finish(key, claimed["id"], "partial", "roundtable_budget")
                elif " 429" in detail or "rate limit" in detail:
                    await self._finish(key, claimed["id"], "failed", "roundtable_rate_limit")
                elif " 402" in detail:
                    await self._finish(key, claimed["id"], "failed", "roundtable_provider_balance")
                elif "provider" in detail or "engine not available" in detail or "not configured" in detail:
                    await self._finish(key, claimed["id"], "failed", "roundtable_provider")
                else:
                    await self._finish(key, claimed["id"], "failed", "roundtable_engine")

    @staticmethod
    def _has_pending(key):
        try:
            _, _, state = store.load(*key, write=True)
        except ValueError:
            return False
        return not state["paused"] and not state["active_round_id"] and RoundtableRound.select().where(
            (RoundtableRound.session == key[1]) & (RoundtableRound.status == "queued")
        ).exists()

    @staticmethod
    def _claim(session, state):
        if state["paused"] or state["active_round_id"]:
            return None
        queued = RoundtableRound.select().where(
            (RoundtableRound.session == session.id) & (RoundtableRound.status == "queued")
        )
        retry_id = state.pop("continuation_round_id", None)
        turn = queued.where(RoundtableRound.id == retry_id).first() if retry_id else None
        turn = turn or queued.order_by(RoundtableRound.id).first()
        if turn is None:
            return None
        if turn.target_agent_id and turn.topic_id != state["topic_id"]:
            turn.status = "stale"
            turn.save(only=[RoundtableRound.status])
            return {"stale": True}
        turn.status = "running"
        turn.save(only=[RoundtableRound.status])
        state["active_round_id"] = turn.id
        continuation = retry_id == turn.id
        request = ChatMessage.get_by_id(turn.message_id)
        if turn.target_agent_id:
            direct = pending_direct_work(state) if continuation else None
            if direct is None:
                target = turn.target_agent_id
                direct = {"topic_id": turn.topic_id, "assignments": [
                    {"name": target, "agent_id": target, "task": request.content, "depends_on": [], "reply": None},
                ]}
            direct["round_id"] = turn.id
            state["direct_work"] = direct
            previous_work = direct["assignments"]
        else:
            state["direct_work"] = None
            previous_work = unfinished_work(state) if turn.topic_id == state["topic_id"] else []
            if not previous_work:
                state["pending_host_round_id"] = turn.id
        return {
            "request_ref": {"message_id": request.id, "name": request.author_name or "", "agent_id": None},
            "continuation": continuation,
            **store.round_data(turn), "accepted_topic_id": turn.topic_id, "topic_id": state["topic_id"],
            "instruction": request.content,
            "previous_goal": (state["topics"].get(state["topic_id"]) or {}).get("round_goal") if previous_work and not turn.target_agent_id else None,
            "previous_work": previous_work,
        }

    async def _finish(self, key, round_id, status, error=None):
        def finish(_session, state):
            if state["active_round_id"] != round_id:
                return False
            RoundtableRound.update(status=status, error=error).where(
                (RoundtableRound.id == round_id) & (RoundtableRound.status == "running")
            ).execute()
            state["active_round_id"] = None
            state["last_finished_round_id"] = round_id
            if status == "succeeded" and (state.get("direct_work") or {}).get("round_id") == round_id:
                state["direct_work"] = None
            return True
        try:
            await self._update(key, finish)
        except ValueError:
            # A stopped table may be archived or removed before its engine exits.
            return
        finally:
            calls = self._inflight.get(key, {})
            for agent_id, active in list(calls.items()):
                if active.round_id == round_id:
                    del calls[agent_id]
            if not calls:
                self._inflight.pop(key, None)

    @staticmethod
    def _ensure_active(state, turn, member=None):
        if state["active_round_id"] != turn["id"] or state["topic_id"] != turn["topic_id"]:
            raise RoundChanged
        if member is not None and state["members"][member["id"]]["generation"] != member["generation"]:
            raise RoundChanged

    async def _prepare(self, key, turn, agent_id):
        def read(project):
            _, _, state = store.load(*key, write=True)
            self._ensure_active(state, turn)
            member = self._agent(state, agent_id)
            topic = state["topics"].get(turn["topic_id"])
            previous = state["topics"].get(turn["accepted_topic_id"])
            summary = member.get("_short") if member.get("_short_topic") == turn["topic_id"] else None
            active_member = deepcopy(member)
            if member.get("_native_topic") != turn["topic_id"] or member.get("_native_calls", 0) >= 2:
                active_member["_native_id"] = None
                active_member["_native_provider"] = None
                active_member["_native_calls"] = 0
            entries = []
            freshness = {}
            def source_current(source):
                source_id = source["id"]
                if source_id not in freshness:
                    freshness[source_id] = _source_current(project, key[1], source)
                return freshness[source_id]
            for entry in topic["entries"][-5:] if topic else []:
                projected = {k: v for k, v in entry.items() if k != "sources"}
                if not all(source_current(src) for src in entry.get("sources", [])):
                    projected.update(kind="unverified", needs_review=True)
                entries.append(projected)
            projected_topic = None
            if topic:
                projected_topic = {"id": topic["id"], "title": topic["title"], "summary": topic["summary"],
                                   "board": topic.get("board", "")}
                if not all(source_current(src) for src in topic.get("summary_sources", [])):
                    projected_topic["needs_review"] = True
            return active_member, {
                "topic": projected_topic,
                "entries": entries,
                "member_summary": summary, "pending_clarification": state["clarification"],
                "available_members": [
                    {"id": candidate["id"], "name": candidate["name"]}
                    for candidate in state["members"].values()
                    if candidate["id"] not in (store.HOST, agent_id)
                ],
                "accepted_topic": {"id": previous["id"], "title": previous["title"]} if (
                    previous and turn["accepted_topic_id"] != turn["topic_id"]
                ) else None,
            }
        return await self._projects.run_db(key[0], read)

    async def _ask(self, key, turn, agent_id, instruction, budget, stage, *, materials=None, dispatch=None):
        member, context = await self._prepare(key, turn, agent_id)
        context.update(materials or {})
        dependencies = context.get("dependencies", [])
        source_by_dependency = {reply["name"]: reply["reference"] for reply in dependencies if reply.get("reference")}
        if dependencies:
            context["dependencies"] = [{k: v for k, v in reply.items() if k != "reference"} for reply in dependencies]
        for bound_key in ("entries", "dependencies"):
            while context.get(bound_key) and (
                len(prompt_context({k: v for k, v in context.items() if k != "round_board"}, name="roundtable_materials").encode())
                + len(RoundtableModelRuntime._board_prompt(context.get("round_board"), None).encode()) > 6144
            ):
                context[bound_key].pop(0)
        refs = [source_by_dependency[reply["name"]] for reply in context.get("dependencies", [])
                if reply["name"] in source_by_dependency]
        if stage == "host":
            refs = [turn["request_ref"]]
        if dispatch:
            member["_dispatch"] = dispatch
            if dispatch.get("message_id") and not any(r["message_id"] == dispatch["message_id"] for r in refs):
                refs.insert(0, {key: dispatch[key] for key in ("message_id", "agent_id", "name")})
        member["_references"] = refs
        original_instruction = instruction
        user_request = instruction
        waiting_targets = set()
        claimed_deferral = False
        while True:
            data, native, details, targets = await self._call_stage(key, turn, member, instruction, context, budget, stage)
            if live_request := member.pop("_live_user_request", None):
                user_request = live_request
                context.pop("decision_correction", None)
                claimed_deferral = False
            waiting_targets.update(targets)
            if stage == "host" and data.action == "answer":
                pending = context.get("unfinished_assignments")
                if pending:
                    grounded = grounded_deferral(data, user_request, context["topic"]["title"])
                    claimed_deferral |= bool(
                        data.defer_work or data.new_topic or data.topic and data.topic != context["topic"]["title"]
                    )
                    correction = (
                        "The request does not establish why unfinished work should stop. Return resume for "
                        "agreement or continuation. For a separate answer, status, hold or topic change, cite "
                        "the user's exact words in defer_work. Use discuss or clarify for a new work request."
                    )
                else:
                    grounded = grounded_answer(data, user_request)
                    correction = (
                        "The previous reply did not establish that it fulfilled the request. Return discuss "
                        "with concrete assignments for work still to do, clarify for missing input, or "
                        "answer with a delivered result and exact excerpts in answer_evidence."
                    )
                if not grounded:
                    if "decision_correction" not in context:
                        def check_owner(_):
                            _, _, state = store.load(*key)
                            self._ensure_active(state, turn, member)
                        await self._projects.run_db(key[0], check_owner)
                        context["decision_correction"] = correction
                        continue
                    if not pending or claimed_deferral:
                        raise ValueError("Unsupported roundtable completion decision")
                    data = ModelResult(action="resume", content="\n".join(
                        f"@{item['name']} {item['task']}" for item in pending
                    ))
            if not waiting_targets:
                return member, data, native, details

            def take(session, state):
                self._ensure_active(state, turn, member)
                waiting = [item for item in state["drafts"]
                           if item.get("pending_for_message_id") in waiting_targets and not item.get("processing")
                           and not item.get("delivery_unconfirmed")]
                if waiting:
                    if data.content.strip():
                        self._record_inserts(session, state, turn, member)
                        store.add_message(session, "assistant", data.content, round_id=turn["id"],
                                          actor=member, details=details)
                    waiting[0]["processing"] = True
                return (waiting[0] if waiting else None), len(waiting) > 1

            pending, more = await self._update(key, take)
            if not more:
                waiting_targets.clear()
            if not pending:
                return member, data, native, details
            member.setdefault("_included_insert_ids", []).append(pending["id"])
            context.pop("decision_correction", None)
            claimed_deferral = False
            user_request = pending["content"]
            instruction = (
                prompt_section("revision_request", "Continue the same stage. Incorporate the user's follow-up messages "
                               "into the previous result and return the updated result.")
                + "\n" + prompt_section("original_request", original_instruction)
                + "\n" + prompt_context(data.model_dump(exclude_defaults=True), name="previous_result")
                + "\n" + prompt_section("user_supplement", pending["content"])
            )
            member["_revised_instruction"] = instruction

    async def _call_stage(self, key, turn, member, instruction, context, budget, stage):
        budget.begin_call(seconds=budget.WALL_SECONDS * 8 if stage == "member" else None)
        insert_targets = []
        for attempt in range(2):
            member["_message_details"] = {"message_id": new_id(key[0]), "started_at": utc_now().isoformat(), "events": []}
            member["_message_details"].update(references=member["_references"])
            if member.get("_dispatch"):
                member["_message_details"]["dispatch"] = member["_dispatch"]
            task = asyncio.create_task(self._model_turn(*key, member, instruction, context, budget, stage))
            active = ActiveCall(turn["id"], stage, member, task)
            self._inflight.setdefault(key, {})[member["id"]] = active
            try:
                await self._changed(key)
                async with asyncio.timeout(budget.remaining()):
                    raw = await task
                break
            except asyncio.CancelledError:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if asyncio.current_task().cancelling():
                    raise
                raise RoundChanged from None
            except RuntimeError as exc:
                stale_history = any(reason in str(exc) for reason in (
                    "request exceeds the input limit", "Tau session does not exist",
                    "Tau session belongs to a different working directory",
                ))
                if attempt or not member.get("_native_id") or not stale_history:
                    raise
                member.update(_native_id=None, _native_provider=None, _native_calls=0)
            finally:
                async with active.insert_lock:
                    insert_targets.extend(active.insert_targets)
                    if active.live_ids:
                        await self._release_unconfirmed(key, active)
                    # A completed member call stays visible until its public row is
                    # committed. Insert acceptance separately checks task.done().
                    if stage != "member" and self._inflight.get(key, {}).get(member["id"]) is active:
                        del self._inflight[key][member["id"]]
        native = {key: raw[key] for key in ("_native_id", "_native_provider", "_native_stage", "_native_board") if key in raw}
        data = ModelResult.model_validate({key: value for key, value in raw.items() if not key.startswith("_")})
        return data, native, raw.get("_message_details", member["_message_details"]), insert_targets

    async def _model_turn(self, project_id, session_id, member, instruction, materials, budget, stage):
        return await self._runtime.model_turn(project_id, session_id, member, instruction, materials, budget, stage)

    @staticmethod
    def _record_inserts(session, state, turn, member):
        included = member.get("_included_insert_ids", [])
        for draft in list(state["drafts"]):
            if draft["id"] in included:
                store.add_message(session, "user", draft["content"], round_id=turn["id"],
                                  target_agent_id=member["id"], author_name=draft.get("author_name"),
                                  details={"message_id": draft["id"]}, created_at=draft.get("created_at"))
                state["drafts"].remove(draft)

    @staticmethod
    def _save_member(state, turn, member, data, native):
        current = state["members"][member["id"]]
        if data.summary:
            current.update(_short=data.summary, _short_topic=turn["topic_id"])
        if native.get("_native_id"):
            current.update(native, _native_topic=turn["topic_id"], _native_calls=member.get("_native_calls", 0) + 1)

    @staticmethod
    def _ordered(assignments):
        pending = {item.name: item for item in assignments}
        if len(pending) != len(assignments):
            raise ValueError("Duplicate roundtable assignment")
        order = []
        seen = set()
        while pending:
            ready = next((item for item in pending.values() if set(item.depends_on) <= seen), None)
            if ready is None:
                raise ValueError("Invalid roundtable dependencies")
            del pending[ready.name]
            seen.add(ready.name)
            order.append(ready)
        return order

    async def _host_result(self, key, turn, member, result, native, details):
        if not result.content.strip() or result.action is None:
            raise ValueError("Invalid roundtable host reply")
        if result.action == "discuss" and (not result.topic or not result.assignments):
            raise ValueError("Missing roundtable assignment")
        if result.action != "discuss" and result.assignments:
            raise ValueError("Only discussion can create assignments")
        ordered = self._ordered(result.assignments)

        def commit(session, state):
            self._ensure_active(state, turn, member)
            state.pop("pending_host_round_id", None)
            prior = state["topics"].get(state["topic_id"])
            goal = (state["clarification"] or {}).get("goal") or turn["instruction"]
            if turn["previous_work"] and result.action == "answer" and result.defer_work and result.defer_work.reason == "hold":
                state["paused"] = True
                state["paused_for_user"] = True
            self._record_inserts(session, state, turn, member)
            message = store.add_message(
                session, "assistant", result.content, round_id=turn["id"], actor=member, details=details,
                assignments=[{"name": item.name, "task": item.task} for item in ordered],
            )
            if result.action == "clarify":
                if result.replace_clarification and state["clarification"]:
                    state.setdefault("clarification_history", []).append(state.pop("clarification"))
                clarification = state.get("clarification") or {
                    "goal": turn["instruction"][:1000], "goal_message_id": turn["message_id"], "answer_refs": [],
                }
                if clarification["goal_message_id"] != turn["message_id"]:
                    clarification["answer_refs"] = [*clarification["answer_refs"][-2:], {
                        "message_id": turn["message_id"], "content": turn["instruction"][:300],
                    }]
                clarification["question"] = result.content[:600]
                clarification["question_message_id"] = message.id
                state["clarification"] = clarification
            else:
                state["clarification"] = None
            if result.action != "clarify" and result.topic and (
                prior is None or prior["title"] != result.topic or result.new_topic
            ):
                topic_id = new_id(key[0])
                state["topics"][topic_id] = {
                    "id": topic_id, "title": result.topic, "summary": "", "board": "", "entries": [], "plan": None,
                }
                state["topic_id"] = topic_id
                RoundtableRound.update(topic_id=topic_id).where(RoundtableRound.id == turn["id"]).execute()
            targets = {}
            for item in ordered:
                matching = next((entry for entry in state["members"].values()
                                 if entry["id"] != store.HOST and entry["name"] == item.name), None)
                if matching is None:
                    if len(state["members"]) >= MAX_MEMBERS:
                        raise ValueError("Roundtable member limit reached")
                    matching = store.member(new_id(key[0]), item.name, item.role, engine=member.get("engine", "tau"),
                                            provider_id=member["provider_id"],
                                            **{key: member.get(key) for key in store.MODEL_OPTIONS})
                    state["members"][matching["id"]] = matching
                targets[item.name] = matching["id"]
            dispatches = {}
            if ordered:
                store.preserve_legacy_assignments(session.id, state["topics"][state["topic_id"]], state["members"])
                topic = state["topics"][state["topic_id"]]
                topic["pending_summary_round_id"] = turn["id"]
                topic["round_goal"] = goal
                topic["board"] = (result.board or goal)[:1200]
                assignments = []
                for item in ordered:
                    target_id = targets[item.name]
                    notice = store.add_message(
                        session, "assistant", item.task, round_id=turn["id"], actor=member,
                        target_agent_id=target_id,
                        details={"references": [{"agent_id": store.HOST, "name": "", "message_id": message.id}]},
                    )
                    dispatches[target_id] = notice.id
                    assignments.append({"agent_id": target_id, "task": item.task, "depends_on": item.depends_on,
                                        "round_id": turn["id"], "dispatch_message_id": notice.id})
                state["topics"][state["topic_id"]]["assignments"] = assignments
            self._save_member(state, {**turn, "topic_id": state["topic_id"]}, member, result, native)
            return state["topic_id"], targets, dispatches, goal

        turn["topic_id"], targets, turn["dispatch_ids"], turn["previous_goal"] = await self._update(key, commit)
        return ordered, targets

    async def _read_evidence(self, key, locator, cache):
        if locator.message_id:
            def get(_):
                row = ChatMessage.get_or_none(
                    (ChatMessage.session == key[1]) & (ChatMessage.id == locator.message_id)
                )
                return row.content if row is not None else None
            content = await self._projects.run_db(key[0], get)
            if content is not None:
                return evidence.page(locator.message_id, content, revisions={"message_id": locator.message_id})
            return None
        if locator.cursor:
            prior = next((entry for entry in cache if entry["cursor"] == locator.cursor), None)
            if prior is None:
                return None
            if prior.get("message_id"):
                def get(_):
                    row = ChatMessage.get_or_none(
                        (ChatMessage.session == key[1]) & (ChatMessage.id == prior["message_id"])
                    )
                    return row.content if row is not None else None
                content = await self._projects.run_db(key[0], get)
            else:
                project = await asyncio.to_thread(self._projects.get_project_by_id, key[0])
                content = await asyncio.to_thread(evidence.read_file, project.path, prior["locator"])
            if content is None:
                return None
            offset = prior["offset"] if evidence.version(content) == prior["version"] else 0
            return evidence.page(prior["locator"], content, offset, revisions={
                "message_id": prior["message_id"],
            } if prior.get("message_id") else None)
        project = await asyncio.to_thread(self._projects.get_project_by_id, key[0])
        result = await asyncio.to_thread(evidence.locate, project.path, locator)
        return evidence.page(*result) if result else None

    async def _record_reply(self, key, turn, member, result, native, evidence_by_id, *, details, final=False, in_reply_to=None, eligible=(), request_limit=MAX_FOLLOW_UPS, work_key=None, lineage=()):
        if not result.content.strip():
            raise ValueError("Roundtable reply is empty")
        if not set(result.source_ids) <= evidence_by_id.keys():
            # Keep the reply but do not attach unknown IDs as evidence.
            result.source_ids = [source_id for source_id in result.source_ids if source_id in evidence_by_id]
            result.finding_kind = "unverified"

        def save(session, state):
            self._ensure_active(state, turn, member)
            legacy = result.follow_up if not result.follow_ups else None
            recipient = in_reply_to
            user_name = None
            if not recipient and turn["target_agent_id"] == member["id"]:
                user_name = ChatMessage.get_by_id(turn["message_id"]).author_name or ""
            self._record_inserts(session, state, turn, member)
            message = store.add_message(
                session, "assistant", result.content, round_id=turn["id"], actor=member,
                target_agent_id=recipient, target_user_name=user_name, details=details,
            )
            self._save_member(state, turn, member, result, native)
            topic = state["topics"].get(turn["topic_id"])
            sources = [
                {key: item.get(key) for key in ("id", "locator", "version", "line", "message_id")}
                for source_id in result.source_ids if (item := evidence_by_id.get(source_id))
            ]
            if topic:
                if final:
                    topic.pop("pending_summary_round_id", None)
                    topic["summary"] = (result.summary or result.content)[:600]
                    topic["board"] = (result.board or result.summary or result.content)[:1200]
                    topic["summary_sources"] = sources
                    self._record_findings(topic, result, message.id, member["id"], evidence_by_id, key)
                    if result.plan:
                        if topic["plan"]:
                            topic.setdefault("past_plans", []).append(topic["plan"])
                        topic["plan"] = {"id": message.id, "content": result.plan, "sources": sources}
                else:
                    topic["entries"].append({
                        "id": message.id, "work_key": work_key, "kind": "assumption" if result.finding_kind == "unverified" else "suggestion",
                        "content": result.summary or result.content[:480], "round_id": turn["id"],
                        "agent_id": member["id"], "source_ids": [message.id], "sources": sources,
                    })
            direct = state.get("direct_work") if turn["target_agent_id"] else None
            if direct is not None:
                assignment = next(item for item in direct["assignments"] if item["name"] == work_key)
                assignment["reply"] = {
                    "name": work_key, "content": (result.summary or result.content)[:500], "source_ids": [],
                    **({"report": result.content[:500]} if result.summary and result.summary != result.content else {}),
                    "reference": {"name": member["name"], "agent_id": member["id"], "message_id": message.id},
                }
            requests = []
            candidates = {
                item.target_agent_id: item for item in (result.follow_ups or ([legacy] if legacy else []))
                if item.target_agent_id in eligible and item.target_agent_id in state["members"]
            }
            accepted = {}
            while candidates and len(accepted) < request_limit:
                ready = next((item for item in candidates.values() if set(item.depends_on) <= accepted.keys()), None)
                if ready is None:
                    break
                del candidates[ready.target_agent_id]
                notice = store.add_message(
                    session, "assistant", ready.task, round_id=turn["id"], actor=member,
                    target_agent_id=ready.target_agent_id,
                    details={"references": [{"name": member["name"], "agent_id": member["id"], "message_id": message.id}]},
                )
                label = state["members"][ready.target_agent_id]["name"]
                job_key = f"{work_key} → {label}"
                dependencies = [work_key, *(accepted[dep] for dep in ready.depends_on)]
                accepted[ready.target_agent_id] = job_key
                origin = {"agent_id": member["id"], "name": member["name"], "message_id": notice.id}
                requests.append((job_key, ready.target_agent_id, ready.task, dependencies, origin))
                if direct is not None:
                    direct["assignments"].append({
                        "name": job_key, "agent_id": ready.target_agent_id, "task": ready.task,
                        "depends_on": dependencies, "dispatch": origin, "lineage": [*lineage, ready.target_agent_id],
                        "reply": None,
                    })
                elif topic:
                    topic["assignments"].append({
                        "agent_id": ready.target_agent_id, "task": ready.task, "depends_on": dependencies,
                        "work_key": job_key, "round_id": turn["id"], "dispatch_message_id": notice.id,
                        "dispatch": origin, "lineage": [*lineage, ready.target_agent_id],
                    })
            return requests, message.id
        return await self._update(key, save)

    def _record_findings(self, topic, result, message_id, member_id, evidence_by_id, key):
        from agent_assistants.roundtable_handoff import _source_current

        project = self._projects.get_project_by_id(key[0])
        for finding in result.verified_findings:
            item = evidence_by_id.get(finding.source_id)
            verified = item is not None and finding.quote in item["text"] and _source_current(project, key[1], item)
            entry = {
                "id": new_id(key[0]), "kind": "fact" if verified else "assumption",
                "content": finding.claim, "agent_id": member_id, "source_ids": [message_id],
            }
            if verified:
                entry["sources"] = [{k: item.get(k) for k in ("id", "locator", "version", "line", "message_id")}]
                entry["verification"] = {"quote": finding.quote, "explanation": finding.explanation}
            topic["entries"].append(entry)

    async def _discussion(self, key, turn, budget):
        work = turn["previous_work"]
        pending = [item for item in work if item["reply"] is None]
        host = None
        if not work or (not turn["continuation"] and not is_continuation_nudge(turn["instruction"])):
            materials = {"unfinished_assignments": [
                {"name": item["name"], "task": item["task"][:160]} for item in pending
            ]} if pending else None
            host, result, native, details = await self._ask(
                key, turn, store.HOST, turn["instruction"], budget, "host", materials=materials,
            )
            if result.action != "resume":
                ordered, targets = await self._host_result(key, turn, host, result, native, details)
                return [(item.name, targets[item.name], item.task, item.depends_on) for item in ordered], {}
            if not pending or not result.content.strip() or result.assignments or result.new_topic:
                raise ValueError("Invalid roundtable continuation")

        def resume(session, state):
            self._ensure_active(state, turn, host)
            topic = state["topics"][turn["topic_id"]]
            if host is not None:
                self._record_inserts(session, state, turn, host)
                store.add_message(session, "assistant", result.content, round_id=turn["id"], actor=host, details=details)
                self._save_member(state, turn, host, result, native)
            store.preserve_legacy_assignments(session.id, topic, state["members"])
            topic["pending_summary_round_id"] = turn["id"]
            legacy = [item for item in pending if not item.get("dispatch_message_id")]
            if legacy:
                from .roundtable_references import saved_dispatches
                sources = saved_dispatches(session.id, [topic["id"]])
                for item in legacy:
                    matches = sources[topic["id"], item["name"], item["task"]]
                    if len(matches) == 1:
                        item["dispatch_message_id"] = matches[0]
            pending_by_key = {item["name"]: item for item in pending}
            for assignment in topic["assignments"]:
                work_key = assignment.get("work_key") or state["members"][assignment["agent_id"]]["name"]
                origin = pending_by_key.get(work_key)
                if origin:
                    if origin.get("dispatch_message_id"):
                        assignment["dispatch_message_id"] = origin["dispatch_message_id"]
                    assignment["round_id"] = turn["id"]
                    assignment.pop("issue", None)

        await self._update(key, resume)
        return ([(item["name"], item["agent_id"], item["task"], item["depends_on"]) for item in pending],
                {item["name"]: item["reply"] for item in work if item["reply"] is not None})

    async def _save_member_progress(self, key, turn, member, details, content, *, status):
        def save(session, state):
            self._ensure_active(state, turn, member)
            if not store.has_call_message(session.id, turn["id"], member["id"], details["started_at"]):
                self._record_inserts(session, state, turn, member)
                store.add_message(session, "assistant", content, round_id=turn["id"], actor=member,
                                  details=details, status=status)

        await self._update(key, save)

    async def _run_round(self, key, turn, budget):
        pages = {}
        tau_reads = 0
        target = turn["target_agent_id"]
        if target and target != store.HOST:
            assignments = [(item["name"], item["agent_id"], item["task"], item["depends_on"])
                           for item in turn["previous_work"] if item["reply"] is None]
            replies = {item["name"]: item["reply"] for item in turn["previous_work"] if item["reply"] is not None}
        else:
            assignments, replies = await self._discussion(key, turn, budget)
        partial = False
        issues = {}
        follow_ups = sum(bool(item.get("lineage")) for item in turn["previous_work"])
        prior_work = {item["name"]: item for item in turn["previous_work"]}
        original_dispatches = {item["name"]: item.get("dispatch_message_id") for item in turn["previous_work"]}
        dispatchers = {name: item["dispatch"] for name, item in prior_work.items() if item.get("dispatch")}
        request_goal = turn.get("previous_goal") or turn["instruction"]

        lineages = {name: tuple(prior_work.get(name, {}).get("lineage") or [agent_id]) for name, agent_id, *_ in assignments}
        claimed = set()
        active_names = set()

        async def execute(job):
            nonlocal tau_reads, partial, follow_ups
            name, agent_id, instruction, needs = job
            source = dispatchers.get(name) or (turn["request_ref"] if target == agent_id else {
                "agent_id": store.HOST, "name": "", "message_id": turn.get("dispatch_ids", {}).get(agent_id) or original_dispatches.get(name),
            })
            dispatch = {**source, "task": instruction}
            upstream = [replies[dependency] for dependency in needs]
            seen_evidence = {source_id: pages[source_id] for reply in upstream for source_id in reply["source_ids"]
                             if source_id in pages}
            requested_reads = set()
            final_without_lookup = False
            board_jobs = {item["name"]: (item["agent_id"], item["task"], item["depends_on"])
                          for item in turn["previous_work"]}
            board_jobs.update({label: (owner, task, dependencies) for label, owner, task, dependencies in assignments})
            round_board = {
                "participant_count": len({owner for owner, *_ in board_jobs.values()}),
                "assignments": [
                    {"key": label, "agent_id": owner, "task": task[:130], "depends_on": dependencies,
                     "status": "completed" if label in replies else issues.get(label, "active" if label in active_names else "pending")}
                    for label, (owner, task, dependencies) in board_jobs.items()
                ],
            }
            context = {"round_board": round_board, "user_goal": request_goal[:500], "dependencies": upstream, "evidence": [], "evidence_refs": []}
            events = []
            included_inserts = []
            started_at = None
            try:
                while True:
                    member, result, native, details = await self._ask(key, turn, agent_id, instruction, budget, "member", materials=context, dispatch=dispatch)
                    instruction = member.get("_revised_instruction", instruction)
                    included_inserts.extend(member.get("_included_insert_ids", []))
                    events.extend(details.get("events", []))
                    started_at = started_at or details.get("started_at")
                    if not result.lookup:
                        break
                    if result.content.strip():
                        await self._save_member_progress(key, turn, member, details, result.content, status="succeeded")
                        events.clear()
                        started_at = None
                    if final_without_lookup:
                        issues[name] = "lookup_limit"
                        partial = True
                        return
                    locator = result.lookup.model_dump_json()
                    tau = member.get("engine") == "tau"
                    if locator in requested_reads or len(requested_reads) >= 2 or (tau and tau_reads >= 2):
                        final_without_lookup = True
                        context["lookup_status"] = (
                            "No further lookup is available for this assignment. Return a final result now using "
                            "available evidence, mark gaps unverified, and omit lookup."
                        )
                        continue
                    requested_reads.add(locator)
                    if tau:
                        tau_reads += 1
                    item = await self._read_evidence(key, result.lookup, list(pages.values()))
                    if item is None:
                        context["lookup_status"] = "Evidence not found or unavailable. Mark this unverified."
                    else:
                        context["lookup_status"] = "Evidence is supplied below. Use it to complete the assignment."
                        pages[item["id"]] = item
                        seen_evidence[item["id"]] = item
                        context["evidence"] = [item]
                        context["evidence_refs"] = [
                            {k: previous[k] for k in ("id", "locator", "line", "version")}
                            for previous in seen_evidence.values() if previous is not item
                        ]
                if result.content.strip():
                    member["_included_insert_ids"] = included_inserts
                    lineage = lineages[name]
                    eligible = {item.target_agent_id for item in result.follow_ups}
                    if result.follow_up and not eligible:
                        eligible.add(result.follow_up.target_agent_id)
                    eligible -= set(lineage) | {store.HOST}
                    slots = min(len(eligible), MAX_FOLLOW_UPS - follow_ups)
                    follow_ups += slots
                    try:
                        requests, reply_id = await self._record_reply(
                            key, turn, member, result, native, seen_evidence,
                            details={
                                **details, "events": events, "started_at": started_at,
                                "call_started_at": details.get("started_at"),
                            },
                            in_reply_to=lineage[-2] if len(lineage) > 1 else None,
                            eligible=eligible,
                            request_limit=slots,
                            work_key=name,
                            lineage=lineage,
                        )
                    except (RoundChanged, ValueError, RuntimeError, TimeoutError):
                        follow_ups -= slots
                        raise
                    reference = {"name": member["name"], "agent_id": agent_id, "message_id": reply_id}
                    replies[name] = {"reference": reference, "name": name, "content": (result.summary or result.content)[:500],
                                     "source_ids": result.source_ids,
                                     **({"report": result.content[:500]} if result.summary and result.summary != result.content else {})}
                    follow_ups += len(requests) - slots
                    for next_name, target_id, task, dependencies, origin in requests:
                        dispatchers[next_name] = origin
                        lineages[next_name] = (*lineage, target_id)
                        assignments.append((next_name, target_id, task, dependencies))
                else:
                    issues.setdefault(name, "no_reply")
                    partial = True
            except RoundChanged:
                issues[name] = "interrupted"
                partial = True
            except (ValueError, RuntimeError, TimeoutError) as exc:
                logger.warning("Roundtable member could not finish", exc_info=True)
                active = self._inflight.get(key, {}).get(agent_id)
                if active and active.round_id == turn["id"]:
                    details = active.member["_message_details"]
                    if content := details.get("live_content"):
                        try:
                            await self._save_member_progress(key, turn, active.member, details, content, status="failed")
                        except RoundChanged:
                            pass
                issues[name] = "timeout" if isinstance(exc, TimeoutError) else "failed"
                partial = True
        running = {}
        async with asyncio.TaskGroup() as group:
            while True:
                waiting = [job for job in assignments if job[0] not in claimed]
                busy_agents = {job[1] for job in running.values()}
                for job in waiting:
                    name, agent_id, _, dependencies = job
                    if len(running) >= MAX_PARALLEL_MEMBERS:
                        break
                    if agent_id not in busy_agents and all(dep in replies for dep in dependencies):
                        active_names.add(name)
                        claimed.add(name)
                        busy_agents.add(agent_id)
                        running[group.create_task(execute(job))] = job
                if not running:
                    for name, *_ in waiting:
                        issues[name] = "dependency"
                    partial |= bool(waiting)
                    break
                completed, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    active_names.remove(running.pop(task)[0])
        if issues:
            def save_issues(_session, state):
                topic = state["topics"].get(turn["topic_id"])
                for assignment in (topic or {}).get("assignments", []):
                    reason = issues.get(assignment.get("work_key") or state["members"][assignment["agent_id"]]["name"])
                    if reason and assignment.get("round_id") == turn["id"]:
                        assignment["issue"] = {"round_id": turn["id"], "reason": reason}
            await self._update(key, save_issues)
        if not target and replies:
            summary_evidence = {source_id: {**item, "text": item["text"][:320]} for source_id, item in pages.items()}
            member, result, native, details = await self._ask(
                key, turn, store.HOST, "Summarize the round and note unresolved assignments.", budget, "summary",
                materials={
                    "dependencies": list(replies.values()),
                    "missing": [name for name, *_ in assignments if name not in replies],
                    "source_details": [
                        {k: item[k] for k in ("id", "locator", "line", "version", "text")}
                        for item in summary_evidence.values()
                    ],
                },
            )
            if result.plan and not result.source_ids:
                result.source_ids = list(dict.fromkeys(
                    source_id for reply in replies.values() for source_id in reply["source_ids"]
                    if source_id in summary_evidence
                ))
            await self._record_reply(key, turn, member, result, native, summary_evidence, details=details, final=True)
        return partial
