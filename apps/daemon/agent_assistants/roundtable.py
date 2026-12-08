"""Roundtable orchestration layered over the shared assistant runtime."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from weakref import WeakValueDictionary

from pydantic import ValidationError
from services.llm_json import JsonEnvelopeError

from agent_assistants import roundtable_store as store
from agent_assistants import roundtable_context_handoff as context_handoff
from agent_assistants.base import validate_provider_override
from agent_assistants.roundtable_continuation import (
    dependency_report_fields,
    grounded_answer,
    grounded_deferral,
    is_continuation_nudge,
    pending_direct_work,
    unfinished_work,
)
from agent_assistants.roundtable_model import TASK_LIMIT, ModelResult, RoundtableModelRuntime
from agent_assistants.roundtable_handoff import _source_current
from models import ChatMessage, ChatSession, RoundtableRound, RoundtableInsertReceipt
from agent_assistants.event_replay import _detail_agui_events
from models.fields import utc_now
from services.business_ids import new_id
from services.memory_secrets import redact

logger = logging.getLogger(__name__)
MAX_DRAFTS = 32
MAX_FOLLOW_UPS = 4
MAX_PARALLEL_MEMBERS = 4
MAX_MEMBERS = 12
MAX_INPUT = 4096


def _is_inline_summary_request(turn, request):
    return (request.target_agent_id == store.HOST and request.summarize
            and not request.depends_on and bool(turn.get("topic_id")))


def _normalize_follow_up_target(item, members=None):
    raw = (item.target_agent_id or "").strip()
    if raw == store.HOST:
        return store.HOST
    if members is not None and raw in members:
        return raw
    if raw.casefold() in {"coordinator_id", "coordinator"}:
        return store.HOST
    if members is not None:
        host_name = ((members.get(store.HOST) or {}).get("name") or "").strip()
        if host_name and raw == host_name:
            return store.HOST
    return raw


def _select_follow_up_requests(turn, requests):
    """Use the same valid, stable target selection for budgets and persistence."""
    selected = {}
    for item in requests:
        target = item.target_agent_id
        if store.HOST in item.depends_on or (target == store.HOST and item.depends_on):
            continue
        previous = selected.get(target)
        if previous is None or (
            _is_inline_summary_request(turn, previous) and not _is_inline_summary_request(turn, item)
        ):
            selected[target] = item
    return list(selected.values())


def _scheduled_downstream_agents(assignments, work_key, claimed, replies):
    """Return member IDs already scheduled (directly or transitively) after work_key."""
    upstream_keys = {work_key}
    downstream = set()
    changed = True
    while changed:
        changed = False
        for job_name, job_owner, _, job_deps in assignments:
            if job_name in claimed or job_name in replies or job_name in upstream_keys:
                continue
            if any(dep in upstream_keys for dep in job_deps):
                upstream_keys.add(job_name)
                downstream.add(job_owner)
                changed = True
    return downstream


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
    message_ids: set[str] = field(default_factory=set)
    confirmed_inserts: set[str] = field(default_factory=set)
    live_enabled: bool | None = None
    live_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    cancelled: bool = False


@dataclass
class LiveAssignments:
    topic_id: str | None
    jobs: list[tuple[str, str, str, list[str]]]
    replies: dict[str, dict]
    issues: dict[str, str]
    executing: set[str] = field(default_factory=set)

    def snapshot(self, round_id):
        owners = {name: owner for name, owner, _, _ in self.jobs}
        result = []
        for name, owner, task, dependencies in self.jobs:
            missing = [dep for dep in dependencies if dep not in self.replies]
            if name in self.replies:
                status = "delivered"
            elif name in self.issues:
                status = "interrupted"
            elif any(dep in self.issues for dep in missing):
                status = "blocked"
                missing = [dep for dep in missing if dep in self.issues]
            elif missing:
                status = "waiting"
            elif name in self.executing:
                status = "running"
            else:
                status = "ready"
            result.append({
                "round_id": round_id, "work_key": name, "agent_id": owner, "task": task,
                "status": status, "waiting_for": list(dict.fromkeys(owners[dep] for dep in missing if dep in owners)),
            })
        return result


class RoundtableModule:
    def __init__(self, event_bus, project_manager):
        self._bus = event_bus
        self._projects = project_manager
        self._workers = {}
        self._side_workers = {}
        self._slots = WeakValueDictionary()
        self._activity = WeakValueDictionary()
        self._member_results = {}
        self._live_assignments = {}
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
        workers = [*self._workers.values(), *self._side_workers.values()]
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await self._runtime.shutdown()

    async def snapshot(self, project_id, session_id):
        key = (project_id, session_id)
        previous = dict(self._inflight.get(key, {}))
        result = await self._projects.run_db(project_id, lambda _: store.snapshot(project_id, session_id))
        active_calls = dict(self._inflight.get(key, {}))
        active_rounds = set(result["active_round_ids"])
        persisted = {message["id"] for message in result["messages"]}
        for agent_id, call in previous.items():
            details = call.member["_message_details"]
            if call is not active_calls.get(agent_id) and call.stage == "member" and details.get("live_content") and (
                call.round_id in active_rounds and details["message_id"] not in persisted
            ):
                active_calls[agent_id] = call
        live_messages = []
        stage = None
        for active in active_calls.values():
            if active.cancelled or active.round_id not in active_rounds or (active.stage != "member" and active.task.done()):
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
            "live_assignments": [
                job for rid in result["active_round_ids"]
                if (work := self._live_assignments.get((key, rid))) and result["topic"]
                and work.topic_id == result["topic"]["id"] and not result["paused"]
                for job in work.snapshot(rid)
            ],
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
    def _addressable(state, agent_id):
        member = RoundtableModule._agent(state, agent_id)
        if not member.get("enabled", True):
            raise ValueError("Roundtable member is disabled")
        return member

    @staticmethod
    def _validate_input(content):
        if not content or not content.strip() or len(content.encode()) > MAX_INPUT:
            raise ValueError("Roundtable message must contain 1–4096 UTF-8 bytes")
        return content

    async def submit(self, project_id, session_id, key, content=None, target_agent_id=None,
                     draft_id=None, author_name=None, pending_for_message_id=None, *, draft_ids=None, immediate=False,
                     reset_session=False):
        if draft_ids:
            draft_id = draft_ids[0]
        scope = (project_id, session_id)
        active_calls = self._inflight.get(scope, {})
        active = active_calls.get(target_agent_id or store.HOST) if (pending_for_message_id or immediate) and not reset_session else None
        if draft_id and active_calls:
            def recipient(_):
                _, _, state = store.load(*scope)
                return next((item.get("target_agent_id") or store.HOST for item in state["drafts"] if item["id"] == draft_id), None)
            active = self._inflight.get(scope, {}).get(await self._projects.run_db(project_id, recipient))
        live_item = None
        accepting = False
        preempted = False
        side_id = None
        running_members = [
            (call.round_id, deepcopy(call.member)) for call in active_calls.values()
            if call.stage == "member" and not call.task.done()
        ]

        def submit(session, state):
            from services.chat_worktree import guard_worktree_change
            guard_worktree_change(project_id, session_id)
            nonlocal live_item, preempted, side_id
            existing = RoundtableRound.get_or_none(
                (RoundtableRound.session == session_id) & (RoundtableRound.key == key)
            )
            if existing is not None:
                if state.get("side_rounds", {}).get(existing.id, {}).get("status") == "queued":
                    side_id = existing.id
                return {"round_id": existing.id, "message_id": existing.message_id}
            receipt = RoundtableInsertReceipt.get_or_none(
                (RoundtableInsertReceipt.session == session_id) & (RoundtableInsertReceipt.key == key)
            )
            if receipt:
                return {"draft_id": receipt.id, "pending_for_message_id": receipt.target_message_id}
            auto_insert = immediate and accepting and not state["paused"] and active.round_id in store.active_round_ids(state)
            if pending_for_message_id or auto_insert:
                if not accepting or active.round_id not in store.active_round_ids(state) or state["paused"]:
                    raise ValueError("Roundtable active message changed")
                if auto_insert and active.live_enabled is False:
                    raise ValueError("Roundtable engine does not support live insertion")
                self._addressable(state, active.member["id"])
                if len(state["drafts"]) >= MAX_DRAFTS:
                    raise ValueError("Too many roundtable drafts")
                insert_id = pending_for_message_id or active.member["_message_details"]["message_id"]
                draft = {"id": new_id(project_id), "content": self._validate_input(content),
                         "author_name": author_name, "created_at": utc_now().isoformat(), "target_agent_id": active.member["id"],
                         "pending_for_message_id": insert_id, "pending_round_id": active.round_id}
                if auto_insert:
                    draft.update(processing=True, live_requested=True)
                    live_item = (draft["id"], draft["content"])
                state["drafts"].append(draft)
                RoundtableInsertReceipt.create(id=draft["id"], session=session_id, key=key,
                                              target_message_id=insert_id)
                return {"draft_id": draft["id"], "pending_for_message_id": insert_id}
            text, target = content, target_agent_id
            source = None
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
                                item["pending_round_id"] in store.active_round_ids(state)]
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
                source = draft.get("source") if not draft_ids else None
                submitted_at, sender = draft.get("created_at"), draft.get("author_name") or author_name
                for item in selected:
                    state["drafts"].remove(item)
            displayed_target = target
            if target == store.HOST:
                target = None
            if target:
                self._addressable(state, target)
            else:
                self._addressable(state, store.HOST)
            text = self._validate_input(text)
            if reset_session:
                if store.active_round_ids(state) or RoundtableRound.select().where(
                    (RoundtableRound.session == session_id) & (RoundtableRound.status == "queued")
                ).exists():
                    raise ValueError("Roundtable must be idle to reset before sending")
                member = self._agent(state, target or store.HOST)
                self._invalidate(member)
                member.pop("_pending_context_handoff", None)
                member["version"] += 1
            source_message = ChatMessage.get_by_id(source["message_id"]) if source else None
            if source_message is not None and source_message.content != text and not any(
                item.get("agent_id") == (target or store.HOST) and item["task"] == text
                for item in json.loads(source_message.context_json or "{}").get("assignments", [])
            ):
                source = source_message = None
            if not immediate and source is None and not target and running_members and state["active_round_id"] and not state["paused"]:
                old_round_id = state["active_round_id"]
                for running_round_id, member in running_members:
                    if running_round_id != old_round_id:
                        continue
                    details = member["_message_details"]
                    if not store.has_call_message(session.id, old_round_id, member["id"], details["started_at"]):
                        store.add_message(session, "assistant", details.get("live_content", ""), round_id=old_round_id,
                                          actor=member, details=details, status="interrupted")
                self._pause(state, "interrupted")
                state["paused"] = False
                preempted = True
            starting_host = immediate and not target and not state["paused"] and RoundtableRound.select().where(
                RoundtableRound.session == session_id, RoundtableRound.status == "queued",
                RoundtableRound.target_agent_id.is_null(),
                RoundtableRound.id.not_in(list(state.get("side_rounds", {}))),
            ).exists()
            round_id = new_id(project_id)
            message = source_message if source_message is not None else store.add_message(
                session, "user", text, round_id=round_id, author_name=sender, target_agent_id=displayed_target,
                created_at=submitted_at,
            )
            RoundtableRound.create(
                id=round_id, session=session_id, key=key, message_id=message.id,
                target_agent_id=target, topic_id=state["topic_id"],
            )
            if immediate and state["paused"]:
                state["paused"] = False
                state.pop("paused_for_user", None)
                if not target:
                    state["priority_round_id"] = round_id
            if preempted:
                state["priority_round_id"] = round_id
            if source or immediate and (target or store.active_round_ids(state) or starting_host):
                state.setdefault("side_rounds", {})[round_id] = {"status": "queued"}
                if source_message is not None:
                    state["side_rounds"][round_id]["instruction"] = text
                side_id = round_id
            return {"round_id": round_id, "message_id": message.id}

        if active:
            async with active.insert_lock:
                accepting = (self._inflight.get(scope, {}).get(active.member["id"]) is active
                             and not active.cancelled and not active.task.done())
                if pending_for_message_id:
                    accepting = accepting and active.member["id"] == (target_agent_id or store.HOST) and (
                        active.member["_message_details"]["message_id"] == pending_for_message_id
                    )
                    if accepting:
                        active.insert_targets.add(pending_for_message_id)
                accepted = await self._update(scope, submit, notify=False)
                if live_item:
                    if immediate:
                        active.insert_targets.add(accepted["pending_for_message_id"])
                    active.live_ids.add(live_item[0])
                    active.live_queue.put_nowait(live_item)
                await self._changed(scope)
        else:
            accepted = await self._update(scope, submit)
        if side_id:
            self._kick_side(scope, side_id)
        if preempted:
            worker = self._workers.get(scope)
            self._cancel_round(scope)
            if worker and not worker.done():
                worker.add_done_callback(lambda _: self._kick(scope))
            elif worker and self._workers.get(scope) is worker:
                del self._workers[scope]
        self._kick(scope)
        return accepted

    async def add_draft(self, project_id, session_id, content, target_agent_id):
        def add(_session, state):
            self._addressable(state, target_agent_id or store.HOST)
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
            if not draft or active.round_id not in store.active_round_ids(state):
                return
            group = [item for item in state["drafts"] if item.get("live_group_id", item["id"]) == message_id]
            content = draft.get("batch_content", draft["content"])
            if status == "delivered":
                store.finish_side_delivery(state, draft, True)
                split_message = bool((details.get("live_content") or "").strip())
                if split_message and not (
                    store.has_call_message(session.id, active.round_id, active.member["id"], details["started_at"])
                ):
                    store.add_message(session, "assistant", details.get("live_content", ""), round_id=active.round_id,
                                      actor=active.member, details=details, created_at=details["started_at"])
                source = draft.get("source")
                if source is None:
                    store.add_message(session, "user", content, round_id=active.round_id,
                                      target_agent_id=draft["target_agent_id"], author_name=draft.get("author_name"),
                                      details={"message_id": draft["id"]}, created_at=draft.get("created_at"))
                for item in group:
                    state["drafts"].remove(item)
                return split_message, content, source or {"message_id": draft["id"], "name": draft.get("author_name") or "", "agent_id": None}
            for item in group:
                store.finish_side_delivery(state, item, False)
                self._release_live_draft(item)
        async with active.insert_lock:
            if message_id not in active.live_ids:
                return
            receipt = await self._update(scope, record, notify=False)
            active.live_ids.discard(message_id)
            if receipt is not None:
                split_message, content, reference = receipt
                if reference["agent_id"]:
                    active.confirmed_inserts.add(message_id)
                relation = store.relations(details)
                relation["references"] = [*relation.get("references", []), reference]
                active.member["_references"] = relation["references"]
                if split_message:
                    active.message_ids.add(details["message_id"])
                    details.clear()
                    details.update(relation)
                    details.update(message_id=new_id(scope[0]), started_at=utc_now().isoformat(), events=[], prompt=content)
                else:
                    details.update(relation)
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
                    store.finish_side_delivery(state, draft, False)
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
        key = (project_id, session_id)
        executing = self._inflight.get(key, {}).get(agent_id)

        def edit(session, state):
            member = self._agent(state, agent_id)
            if member["version"] != expected_version:
                raise ValueError("Roundtable member version changed")
            updated, engine_changed, provider_changed = self._member_settings(member, changes)
            if "name" in updated and updated["name"] != member["name"]:
                if agent_id == store.HOST:
                    raise ValueError("Roundtable coordinator name is fixed")
                if any(item["id"] != agent_id and item["name"].casefold() == updated["name"].casefold()
                       for item in state["members"].values()):
                    raise ValueError("Roundtable member name already exists")
                for topic in state["topics"].values():
                    store.preserve_legacy_assignments(session.id, topic, state["members"])
                    for assignment in topic.get("assignments", []):
                        assignment.setdefault("work_key", state["members"][assignment["agent_id"]]["name"])
            if "role" in updated:
                if updated["role"] is None:
                    updated.pop("role")
                elif agent_id == store.HOST and updated["role"] != member["role"]:
                    raise ValueError("Roundtable coordinator role is fixed")
                elif agent_id != store.HOST and updated["role"].casefold() == store.HOST:
                    raise ValueError("Roundtable member role cannot be host")
            context_changed = engine_changed or provider_changed or any(
                field in updated and updated[field] != member.get(field)
                for field in ("prompt", "role", "permission_mode", *store.MODEL_OPTIONS)
            )
            if engine_changed or provider_changed:
                context_handoff.remember_switch(member, updated)
            active_round_id = state["active_round_id"] if context_changed else None
            if context_changed and executing and executing.round_id in store.active_round_ids(state):
                active_round_id = executing.round_id
            if active_round_id and member.get("_deferred_round_id") != active_round_id:
                member["_active_config"] = {
                    field: member.get(field) for field in ("engine", "provider_id", "prompt", "role", "permission_mode", *store.MODEL_OPTIONS)
                }
                member["_deferred_round_id"] = active_round_id
            member.update(updated)
            member["version"] += 1
            session_fields = updated.keys() & {"engine", "provider_id", *store.MODEL_OPTIONS}
            if agent_id == store.HOST and session_fields:
                for field in session_fields:
                    setattr(session, field, member.get(field))
                session.save(only=[getattr(ChatSession, field) for field in session_fields])
            if context_changed and not active_round_id:
                self._invalidate(member)
            return context_changed and not active_round_id
        changed = await self._update(key, edit)
        if changed:
            self._cancel_member(key, agent_id)
        return await self.snapshot(*key)

    @staticmethod
    def _member_settings(member, changes):
        from agent_assistants.roundtable_model import validate_roundtable_engine
        from services.chat_permissions import is_valid_permission_mode, validate_permission_selection

        from agent_assistants.roundtable_avatars import validate_appearance

        updated = dict(changes)
        validate_appearance(updated)
        engine = updated.get("engine", member.get("engine", "tau"))
        engine_changed = engine != member.get("engine", "tau")
        if engine_changed:
            validate_roundtable_engine(engine)
            for field in (*store.MODEL_OPTIONS, "provider_id", "permission_mode"):
                updated.setdefault(field, None)
        if "permission_mode" in updated:
            mode = (updated["permission_mode"] or "").strip()
            if mode:
                if not is_valid_permission_mode(mode):
                    raise ValueError("Unsupported roundtable permission mode")
                validate_permission_selection(engine, mode)
            updated["permission_mode"] = mode or None
        provider_changed = "provider_id" in updated and updated["provider_id"] != member["provider_id"]
        if provider_changed or (engine_changed and updated.get("provider_id")):
            validate_provider_override(updated["provider_id"], engine)
        return updated, engine_changed, provider_changed

    async def create_member(self, project_id, session_id, name, changes):
        return await self._create_members(project_id, session_id, [(name, changes)])

    async def import_team(self, project_id, session_id, team_id):
        from agent_assistants.roundtable_team import member_drafts

        drafts = await asyncio.to_thread(member_drafts, team_id)
        return await self._create_members(project_id, session_id, drafts, team_id=team_id)

    async def _create_members(self, project_id, session_id, drafts, *, team_id=None):
        created_ids = []
        def add(_session, state):
            if team_id and team_id in state.get("imported_team_ids", []):
                raise ValueError("Roundtable expert team already imported")
            if len(state["members"]) + len(drafts) > MAX_MEMBERS:
                raise ValueError("Roundtable member limit reached")
            names = [item["name"].casefold() for item in state["members"].values()]
            names.extend(name.casefold() for name, _ in drafts)
            if len(names) != len(set(names)):
                raise ValueError("Roundtable member name already exists")
            host = state["members"][store.HOST]
            for name, changes in drafts:
                settings = {key: host.get(key) for key in ("engine", "provider_id", *store.MODEL_OPTIONS)}
                settings.update(changes)
                role = settings.pop("role", None) or "participant"
                if role.casefold() == store.HOST:
                    raise ValueError("Roundtable member role cannot be host")
                member = store.member(new_id(project_id), name, role, engine="")
                settings, _, _ = self._member_settings(member, settings)
                member.update(settings, prompt=settings.get("prompt") or "")
                state["members"][member["id"]] = member
                created_ids.append(member["id"])
            if team_id:
                state.setdefault("imported_team_ids", []).append(team_id)
        await self._update((project_id, session_id), add)
        result = await self.snapshot(project_id, session_id)
        return {**result, "created_member_ids": created_ids} if team_id else result

    async def delete_member(self, project_id, session_id, agent_id):
        def remove(session, state):
            self._agent(state, agent_id)
            if agent_id == store.HOST:
                raise ValueError("Roundtable coordinator cannot be deleted")
            if ChatMessage.select().where(ChatMessage.session == session.id, ChatMessage.role == "assistant",
                                          ChatMessage.author_id == agent_id).exists():
                raise ValueError("Roundtable member has spoken")
            if store.member_in_use(state, agent_id) or RoundtableRound.select().where(
                RoundtableRound.session == session.id, RoundtableRound.target_agent_id == agent_id,
                RoundtableRound.status.in_(["queued", "running"]),
            ).exists():
                raise ValueError("Roundtable member is in use")
            for topic in state["topics"].values():
                if any(item.get("agent_id") == agent_id for field in ("assignments", "adjusted_assignments", "entries")
                       for item in topic.get(field, [])):
                    topic.setdefault("departed_member_names", {})[agent_id] = state["members"][agent_id]["name"]
            del state["members"][agent_id]
        await self._update((project_id, session_id), remove)
        return await self.snapshot(project_id, session_id)

    @staticmethod
    def _invalidate(member):
        store.invalidate_member(member)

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
                member.pop("_pending_context_handoff", None)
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
        rounds = store.active_round_ids(state)
        if rounds:
            state["last_finished_round_id"] = rounds[0]
            RoundtableRound.update(status=status).where(
                (RoundtableRound.id.in_(rounds)) & (RoundtableRound.status == "running")
            ).execute()
            for member in state["members"].values():
                if member.get("_deferred_round_id") in rounds:
                    RoundtableModule._invalidate(member)
        for work in state.get("side_rounds", {}).values():
            if work["status"] == "running":
                work["status"] = status
        state["active_round_id"] = None
        state["paused"] = True
        state.pop("paused_for_user", None)

    async def stop(self, project_id, session_id, message_id=None):
        key = (project_id, session_id)
        if message_id is not None:
            return await self._stop_execution(key, message_id)
        active_members = [
            (active.round_id, deepcopy(active.member)) for active in self._inflight.get(key, {}).values()
            if active.stage == "member" or not active.task.done()
        ]

        def stop(session, state):
            active_rounds = store.active_round_ids(state)
            for round_id, member in active_members:
                if round_id not in active_rounds:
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

    async def _stop_execution(self, key, message_id):
        calls = self._inflight.get(key, {})
        call = next((call for call in calls.values() if call.member["_message_details"]["message_id"] == message_id
                     or message_id in call.message_ids), None)
        if call is None:
            await self._projects.run_db(key[0], lambda _: store.load(*key, write=True))
            raise ValueError("Roundtable active message changed")
        async with call.insert_lock:
            if (calls.get(call.member["id"]) is not call or call.cancelled or call.task.done()
                    or (call.member["_message_details"]["message_id"] != message_id and message_id not in call.message_ids)):
                raise ValueError("Roundtable active message changed")
            member = deepcopy(call.member)
            active_rounds = {active.round_id for active in calls.values()}
            def stop(session, state):
                if not self._record_cancelled_assignment(session, state, call.round_id, member):
                    return None
                recipient = member["id"]
                pending = []
                for turn in RoundtableRound.select().where(
                    RoundtableRound.session == session.id, RoundtableRound.status.in_(["queued", "running"]),
                ):
                    if (turn.target_agent_id or store.HOST) != recipient or turn.id in active_rounds:
                        continue
                    work = state.get("side_rounds", {}).get(turn.id)
                    # A coordinator's completed intervention may already have
                    # dispatched unrelated members; those are independent work.
                    if turn.status == "running" and recipient == store.HOST and work and work.get("assignments"):
                        continue
                    turn.status = "cancelled"
                    turn.save(only=[RoundtableRound.status])
                    if work:
                        work["status"] = "cancelled"
                    pending.append(turn.id)
                return pending
            pending = await self._update(key, stop, notify=False)
            if pending is None:
                raise ValueError("Roundtable active message changed")
            call.cancelled = True
            call.task.cancel()
            for round_id in pending:
                worker = self._side_workers.get((key, round_id))
                if worker and not worker.done():
                    worker.cancel()
        await self._changed(key)
        return await self.snapshot(*key)

    def _cancel_round(self, key):
        workers = [self._workers.get(key), *self._side_tasks(key)]
        for worker in workers:
            if worker is not None and not worker.done() and not worker.cancelling():
                worker.cancel()

    def _side_tasks(self, key):
        return [task for (scope, _), task in self._side_workers.items() if scope == key]

    def _slot(self, key, agent_id):
        identity = (key, agent_id)
        slot = self._slots.get(identity)
        if slot is None:
            slot = self._slots[identity] = asyncio.Lock()
        return slot

    def _member_activity(self, key, agent_id):
        identity = (key, agent_id)
        event = self._activity.get(identity)
        if event is None:
            event = self._activity[identity] = asyncio.Event()
        return event

    @asynccontextmanager
    async def _member_slot(self, key, agent_id):
        event = self._member_activity(key, agent_id)
        async with self._slot(key, agent_id):
            try:
                yield
            finally:
                event.set()

    async def _forward_side_request(self, key, turn, agent_id):
        slot = self._slot(key, agent_id)
        event = self._member_activity(key, agent_id)
        while slot.locked():
            event.clear()
            active = self._inflight.get(key, {}).get(agent_id)
            if active and not active.task.done():
                if active.live_enabled is False:
                    raise ValueError("Roundtable engine does not support live insertion")
                if await self._steer_message(key, active, turn["instruction"], turn["request_ref"], side_id=turn["id"]):
                    return True
            await event.wait()
        return False

    async def resume(self, project_id, session_id, from_round_id=None):
        key = (project_id, session_id)
        def resume(session, state):
            source_id = store.resume_round_id(session.id, state)
            if from_round_id and source_id != from_round_id:
                return
            state["paused"] = False
            waiting_for_user = state.pop("paused_for_user", False)
            sides = state.get("side_rounds", {})
            for round_id, work in sides.items():
                if work["status"] in {"stopped", "interrupted"} or round_id == source_id:
                    work["status"] = "queued"
                    RoundtableRound.update(status="queued", error=None).where(RoundtableRound.id == round_id).execute()
            side_ids = [round_id for round_id, work in sides.items() if work["status"] == "queued"]
            if source_id in sides:
                return side_ids
            if not source_id or state.get("continuation_round_id"):
                return side_ids
            # A reply sent while waiting for user input must be read before
            # resuming old assignments. Stopped or failed work takes priority otherwise.
            if waiting_for_user and RoundtableRound.select().where(
                RoundtableRound.session == session.id, RoundtableRound.status == "queued",
            ).exists():
                return side_ids
            source = RoundtableRound.get((RoundtableRound.id == source_id) & (RoundtableRound.session == session.id))
            retry_id = new_id(project_id)
            RoundtableRound.create(id=retry_id, session=session.id, key=retry_id, message_id=source.message_id,
                                   target_agent_id=source.target_agent_id, topic_id=state["topic_id"])
            state["continuation_round_id"] = retry_id
            return side_ids

        side_ids = await self._update(key, resume)
        cancelling = [worker for worker in [self._workers.get(key), *self._side_tasks(key)] if worker and worker.cancelling()]
        if cancelling:
            await asyncio.gather(*cancelling, return_exceptions=True)
        for round_id in side_ids or []:
            self._kick_side(key, round_id)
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
            if worker.cancelled():
                self._kick(key)
        if not worker.cancelled() and worker.exception() is not None:
            logger.error("Roundtable scheduler failed", exc_info=worker.exception())

    def _kick_side(self, key, round_id):
        identity = (key, round_id)
        if self._closing or identity in self._side_workers:
            return
        task = asyncio.create_task(self._consume_side(key, round_id), name=f"roundtable:{round_id}")
        self._side_workers[identity] = task

        def finished(done):
            if self._side_workers.get(identity) is done:
                self._side_workers.pop(identity)
            if not done.cancelled() and done.exception() is not None:
                logger.error("Roundtable recipient scheduler failed", exc_info=done.exception())
            if not done.cancelled():
                self._kick(key)

        task.add_done_callback(finished)

    async def _consume_side(self, key, round_id):
        def claim(session, state):
            work = state.get("side_rounds", {}).get(round_id)
            if state["paused"] or not work or work["status"] != "queued":
                return None
            turn = RoundtableRound.get_by_id(round_id)
            if not turn.target_agent_id and not state["active_round_id"] and RoundtableRound.select().where(
                RoundtableRound.session == session.id, RoundtableRound.status == "queued",
                RoundtableRound.target_agent_id.is_null(),
                RoundtableRound.id.not_in(list(state.get("side_rounds", {}))),
            ).exists():
                return {"waiting_for_host": True}
            if not state["members"][turn.target_agent_id or store.HOST].get("enabled", True):
                state["side_rounds"].pop(round_id)
                turn.status = "failed"
                turn.error = "roundtable_member_disabled"
                turn.save(only=[RoundtableRound.status, RoundtableRound.error])
                return {"stale": True}
            turn.status = "running"
            turn.save(only=[RoundtableRound.status])
            work["status"] = "running"
            request = ChatMessage.get_by_id(turn.message_id)
            instruction = work.get("instruction", request.content)
            if turn.target_agent_id and "assignments" not in work:
                work["assignments"] = [{
                    "name": turn.target_agent_id, "agent_id": turn.target_agent_id, "task": instruction,
                    "depends_on": [], "reply": None,
                }]
            topic = state["topics"].get(turn.topic_id)
            return {
                **store.round_data(turn), "side": True, "instruction": instruction,
                "accepted_topic_id": turn.topic_id, "topic_id": turn.topic_id,
                "previous_goal": store.assignment_goal(topic) if (not turn.target_agent_id and topic) else None,
                "request_ref": {"message_id": request.id, "name": request.author_name or "", "agent_id": request.author_id},
                "previous_work": work.get("assignments"), "lineage": work.get("lineage", []),
            }

        event = self._member_activity(key, store.HOST)
        while True:
            event.clear()
            claimed = await self._update(key, claim, notify=False)
            if not claimed or not claimed.get("waiting_for_host"):
                break
            self._kick(key)
            await event.wait()
        if claimed:
            await self._changed(key)
            if not claimed.get("stale"):
                await self._execute_claimed(key, claimed)

    async def _consume(self, key):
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
            await self._execute_claimed(key, claimed)

    async def _execute_claimed(self, key, claimed):
        from engines.tau import TauRoundtableBudget

        budget = TauRoundtableBudget()
        errors = claimed["execution_errors"] = []
        try:
            partial = await self._run_round(key, claimed, budget)
            status = "partial" if partial else "succeeded"
        except asyncio.CancelledError:
            await self._finish(key, claimed["id"], "interrupted")
            raise
        except RoundChanged:
            status = "interrupted"
        except TimeoutError as exc:
            status = "partial"
            errors.append(redact(str(exc) or type(exc).__name__))
        except (ValueError, ValidationError) as exc:
            detail = redact(str(exc) or type(exc).__name__)
            logger.warning("Roundtable turn returned invalid result: %s", detail)
            status = "partial"
            errors.append(detail)
        except Exception as exc:
            logger.exception("Roundtable turn failed")
            detail = redact(str(exc) or type(exc).__name__)
            status = "partial" if "request budget exhausted" in detail.lower() else "failed"
            errors.append(detail)
        finally:
            self._live_assignments.pop((key, claimed["id"]), None)
        await self._finish(key, claimed["id"], status, "\n".join(errors) or None)

    @staticmethod
    def _has_pending(key):
        try:
            _, _, state = store.load(*key, write=True)
        except ValueError:
            return False
        return RoundtableModule._can_claim_primary(state) and RoundtableRound.select().where(
            (RoundtableRound.session == key[1]) & (RoundtableRound.status == "queued")
            & RoundtableRound.id.not_in(list(state.get("side_rounds", {})))
        ).exists()

    @staticmethod
    def _can_claim_primary(state):
        return not state["paused"] and not state["active_round_id"] and (
            bool(state.get("continuation_round_id")) or not store.active_round_ids(state)
        )

    @staticmethod
    def _claim(session, state):
        if not RoundtableModule._can_claim_primary(state):
            return None
        queued = RoundtableRound.select().where(
            (RoundtableRound.session == session.id) & (RoundtableRound.status == "queued")
            & RoundtableRound.id.not_in(list(state.get("side_rounds", {})))
        )
        priority_id = state.pop("priority_round_id", None)
        turn = queued.where(RoundtableRound.id == priority_id).first() if priority_id else None
        retry_id = None if turn else state.pop("continuation_round_id", None)
        turn = turn or (queued.where(RoundtableRound.id == retry_id).first() if retry_id else None)
        turn = turn or queued.order_by(RoundtableRound.id).first()
        if turn is None:
            return None
        if not state["members"][turn.target_agent_id or store.HOST].get("enabled", True):
            turn.status = "failed"
            turn.error = "roundtable_member_disabled"
            turn.save(only=[RoundtableRound.status, RoundtableRound.error])
            return {"stale": True}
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
            if previous_work:
                missing_report_ids = [
                    item["reply"]["reference"]["message_id"]
                    for item in previous_work
                    if item["reply"] and not item["reply"].get("report")
                    and not item["reply"].get("full_report_available")
                    and (item["reply"].get("reference") or {}).get("message_id")
                ]
                if missing_report_ids:
                    bodies = dict(
                        ChatMessage.select(ChatMessage.id, ChatMessage.content).where(
                            (ChatMessage.session == session.id) & (ChatMessage.id.in_(missing_report_ids))
                        ).tuples()
                    )
                    previous_work = unfinished_work(state, message_bodies=bodies)
            if not previous_work:
                state["pending_host_round_id"] = turn.id
        topic = state["topics"].get(state["topic_id"])
        return {
            "request_ref": {"message_id": request.id, "name": request.author_name or "", "agent_id": None},
            "continuation": continuation,
            **store.round_data(turn), "accepted_topic_id": turn.topic_id, "topic_id": state["topic_id"],
            "instruction": request.content,
            "previous_goal": store.assignment_goal(topic) if previous_work and topic and not turn.target_agent_id else None,
            "previous_work": previous_work,
        }

    async def _finish(self, key, round_id, status, error=None):
        def finish(_session, state):
            side = state.get("side_rounds", {}).get(round_id)
            if round_id not in store.active_round_ids(state):
                return False
            RoundtableRound.update(status=status, error=error).where(
                (RoundtableRound.id == round_id) & (RoundtableRound.status == "running")
            ).execute()
            if side is None:
                state["active_round_id"] = None
            elif status == "succeeded" or (not side.get("summary_requests") and side.get("assignments") and all(
                item.get("cancelled") or item["reply"] is not None for item in side["assignments"]
            )):
                state["side_rounds"].pop(round_id)
            else:
                side["status"] = status
            state["last_finished_round_id"] = round_id
            for member in state["members"].values():
                if member.get("_deferred_round_id") == round_id:
                    self._invalidate(member)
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
        if turn.get("side"):
            valid = state.get("side_rounds", {}).get(turn["id"], {}).get("status") == "running"
        else:
            valid = state["active_round_id"] == turn["id"] and state["topic_id"] == turn["topic_id"]
        if not valid:
            raise RoundChanged
        if member is not None and state["members"][member["id"]]["generation"] != member["generation"]:
            raise RoundChanged

    async def _prepare(self, key, turn, agent_id):
        def read(project):
            _, row, state = store.load(*key, write=True)
            self._ensure_active(state, turn)
            member = self._agent(state, agent_id)
            if member.get("enabled", True) is False and agent_id != store.HOST:
                raise ValueError("Roundtable member is disabled")
            topic = state["topics"].get(turn["topic_id"])
            previous = state["topics"].get(turn["accepted_topic_id"])
            summary = member.get("_short") if member.get("_short_topic") == turn["topic_id"] else None
            active_member = deepcopy(member)
            if member.get("_deferred_round_id") == turn["id"]:
                active_member.update(member["_active_config"])
            elif member.get("_deferred_round_id"):
                for field in ("_native_id", "_native_provider", "_native_stage", "_native_profile",
                              "_native_board", "_native_baseline", "_native_compacted", "_native_reply_protocol"):
                    active_member.pop(field, None)
                active_member["_native_calls"] = 0
            if member.get("_pending_context_handoff") and member.get("_deferred_round_id") != turn["id"]:
                packet = context_handoff.prepare(project, key[1], member, turn["message_id"])
                if packet is not None:
                    active_member["_context_handoff"] = packet
                store.put(row, state)
            entries = []
            freshness = {}
            def source_current(source):
                source_id = source["id"]
                if source_id not in freshness:
                    freshness[source_id] = _source_current(project, key[1], source)
                return freshness[source_id]
            for entry in topic["entries"][-5:] if topic else []:
                projected = {k: v for k, v in entry.items() if k not in {"sources", "report", "full_report_available"}}
                if not all(source_current(src) for src in entry.get("sources", [])):
                    projected.update(kind="unverified", needs_review=True)
                entries.append(projected)
            projected_topic = None
            if topic:
                projected_topic = {"id": topic["id"], "title": topic["title"], "summary": topic["summary"],
                                   "board": topic.get("board", "")}
                if not all(source_current(src) for src in topic.get("summary_sources", [])):
                    projected_topic["needs_review"] = True
            current_member = {"id": member["id"], "name": member["name"]}
            if agent_id == store.HOST:
                current_member["engine"] = active_member.get("engine", "tau")
            return active_member, {
                "topic": projected_topic,
                "entries": entries,
                "member_summary": summary, "pending_clarification": state["clarification"],
                "current_member": current_member,
                "available_members": [
                    {"id": candidate["id"], "name": candidate["name"]}
                    for candidate in state["members"].values()
                    if candidate["id"] not in (store.HOST, agent_id) and candidate.get("enabled", True)
                ],
                "accepted_topic": {"id": previous["id"], "title": previous["title"]} if (
                    previous and turn["accepted_topic_id"] != turn["topic_id"]
                ) else None,
            }
        return await self._projects.run_db(key[0], read)

    async def _ask(self, key, turn, agent_id, instruction, budget, stage, *, materials=None, dispatch=None, work_key=None):
        member, context = await self._prepare(key, turn, agent_id)
        if work_key is not None:
            member["_work_key"] = work_key
        context.update(materials or {})
        if stage == "member":
            context["coordinator_id"] = store.HOST
        dependencies = context.get("dependencies", [])
        source_by_dependency = {reply["name"]: reply["reference"] for reply in dependencies if reply.get("reference")}
        if dependencies:
            context["dependencies"] = [
                {
                    **{k: v for k, v in reply.items() if k != "reference"},
                    **({"message_id": reply["reference"]["message_id"]}
                       if (reply.get("reference") or {}).get("message_id") else {}),
                }
                for reply in dependencies
            ]
        if stage == "member" and source_by_dependency:
            upstream_messages = {ref["message_id"] for ref in source_by_dependency.values()}
            context["entries"] = [entry for entry in context["entries"]
                                  if entry.get("result_message_id", entry["id"]) not in upstream_messages
                                  or entry.get("kind") == "assumption" or entry.get("needs_review")]
        for bound_key in ("entries", "dependencies"):
            while context.get(bound_key) and (
                len(RoundtableModelRuntime._materials_prompt(context, stage).encode())
                + len(RoundtableModelRuntime._board_prompt(context.get("round_board"), None).encode()) > 6144
            ):
                context[bound_key].pop(0)
        refs = [source_by_dependency[reply["name"]] for reply in context.get("dependencies", [])
                if reply["name"] in source_by_dependency]
        if stage in {"host", "intervention"}:
            refs = [turn["request_ref"]]
        elif stage == "summary":
            refs = [*turn["summary_refs"], *refs]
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
            if native.get("_native_id"):
                self._apply_native(member, native)
            if handoff := member.pop("_context_handoff", None):
                def consume(_session, state):
                    self._ensure_active(state, turn, member)
                    context_handoff.consume(self._projects.get_project_by_id(key[0]), state["members"][agent_id], handoff["id"])
                await self._update(key, consume)
            if stage in {"host", "intervention"} and data.lookup_models:
                if "member_model_options" in context:
                    raise ValueError("Roundtable model choices were already loaded")
                turn["model_choices_requested"] = True
                from services.roundtable_model_options import list_options
                choices = await asyncio.to_thread(
                    lambda: list_options(self._projects.get_project_by_id(key[0]))
                )
                context["member_model_options"] = [
                    {field: choice[field] for field in ("engine", "model", "provider_id", "label", "description")}
                    for choice in choices[:16]
                ]
                def member_settings(_project):
                    _, _, state = store.load(*key)
                    return [{field: candidate.get(field) for field in ("id", "name", "role", "version", "engine", "model", "provider_id")}
                            for candidate in state["members"].values() if candidate["id"] != store.HOST]
                context["member_model_settings"] = await self._projects.run_db(key[0], member_settings)
                for bound_key in ("entries", "dependencies", "member_model_options"):
                    while context.get(bound_key) and len(RoundtableModelRuntime._materials_prompt(context, stage).encode()) > 6144:
                        context[bound_key].pop(0)
                continue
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
                           and not item.get("delivery_unconfirmed") and not item.get("source")]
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
            context["revision"] = {
                "instruction": "Continue the same mode. Incorporate the user's follow-up message into the previous result and return the updated result.",
                "original_request": original_instruction,
                "previous_result": data.model_dump(exclude_defaults=True),
            }
            instruction = pending["content"]
            member["_revised_instruction"] = instruction

    async def _call_stage(self, key, turn, member, instruction, context, budget, stage):
        insert_targets = []
        for attempt in range(2):
            member["_message_details"] = {"message_id": new_id(key[0]), "started_at": utc_now().isoformat(), "events": []}
            member["_message_details"].update(references=member["_references"])
            if member.get("_dispatch"):
                member["_message_details"]["dispatch"] = member["_dispatch"]
            task = asyncio.create_task(self._model_turn(*key, member, instruction, context, budget, stage))
            active = ActiveCall(turn["id"], stage, member, task)
            self._inflight.setdefault(key, {})[member["id"]] = active
            self._member_activity(key, member["id"]).set()
            try:
                await self._changed(key)
                raw = await task
                data = ModelResult.model_validate({key: value for key, value in raw.items() if not key.startswith("_")})
                break
            except asyncio.CancelledError:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if asyncio.current_task().cancelling():
                    raise
                raise RoundChanged from None
            except (ValidationError, JsonEnvelopeError) as exc:
                if isinstance(exc, ValidationError):
                    issues = exc.errors(include_input=False, include_url=False, include_context=False)
                    schema_issues = [issue for issue in issues if issue["type"] != "json_invalid"]
                    if schema_issues:
                        messages = []
                        for issue in schema_issues:
                            field = ".".join(map(str, issue["loc"]))
                            if field.endswith(".task") and issue["type"] == "string_too_long":
                                messages.append(f"交接任务过长（最多 {TASK_LIMIT} 字），请让成员把详细说明写入共享文件，再用路径交接。")
                            else:
                                messages.append(f"{field}: {issue['msg']}")
                        raise ValueError(redact("\n".join(dict.fromkeys(messages)))) from exc
                if stage not in {"host", "intervention"}:
                    if isinstance(exc, ValidationError):
                        raise ValueError(redact("\n".join(issue["msg"] for issue in issues))) from exc
                    raise
                details = member["_message_details"]
                if content := details.get("live_content"):
                    await self._save_member_progress(key, turn, member, details, content, status="failed")
                if attempt or active.insert_targets or member.get("_live_user_request"):
                    # Pydantic's default string includes the raw model output.
                    detail = ("\n".join(error["msg"] for error in exc.errors(include_input=False))
                              if isinstance(exc, ValidationError) else str(exc))
                    raise ValueError(redact(detail)) from exc
                context = {**context, "format_correction":
                           "Write the public reply as Markdown, then append exactly one valid control JSON object for the current request. Enclose only the control object in <json> and </json>, each on its own line. Do not put the reply in a content field."}
            except RuntimeError as exc:
                stale_history = any(reason in str(exc) for reason in (
                    "request exceeds the input limit", "Tau session does not exist",
                    "Tau session belongs to a different working directory",
                ))
                if attempt or not member.get("_native_id") or not stale_history:
                    raise
                member.update(_native_id=None, _native_provider=None, _native_stage=None,
                              _native_profile=None, _native_board=None, _native_baseline=None,
                              _native_compacted=None, _native_reply_protocol=None, _native_calls=0)
            finally:
                async with active.insert_lock:
                    insert_targets.extend(active.insert_targets)
                    if active.live_ids:
                        await self._release_unconfirmed(key, active)
                    # A completed member call stays visible until its public row is
                    # committed. Insert acceptance separately checks task.done().
                    if stage != "member" and self._inflight.get(key, {}).get(member["id"]) is active:
                        del self._inflight[key][member["id"]]
        native = {
            key: raw[key]
            for key in ("_native_id", "_native_provider", "_native_stage", "_native_profile",
                        "_native_board", "_native_baseline", "_native_compacted", "_native_reply_protocol")
            if key in raw
        }
        return data, native, raw.get("_message_details", member["_message_details"]), insert_targets

    async def _model_turn(self, project_id, session_id, member, instruction, materials, budget, stage):
        return await self._runtime.model_turn(project_id, session_id, member, instruction, materials, budget, stage)

    @staticmethod
    def _record_inserts(session, state, turn, member):
        included = member.get("_included_insert_ids", [])
        for draft in list(state["drafts"]):
            if draft["id"] in included:
                if not draft.get("source"):
                    store.add_message(session, "user", draft["content"], round_id=turn["id"],
                                      target_agent_id=member["id"], author_name=draft.get("author_name"),
                                      details={"message_id": draft["id"]}, created_at=draft.get("created_at"))
                state["drafts"].remove(draft)

    @staticmethod
    def _apply_native(target, native):
        if native.get("_native_compacted"):
            target.update({
                k: v for k, v in native.items()
                if k not in {"_native_board", "_native_baseline", "_native_compacted"}
            })
            target.pop("_native_board", None)
            target.pop("_native_baseline", None)
            target["_native_compacted"] = True
        else:
            target.update({k: v for k, v in native.items() if k != "_native_compacted"})
            target.pop("_native_compacted", None)

    @staticmethod
    def _save_member(state, turn, member, data, native):
        current = state["members"][member["id"]]
        if data.summary:
            current.update(_short=data.summary, _short_topic=turn["topic_id"])
        if native.get("_native_id"):
            RoundtableModule._apply_native(current, native)
            current.update(_native_topic=turn["topic_id"], _native_calls=member.get("_native_calls", 0) + 1)

    @staticmethod
    def _ordered(assignments, *, completed=()):
        pending = {item.name: item for item in assignments}
        if len(pending) != len(assignments):
            raise ValueError("Duplicate roundtable assignment")
        order = []
        seen = set(completed) - pending.keys()
        while pending:
            ready = next((item for item in pending.values() if set(item.depends_on) <= seen), None)
            if ready is None:
                raise ValueError("Invalid roundtable dependencies")
            del pending[ready.name]
            seen.add(ready.name)
            order.append(ready)
        return order

    def _assignment_targets(self, key, state, turn, member, ordered):
        targets = {}
        for item in ordered:
            matching = next((entry for entry in state["members"].values()
                             if entry["id"] != store.HOST and entry["name"] == item.name), None)
            if matching is not None and not matching.get("enabled", True):
                raise ValueError("Roundtable member is disabled")
            if matching is None:
                if len(state["members"]) >= MAX_MEMBERS:
                    raise ValueError("Roundtable member limit reached")
                selected = (item.engine, item.model, item.provider_id)
                if any(value is not None for value in selected):
                    from services.roundtable_model_options import list_options
                    project = self._projects.get_project_by_id(key[0])
                    choices = list_options(project)
                    if not item.engine or not item.model or item.provider_id is None or not any(
                        (choice["engine"], choice["model"], choice["provider_id"]) == selected
                        for choice in choices
                    ):
                        raise ValueError("Roundtable member model is not a tested combination")
                matching = store.member(
                    new_id(key[0]), item.name, item.role,
                    engine=item.engine or member.get("engine", "tau"),
                    provider_id=item.provider_id if item.provider_id is not None else member["provider_id"],
                    **({"model": item.model, **{field: None for field in store.MODEL_OPTIONS if field != "model"}}
                       if item.engine else {field: member.get(field) for field in store.MODEL_OPTIONS}),
                )
                state["members"][matching["id"]] = matching
            elif any(value is not None for value in (item.engine, item.model, item.provider_id)) and (
                item.engine != matching.get("engine") or item.model != matching.get("model")
                or item.provider_id != (matching.get("provider_id") or "")
            ):
                raise ValueError("Existing roundtable member settings cannot be changed by a dispatch")
            targets[item.name] = matching["id"]
        return targets

    def _apply_member_models(self, key, state, updates):
        if not updates:
            return
        from services.roundtable_model_options import list_options

        choices = {(choice["engine"], choice["model"], choice["provider_id"])
                   for choice in list_options(self._projects.get_project_by_id(key[0]))}
        seen = set()
        for update in updates:
            if update.agent_id == store.HOST or update.agent_id in seen:
                raise ValueError("Invalid roundtable member model selection")
            seen.add(update.agent_id)
            target = self._addressable(state, update.agent_id)
            if target["version"] != update.version:
                raise ValueError("Roundtable member version changed")
            executing = self._inflight.get(key, {}).get(update.agent_id)
            if executing and executing.round_id in store.active_round_ids(state):
                raise ValueError("Roundtable member is in use")
            if (update.engine, update.model, update.provider_id) not in choices:
                raise ValueError("Roundtable member model is not a tested combination")
            if (update.engine, update.model, update.provider_id) == (
                target.get("engine"), target.get("model"), target.get("provider_id") or "",
            ):
                continue
            changes = {field: None for field in store.MODEL_OPTIONS}
            changes.update(engine=update.engine, model=update.model, provider_id=update.provider_id or None)
            settings, engine_changed, provider_changed = self._member_settings(target, changes)
            if engine_changed or provider_changed:
                context_handoff.remember_switch(target, settings)
            target.update(settings)
            target["version"] += 1
            self._invalidate(target)

    async def _host_result(self, key, turn, member, result, native, details):
        if not result.content.strip() or result.action is None:
            raise ValueError("Invalid roundtable host reply")
        if result.action == "discuss" and (not result.topic or not result.assignments):
            raise ValueError("Missing roundtable assignment")
        if result.cancel_assignments or result.action == "adjust":
            raise ValueError("Only an active intervention can cancel assignments")
        if result.action != "discuss" and result.assignments:
            raise ValueError("Only discussion can create assignments")
        ordered = self._ordered(result.assignments)

        def commit(session, state):
            self._ensure_active(state, turn, member)
            self._apply_member_models(key, state, result.member_models)
            state.pop("pending_host_round_id", None)
            prior = state["topics"].get(state["topic_id"])
            goal = (state["clarification"] or {}).get("goal") or turn["instruction"]
            if turn["previous_work"] and result.action == "answer" and result.defer_work and result.defer_work.reason == "hold":
                state["paused"] = True
                state["paused_for_user"] = True
            targets = self._assignment_targets(key, state, turn, member, ordered)
            self._record_inserts(session, state, turn, member)
            message = store.add_message(
                session, "assistant", result.content, round_id=turn["id"], actor=member, details=details,
                assignments=[{"name": item.name, "task": item.task, "agent_id": targets[item.name]} for item in ordered],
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
                    "id": topic_id, "title": result.topic, "summary": "", "board": "", "entries": [],
                    "goal": result.board_goal or store.board_goal_or_title(result.board, result.topic),
                    "goal_source": "coordinator" if result.board_goal else "fallback",
                    "initial_request": goal,
                }
                state["topic_id"] = topic_id
                RoundtableRound.update(topic_id=topic_id).where(RoundtableRound.id == turn["id"]).execute()
            active_topic = state["topics"].get(state["topic_id"])
            if active_topic and result.board_goal:
                active_topic["goal_source"] = "coordinator"
                if result.board_goal != active_topic.get("goal"):
                    active_topic["goal"] = result.board_goal
                    active_topic["goal_complete"] = False
                    active_topic["progress_summary"] = result.summary or result.board or result.content[:600]
            dispatches = {}
            if ordered:
                store.preserve_legacy_assignments(session.id, state["topics"][state["topic_id"]], state["members"])
                topic = state["topics"][state["topic_id"]]
                topic.pop("pending_summary_round_id", None)
                topic.pop("summary_requests", None)
                topic.pop("adjusted_assignments", None)
                topic["goal_complete"] = False
                topic["round_goal"] = goal
                topic["progress_summary"] = result.summary or result.board or ""
                topic["board"] = (result.board or goal)[:1200]
                topic["board_sources"] = []
                assignments = []
                for item in ordered:
                    target_id = targets[item.name]
                    dispatches[target_id] = message.id
                    assignments.append({"agent_id": target_id, "task": item.task, "depends_on": item.depends_on,
                                        "round_id": turn["id"], "dispatch_message_id": message.id})
                state["topics"][state["topic_id"]]["assignments"] = assignments
            self._save_member(state, {**turn, "topic_id": state["topic_id"]}, member, result, native)
            active_topic = state["topics"].get(state["topic_id"])
            topic_goal = (store.assignment_goal(active_topic) or goal) if active_topic else goal
            return state["topic_id"], targets, dispatches, topic_goal

        turn["topic_id"], targets, turn["dispatch_ids"], turn["previous_goal"] = await self._update(key, commit)
        return ordered, targets

    async def _record_reply(self, key, turn, member, result, native, *, details, final=False, eligible=(), request_limit=MAX_FOLLOW_UPS, work_key=None, lineage=()):
        if not result.content.strip():
            raise ValueError("Roundtable reply is empty")
        if result.source_ids:
            # Legacy control blocks may still cite retired lookup results.
            result.source_ids = []
            result.finding_kind = "unverified"

        def save(session, state):
            self._ensure_active(state, turn, member)
            legacy = result.follow_up if not result.follow_ups else None
            user_name = None
            if turn["target_agent_id"] == member["id"]:
                user_name = ChatMessage.get_by_id(turn["message_id"]).author_name or ""
            valid_requests = []
            for item in (result.follow_ups or ([legacy] if legacy else [])):
                raw_target = item.target_agent_id
                target_id = _normalize_follow_up_target(item, state["members"])
                normalized = item if target_id == raw_target else item.model_copy(update={"target_agent_id": target_id})
                is_eligible = target_id in eligible or (
                    target_id == store.HOST and raw_target in eligible
                    and (len(lineage) < MAX_FOLLOW_UPS or _is_inline_summary_request(turn, normalized))
                )
                if (is_eligible and target_id in state["members"]
                        and state["members"][target_id].get("enabled", True)):
                    valid_requests.append(normalized)
            candidates = {item.target_agent_id: item for item in _select_follow_up_requests(turn, valid_requests)}
            accepted = {}
            dispatch_count = 0
            while candidates:
                ready = next((item for item in candidates.values() if set(item.depends_on) <= accepted.keys()
                              and (dispatch_count < request_limit or _is_inline_summary_request(turn, item))), None)
                if ready is None:
                    break
                accepted[ready.target_agent_id] = candidates.pop(ready.target_agent_id)
                if not _is_inline_summary_request(turn, ready):
                    dispatch_count += 1
            mentions = [{"name": state["members"][target]["name"], "task": item.task, "agent_id": target}
                        for target, item in accepted.items()]
            self._record_inserts(session, state, turn, member)
            message = store.add_message(
                session, "assistant", result.content, round_id=turn["id"], actor=member,
                target_user_name=user_name, details=details, assignments=mentions,
            )
            self._save_member(state, turn, member, result, native)
            topic = state["topics"].get(turn["topic_id"])
            direct = state.get("side_rounds", {}).get(turn["id"]) if turn.get("side") else (
                state.get("direct_work") if turn["target_agent_id"] else None
            )
            if topic:
                if final:
                    if direct is not None:
                        direct.pop("summary_requests", None)
                    if topic.get("pending_summary_round_id") == turn["id"]:
                        topic.pop("pending_summary_round_id", None)
                        topic.pop("summary_requests", None)
                    topic["goal_complete"] = result.goal_complete
                    topic["summary"] = (result.summary or result.content)[:600]
                    topic["progress_summary"] = topic["summary"]
                    topic["board"] = (result.board or result.summary or result.content)[:1200]
                    topic["summary_sources"] = []
                    topic["board_sources"] = []
                    for finding in result.verified_findings:
                        topic["entries"].append({
                            "id": new_id(key[0]), "kind": "assumption", "content": finding.claim,
                            "agent_id": member["id"], "source_ids": [message.id],
                        })
                else:
                    topic["goal_complete"] = False
                    report_fields = dependency_report_fields(result.content, result.summary)
                    topic["entries"].append({
                        "id": message.id, "work_key": work_key, "task": member.get("_dispatch", {}).get("task"), "kind": "assumption" if result.finding_kind == "unverified" else "suggestion",
                        "content": result.summary or result.content[:480],
                        **report_fields,
                        "round_id": turn["id"],
                        "agent_id": member["id"], "source_ids": [message.id], "sources": [],
                    })
            if direct is not None and not final:
                report_fields = dependency_report_fields(result.content, result.summary)
                assignment = next(item for item in direct["assignments"] if item["name"] == work_key)
                assignment["reply"] = {
                    "name": work_key, "content": (result.summary or result.content)[:500], "source_ids": [],
                    **report_fields,
                    "reference": {"name": member["name"], "agent_id": member["id"], "message_id": message.id},
                }
                store.record_adjusted_reply(topic, turn["id"], work_key, assignment["reply"])
            requests = []
            coordinator_requests = []
            job_keys = {target: f"{work_key} → {state['members'][target]['name']}" for target in accepted}
            origin = {"agent_id": member["id"], "name": member["name"], "message_id": message.id}
            for target, ready in accepted.items():
                if target == store.HOST:
                    if topic and _is_inline_summary_request(turn, ready):
                        owner = direct if direct is not None else topic
                        owner.setdefault("summary_requests", []).append({"task": ready.task, "reference": origin})
                        if direct is None:
                            topic["pending_summary_round_id"] = turn["id"]
                        continue
                    round_id = new_id(key[0])
                    RoundtableRound.create(id=round_id, session=session.id, key=round_id, message_id=message.id,
                                           topic_id=turn["topic_id"])
                    state.setdefault("side_rounds", {})[round_id] = {
                        "status": "queued", "lineage": [*lineage, store.HOST], "instruction": ready.task,
                    }
                    coordinator_requests.append(round_id)
                    continue
                job_key = job_keys[target]
                dependencies = [work_key, *(job_keys[dep] for dep in ready.depends_on)]
                requests.append((job_key, target, ready.task, dependencies, origin))
                if direct is not None:
                    direct["assignments"].append({
                        "name": job_key, "agent_id": target, "task": ready.task,
                        "depends_on": dependencies, "dispatch": origin, "lineage": [*lineage, target],
                        "reply": None,
                    })
                elif topic:
                    topic["assignments"].append({
                        "agent_id": target, "task": ready.task, "depends_on": dependencies,
                        "work_key": job_key, "round_id": turn["id"], "dispatch_message_id": message.id,
                        "dispatch": origin, "lineage": [*lineage, target],
                    })
            return requests, coordinator_requests, message.id, dispatch_count
        requests, coordinator_requests, message_id, issued = await self._update(key, save)
        for round_id in coordinator_requests:
            self._kick_side(key, round_id)
        return requests, message_id, issued

    async def _steer_message(self, key, active, task, origin, *, side_id=None):
        agent_id = active.member["id"]
        async with active.insert_lock:
            if (active is not self._inflight.get(key, {}).get(agent_id) or active.cancelled
                    or active.task.done() or active.live_enabled is False):
                return None
            target = active.member["_message_details"]["message_id"]

            def save(_session, state):
                if state["paused"] or active.round_id not in store.active_round_ids(state):
                    return None
                self._addressable(state, agent_id)
                if len(state["drafts"]) >= MAX_DRAFTS:
                    raise ValueError("Too many roundtable drafts")
                draft_id = new_id(key[0])
                state["drafts"].append({
                    "id": draft_id, "content": task, "target_agent_id": agent_id,
                    "pending_for_message_id": target, "pending_round_id": active.round_id,
                    "processing": True, "live_requested": True, "source": origin,
                })
                if side_id:
                    side = state["side_rounds"].get(side_id)
                    if not side or side["status"] != "running":
                        raise RoundChanged
                    side["status"] = "delivering"
                    state["drafts"][-1]["side_delivery_round_id"] = side_id
                    RoundtableRound.update(status="running").where(RoundtableRound.id == side_id).execute()
                return draft_id

            message_id = await self._update(key, save, notify=False)
            if message_id:
                active.insert_targets.add(target)
                active.live_ids.add(message_id)
                active.live_queue.put_nowait((message_id, task))
        if message_id:
            await self._changed(key)
        return message_id

    async def _link_insert_result(self, key, turn, name, reply):
        def save(_session, state):
            self._ensure_active(state, turn)
            direct = state["side_rounds"][turn["id"]] if turn.get("side") else (
                state.get("direct_work") if turn["target_agent_id"] else None
            )
            if direct is not None:
                assignment = next(item for item in direct["assignments"] if item["name"] == name)
                assignment["reply"] = reply
            if topic := state["topics"].get(turn["topic_id"]):
                store.record_adjusted_reply(topic, turn["id"], name, reply)
                topic["entries"].append({
                    "id": new_id(key[0]), "result_message_id": reply["reference"]["message_id"],
                    "work_key": name, "kind": "suggestion",
                    "content": reply["content"],
                    **({"report": reply["report"]} if reply.get("report") else {}),
                    **({"full_report_available": True} if reply.get("full_report_available") else {}),
                    "round_id": turn["id"],
                    "agent_id": reply["reference"]["agent_id"], "source_ids": [reply["reference"]["message_id"]],
                })
        await self._update(key, save)

    def _active_assignments(self, key):
        return {
            f"{call.round_id}:{call.member['_work_key']}": call
            for call in self._inflight.get(key, {}).values()
            if call.stage == "member" and "_work_key" in call.member and not call.cancelled and not call.task.done()
        }

    def _record_cancelled_assignment(self, session, state, round_id, member, replacement_id=None):
        details = member["_message_details"]
        current = state["members"][member["id"]]
        if (round_id not in store.active_round_ids(state) or current["generation"] != member["generation"]
                or store.has_call_message(session.id, round_id, member["id"], details["started_at"])):
            return False
        if replacement_id:
            details = {**details, "replacement_message_id": replacement_id}
        store.add_message(session, "assistant", details.get("live_content", ""), round_id=round_id,
                          actor=member, details=details, status="stopped")
        current["generation"] += 1
        work_key = member.get("_work_key")
        if work_key is None:
            return True
        works = [state.get("direct_work"), state.get("side_rounds", {}).get(round_id),
                 *state["topics"].values()]
        for work in works:
            if not work:
                continue
            for assignment in (*work.get("assignments", []), *work.get("adjusted_assignments", [])):
                agent = state["members"][assignment["agent_id"]]
                if (assignment.get("round_id", work.get("round_id", round_id)) == round_id
                        and (assignment.get("work_key") or assignment.get("name") or agent["name"]) == work_key
                        and assignment["agent_id"] == member["id"]):
                    assignment["cancelled"] = True
        return True

    async def _intervention(self, key, turn, budget, *, blocked_work=None):
        if not blocked_work and await self._forward_side_request(key, turn, store.HOST):
            return []
        async with self._member_slot(key, store.HOST):
            active = self._active_assignments(key)
            recovery = {}
            instruction = turn["instruction"]
            completed_work = [item for item in blocked_work or () if item["reply"] is not None]
            if blocked_work:
                recovery = {
                    "cancelled": [item["name"] for item in blocked_work if item.get("cancelled")],
                    "unfinished_assignments": [
                        {field: item[field] for field in ("name", "task", "depends_on")}
                        for item in blocked_work if not item.get("cancelled") and item["reply"] is None
                    ],
                    "dependencies": [item["reply"] for item in completed_work],
                }
                instruction = ("Resume the unfinished assignments. A prerequisite was cancelled. "
                               "Use completed results and adjust the remaining assignments. "
                               "If user input is needed, ask a specific question.\n\n" + instruction)
            member, result, native, details = await self._ask(
                key, turn, store.HOST, instruction, budget, "intervention",
                materials={**recovery, "active_assignments": [
                    {"id": identity, "name": call.member["name"], "task": call.member.get("_dispatch", {}).get("task", "")[:160]}
                    for identity, call in active.items()
                ]},
            )
            if (not result.content.strip() or result.action not in {"answer", "clarify", "adjust"}
                    or result.action != "adjust" and (result.assignments or result.cancel_assignments)
                    or any(identity not in active for identity in result.cancel_assignments)):
                raise ValueError("Invalid roundtable intervention")
            ordered = self._ordered(result.assignments, completed=(item["name"] for item in completed_work))
            running = self._active_assignments(key)
            selected = [running[identity] for identity in dict.fromkeys(result.cancel_assignments) if identity in running]
            cancelled = [(index, call.round_id, deepcopy(call.member)) for index, call in enumerate(selected)]

            def save(session, state):
                self._ensure_active(state, turn, member)
                self._apply_member_models(key, state, result.member_models)
                targets = self._assignment_targets(key, state, turn, member, ordered)
                stopped = [index for index, round_id, worker in cancelled
                           if self._record_cancelled_assignment(session, state, round_id, worker,
                               details["message_id"] if worker["id"] in targets.values() else None)]
                self._record_inserts(session, state, turn, member)
                reply = store.add_message(
                    session, "assistant", result.content, round_id=turn["id"], actor=member, details=details,
                    assignments=[{"name": item.name, "task": item.task, "agent_id": targets[item.name]} for item in ordered],
                )
                work = state["side_rounds"][turn["id"]]
                jobs = []
                for item in ordered:
                    agent_id = targets[item.name]
                    jobs.append({"name": item.name, "agent_id": agent_id, "task": item.task,
                                 "depends_on": item.depends_on, "reply": None, "dispatch": {
                                     "message_id": reply.id, "agent_id": store.HOST, "name": member["name"],
                                 }})
                if blocked_work and not jobs:
                    self._save_member(state, turn, member, result, native)
                    return [], stopped
                work["assignments"] = jobs
                if blocked_work:
                    new_names = {item["name"] for item in jobs}
                    completed = [item for item in completed_work if item["name"] not in new_names]
                    work["assignments"] = completed + jobs
                if topic := state["topics"].get(turn["topic_id"]):
                    if jobs:
                        previous_adjustments = {
                            (item["round_id"], item["work_key"]): item for item in topic.get("adjusted_assignments", [])
                        }
                        replacements = {}
                        for index, round_id, worker in cancelled:
                            if index not in stopped:
                                continue
                            work_key = worker["_work_key"]
                            previous = previous_adjustments.get((round_id, work_key), {})
                            replacements[worker["id"]] = previous.get("replacement_for") or [round_id, work_key]
                        topic.setdefault("adjusted_assignments", []).extend({
                            "agent_id": job["agent_id"], "task": job["task"], "work_key": job["name"],
                            "round_id": turn["id"], "dispatch_message_id": reply.id,
                            **({"replacement_for": replacements[job["agent_id"]]} if job["agent_id"] in replacements else {}),
                        } for job in jobs)
                    if result.board_goal:
                        topic["goal_source"] = "coordinator"
                        topic["goal"] = result.board_goal
                    if jobs or result.board_goal:
                        topic["goal_complete"] = False
                    if result.summary or result.board:
                        topic["progress_summary"] = result.summary or result.board
                    if result.board:
                        topic["board"] = result.board
                        topic["board_sources"] = []
                self._save_member(state, turn, member, result, native)
                return work["assignments"], stopped

            jobs, stopped = await self._update(key, save, notify=False)
            for index in stopped:
                call = selected[index]
                call.cancelled = True
                call.task.cancel()
            await self._changed(key)
            return jobs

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
            if topic.get("summary_requests"):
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
        target = turn["target_agent_id"]
        if turn.get("side") or target and target != store.HOST:
            work = turn["previous_work"]
            # An empty saved list means the coordinator already answered without dispatching work.
            if turn.get("side") and not target and work is None:
                work = turn["previous_work"] = await self._intervention(key, turn, budget)
            elif turn.get("side") and not target and work:
                completed = {item["name"] for item in work if item["reply"] is not None}
                cancelled = {item["name"] for item in work if item.get("cancelled")} - completed
                pending = [item for item in work if item["name"] not in completed and not item.get("cancelled")]
                if (any(cancelled.intersection(item["depends_on"]) for item in pending)
                        and not any(completed.issuperset(item["depends_on"]) for item in pending)):
                    work = turn["previous_work"] = await self._intervention(key, turn, budget, blocked_work=work)
                    if not work:
                        return True
            assignments = [(item["name"], item["agent_id"], item["task"], item["depends_on"])
                           for item in work if item["reply"] is None and not item.get("cancelled")]
            replies = {item["name"]: item["reply"] for item in work if item["reply"] is not None}
        else:
            async with self._member_slot(key, store.HOST):
                assignments, replies = await self._discussion(key, turn, budget)
        partial = False
        issues = {}
        follow_ups = sum(bool(item.get("lineage")) for item in turn["previous_work"])
        prior_work = {item["name"]: item for item in turn["previous_work"]}
        original_dispatches = {item["name"]: item.get("dispatch_message_id") for item in turn["previous_work"]}
        dispatchers = {name: item["dispatch"] for name, item in prior_work.items() if item.get("dispatch")}
        request_goal = turn.get("previous_goal") or turn["instruction"]

        lineages = {name: tuple(prior_work.get(name, {}).get("lineage") or [*turn.get("lineage", []), agent_id])
                    for name, agent_id, *_ in assignments}
        claimed = set()
        active_names = set()
        live = LiveAssignments(turn["topic_id"], assignments, replies, issues)
        self._live_assignments[key, turn["id"]] = live

        async def execute(job):
            nonlocal partial
            name, agent_id, *_ = job
            identity = (key, agent_id)
            if turn.get("side") and target == name:
                try:
                    if await self._forward_side_request(key, turn, agent_id):
                        return
                except (ValueError, RoundChanged):
                    issues[name] = "interrupted"
                    partial = True
                    return
            async with self._member_slot(key, agent_id):
                live.executing.add(name)
                future = self._member_results[identity] = asyncio.get_running_loop().create_future()
                try:
                    await execute_member(job)
                finally:
                    live.executing.discard(name)
                    self._member_results.pop(identity)
                    future.set_result(replies.get(name))

        async def deliver_to_running(job, active, future):
            nonlocal partial
            name, _, task, _ = job
            try:
                message_id = await self._steer_message(key, active, task, dispatchers[name])
                if message_id is None:
                    await execute(job)
                    return
                live.executing.add(name)
                await self._changed(key)
                result = await asyncio.shield(future)
                if result and message_id in active.confirmed_inserts:
                    reply = {**result, "name": name}
                    await self._link_insert_result(key, turn, name, reply)
                    replies[name] = reply
                    return
            except (RoundChanged, ValueError):
                pass
            issues[name] = "interrupted"
            partial = True

        async def execute_member(job):
            nonlocal partial, follow_ups
            name, agent_id, instruction, needs = job
            source = dispatchers.get(name) or (turn["request_ref"] if target == agent_id else {
                "agent_id": store.HOST, "name": "", "message_id": turn.get("dispatch_ids", {}).get(agent_id) or original_dispatches.get(name),
            })
            dispatch = {**source, "task": instruction}
            upstream = [replies[dependency] for dependency in needs]
            board_jobs = {item["name"]: (item["agent_id"], item["depends_on"])
                          for item in turn["previous_work"]}
            board_jobs.update({label: (owner, dependencies) for label, owner, _, dependencies in assignments})
            round_board = {
                "participant_count": len({owner for owner, *_ in board_jobs.values()}),
                "assignments": [
                    {"key": label, "agent_id": owner, "depends_on": dependencies,
                     "status": "completed" if label in replies else issues.get(label, "active" if label in active_names else "pending")}
                    for label, (owner, dependencies) in board_jobs.items()
                ],
            }
            context = {"round_board": round_board, "dependencies": upstream}
            if request_goal != instruction:
                context["user_goal"] = request_goal[:500]
            try:
                member, result, native, details = await self._ask(
                    key, turn, agent_id, instruction, budget, "member", materials=context,
                    dispatch=dispatch, work_key=name,
                )
                if result.content.strip():
                    lineage = lineages[name]
                    follow_up_requests = result.follow_ups or ([result.follow_up] if result.follow_up else [])
                    for item in follow_up_requests:
                        resolved_target = _normalize_follow_up_target(item)
                        if resolved_target != item.target_agent_id:
                            item.target_agent_id = resolved_target
                    follow_up_requests = _select_follow_up_requests(turn, follow_up_requests)
                    eligible = {item.target_agent_id for item in follow_up_requests}
                    inline_summaries = {item.target_agent_id for item in follow_up_requests
                                        if _is_inline_summary_request(turn, item)}
                    eligible -= set(lineage) - {store.HOST}
                    eligible -= _scheduled_downstream_agents(assignments, name, claimed, replies) - {store.HOST}
                    if len(lineage) >= MAX_FOLLOW_UPS:
                        eligible -= {store.HOST} - inline_summaries
                    slots = min(len(eligible - inline_summaries), MAX_FOLLOW_UPS - follow_ups)
                    follow_ups += slots
                    try:
                        requests, reply_id, issued = await self._record_reply(
                            key, turn, member, result, native,
                            details={**details, "call_started_at": details.get("started_at")},
                            eligible=eligible,
                            request_limit=slots,
                            work_key=name,
                            lineage=lineage,
                        )
                    except (RoundChanged, ValueError, RuntimeError, TimeoutError):
                        follow_ups -= slots
                        raise
                    reference = {"name": member["name"], "agent_id": agent_id, "message_id": reply_id}
                    replies[name] = {
                        "reference": reference, "name": name,
                        "content": (result.summary or result.content)[:500],
                        "source_ids": result.source_ids,
                        **dependency_report_fields(result.content, result.summary),
                    }
                    follow_ups += issued - slots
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
                member_name = name
                if active and active.round_id == turn["id"]:
                    member_name = active.member["name"]
                    details = active.member["_message_details"]
                    if content := details.get("live_content"):
                        try:
                            await self._save_member_progress(key, turn, active.member, details, content, status="failed")
                        except RoundChanged:
                            pass
                issues[name] = "timeout" if isinstance(exc, TimeoutError) else "failed"
                detail = redact(str(exc) or type(exc).__name__)
                turn["execution_errors"].append(f"{member_name} · {detail}")
                partial = True
        running = {}
        deliveries = set()
        async with asyncio.TaskGroup() as group:
            while True:
                waiting = [job for job in assignments if job[0] not in claimed]
                busy_agents = {job[1] for task, job in running.items() if task not in deliveries}
                for job in waiting:
                    name, agent_id, _, dependencies = job
                    if not all(dep in replies for dep in dependencies):
                        continue
                    active = self._inflight.get(key, {}).get(agent_id)
                    future = self._member_results.get((key, agent_id))
                    sender = dispatchers.get(name, {}).get("agent_id")
                    if (active and future and active.live_enabled is not False and not active.task.done()
                            and sender is not None and (sender != store.HOST or turn.get("side"))):
                        delivery = group.create_task(deliver_to_running(job, active, future))
                        deliveries.add(delivery)
                        running[delivery] = job
                    elif agent_id not in busy_agents and len(running) - len(deliveries) < MAX_PARALLEL_MEMBERS:
                        busy_agents.add(agent_id)
                        running[group.create_task(execute(job))] = job
                    else:
                        continue
                    active_names.add(name)
                    claimed.add(name)
                await self._changed(key)
                if not running:
                    for name, *_ in waiting:
                        issues[name] = "dependency"
                    partial |= bool(waiting)
                    break
                completed, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    deliveries.discard(task)
                    active_names.remove(running.pop(task)[0])
        if issues:
            def save_issues(_session, state):
                topic = state["topics"].get(turn["topic_id"])
                for assignment in (topic or {}).get("assignments", []):
                    reason = issues.get(assignment.get("work_key") or state["members"][assignment["agent_id"]]["name"])
                    if reason and assignment.get("round_id") == turn["id"]:
                        assignment["issue"] = {"round_id": turn["id"], "reason": reason}
            await self._update(key, save_issues)
        summary_inputs = None
        if replies:
            def summary_context(_):
                _, _, state = store.load(*key)
                self._ensure_active(state, turn)
                topic = state["topics"].get(turn["topic_id"])
                if turn.get("side") or target:
                    work = state["side_rounds"][turn["id"]] if turn.get("side") else state["direct_work"]
                    if work.get("summary_requests"):
                        return work["summary_requests"], {}, []
                elif topic and topic.get("pending_summary_round_id") == turn["id"]:
                    cancelled = {
                        item.get("work_key") or state["members"][item["agent_id"]]["name"]: item["task"][:240]
                        for item in topic.get("assignments", []) if item.get("cancelled")
                    }
                    adjusted = [item for item in topic.get("adjusted_assignments", []) if not item.get("cancelled")]
                    return topic["summary_requests"], cancelled, adjusted
            summary_inputs = await self._projects.run_db(key[0], summary_context)
        if summary_inputs:
            summary_requests, cancelled, adjusted = summary_inputs
            completed = [*replies.values(), *(item["reply"] for item in adjusted if item.get("reply"))]
            summary_turn = {**turn, "summary_refs": [item["reference"] for item in summary_requests]}
            async with self._member_slot(key, store.HOST):
                member, result, native, details = await self._ask(
                    key, summary_turn, store.HOST, "Summarize the current roundtable outcomes.", budget, "summary",
                    materials={
                        "dependencies": completed,
                        "missing": [name for name, *_ in assignments if name not in replies and name not in cancelled],
                        "cancelled": [{"name": name, "task": task} for name, task in cancelled.items()],
                        "pending_adjustments": [{"name": item["work_key"], "task": item["task"][:240]}
                                                for item in adjusted if not item.get("reply")],
                        "summary_requests": [item["task"][:300] for item in summary_requests],
                    },
                )
                await self._record_reply(key, turn, member, result, native, details=details, final=True)
        return partial
