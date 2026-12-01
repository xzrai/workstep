"""Roundtable orchestration layered over the shared assistant runtime."""

import asyncio
import logging
from copy import deepcopy

from pydantic import ValidationError

from agent_assistants import roundtable_evidence as evidence
from agent_assistants import roundtable_store as store
from agent_assistants.base import validate_provider_override
from agent_assistants.roundtable_model import ModelResult, RoundtableModelRuntime
from agent_assistants.roundtable_handoff import _source_current
from models import ChatMessage, RoundtableRound
from services.business_ids import new_id
from services.prompt_sections import prompt_context

logger = logging.getLogger(__name__)
MAX_DRAFTS = 32
MAX_FOLLOW_UPS = 2
MAX_MEMBERS = 12
MAX_INPUT = 4096


class RoundChanged(Exception):
    """The persisted round or member no longer owns the result."""


class RoundtableModule:
    def __init__(self, event_bus, project_manager):
        self._bus = event_bus
        self._projects = project_manager
        self._runtime = RoundtableModelRuntime(event_bus, project_manager)
        self._workers = {}
        self._inflight = {}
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
        result = await self._projects.run_db(project_id, lambda _: store.snapshot(project_id, session_id))
        active = self._inflight.get((project_id, session_id))
        return {**result, "active_agent_id": active[0] if result["active_round_id"] and active and not active[1].done() else None}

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
                     draft_id=None, author_name=None):
        def submit(session, state):
            existing = RoundtableRound.get_or_none(
                (RoundtableRound.session == session_id) & (RoundtableRound.key == key)
            )
            if existing is not None:
                return {"round_id": existing.id, "message_id": existing.message_id}
            text, target = content, target_agent_id
            if draft_id:
                draft = next((item for item in state["drafts"] if item["id"] == draft_id), None)
                if draft is None:
                    raise ValueError("Roundtable draft not found")
                text, target = draft["content"], draft["target_agent_id"]
                state["drafts"].remove(draft)
            displayed_target = target
            if target == store.HOST:
                target = None
            if target:
                self._agent(state, target)
            text = self._validate_input(text)
            round_id = new_id(project_id)
            message = store.add_message(
                session, "user", text, round_id=round_id, author_name=author_name, target_agent_id=displayed_target,
            )
            RoundtableRound.create(
                id=round_id, session=session_id, key=key, message_id=message.id,
                target_agent_id=target, topic_id=state["topic_id"],
            )
            return {"round_id": round_id, "message_id": message.id}

        scope = (project_id, session_id)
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

    async def delete_draft(self, project_id, session_id, draft_id):
        def remove(_session, state):
            state["drafts"] = [item for item in state["drafts"] if item["id"] != draft_id]
        await self._update((project_id, session_id), remove)
        return {"deleted": True}

    async def configure(self, project_id, session_id, agent_id, expected_version, changes):
        def edit(_session, state):
            member = self._agent(state, agent_id)
            if member["version"] != expected_version:
                raise ValueError("Roundtable member version changed")
            provider_changed = "provider_id" in changes and changes["provider_id"] != member["provider_id"]
            if provider_changed:
                validate_provider_override(changes["provider_id"], "tau")
            member.update(changes)
            member["version"] += 1
            if provider_changed:
                self._invalidate(member)
            return provider_changed
        key = (project_id, session_id)
        changed = await self._update(key, edit)
        if changed:
            self._cancel_member(key, agent_id)
        return await self.snapshot(*key)

    @staticmethod
    def _invalidate(member):
        member["generation"] += 1
        for field in ("_native_id", "_native_provider", "_native_calls", "_native_topic", "_short", "_short_topic"):
            member.pop(field, None)

    def _cancel_member(self, key, agent_id):
        running = self._inflight.get(key)
        if running and running[0] == agent_id:
            running[1].cancel()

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
            RoundtableRound.update(status=status).where(
                (RoundtableRound.id == round_id) & (RoundtableRound.status == "running")
            ).execute()
        state["active_round_id"] = None
        state["paused"] = True

    async def stop(self, project_id, session_id):
        key = (project_id, session_id)
        await self._update(key, lambda _session, state: self._pause(state, "stopped"))
        self._cancel_round(key)
        return await self.snapshot(*key)

    def _cancel_round(self, key):
        worker = self._workers.get(key)
        if worker is not None and not worker.done() and not worker.cancelling():
            worker.cancel()

    async def resume(self, project_id, session_id):
        key = (project_id, session_id)
        await self._update(key, lambda _session, state: state.update(paused=False))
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
                async with asyncio.timeout(budget.remaining()):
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
        turn = RoundtableRound.select().where(
            (RoundtableRound.session == session.id) & (RoundtableRound.status == "queued")
        ).order_by(RoundtableRound.id).first()
        if turn is None:
            return None
        if turn.target_agent_id and turn.topic_id != state["topic_id"]:
            turn.status = "stale"
            turn.save(only=[RoundtableRound.status])
            return {"stale": True}
        turn.status = "running"
        turn.save(only=[RoundtableRound.status])
        state["active_round_id"] = turn.id
        return {
            **store.round_data(turn), "accepted_topic_id": turn.topic_id, "topic_id": state["topic_id"],
            "instruction": ChatMessage.get_by_id(turn.message_id).content,
        }

    async def _finish(self, key, round_id, status, error=None):
        def finish(_session, state):
            if state["active_round_id"] != round_id:
                return False
            RoundtableRound.update(status=status, error=error).where(
                (RoundtableRound.id == round_id) & (RoundtableRound.status == "running")
            ).execute()
            state["active_round_id"] = None
            return True
        try:
            await self._update(key, finish)
        except ValueError:
            # A stopped table may be archived or removed before its engine exits.
            return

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
                projected_topic = {"id": topic["id"], "title": topic["title"], "summary": topic["summary"]}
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

    async def _ask(self, key, turn, agent_id, instruction, budget, stage, *, materials=None):
        member, context = await self._prepare(key, turn, agent_id)
        context.update(materials or {})
        for bound_key in ("entries", "dependencies"):
            while context.get(bound_key) and len(prompt_context(context, name="roundtable_materials").encode()) > 6144:
                context[bound_key].pop(0)
        if budget.remaining() <= 0:
            raise TimeoutError
        for attempt in range(2):
            task = asyncio.create_task(self._model_turn(*key, member, instruction, context, budget, stage))
            self._inflight[key] = (agent_id, task)
            try:
                await self._changed(key)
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
                if self._inflight.get(key) == (agent_id, task):
                    del self._inflight[key]
        native = {key: raw[key] for key in ("_native_id", "_native_provider") if key in raw}
        data = ModelResult.model_validate({key: value for key, value in raw.items() if not key.startswith("_")})
        return member, data, native

    async def _model_turn(self, project_id, session_id, member, instruction, materials, budget, stage):
        return await self._runtime.model_turn(project_id, session_id, member, instruction, materials, budget, stage)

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

    async def _host_result(self, key, turn, member, result, native):
        if not result.content.strip() or result.action is None:
            raise ValueError("Invalid roundtable host reply")
        if result.action == "discuss" and (not result.topic or not result.assignments):
            raise ValueError("Missing roundtable assignment")
        if result.action != "discuss" and result.assignments:
            raise ValueError("Only discussion can create assignments")
        ordered = self._ordered(result.assignments)

        def commit(session, state):
            self._ensure_active(state, turn, member)
            prior = state["topics"].get(state["topic_id"])
            if result.action == "answer":
                store.add_message(session, "assistant", result.content, round_id=turn["id"], actor=member)
            if result.action == "clarify":
                message = store.add_message(session, "assistant", result.content, round_id=turn["id"], actor=member)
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
                    "id": topic_id, "title": result.topic, "summary": "", "entries": [], "plan": None,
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
                    matching = store.member(new_id(key[0]), item.name, item.role,
                                            model=member["model"], provider_id=member["provider_id"])
                    state["members"][matching["id"]] = matching
                targets[item.name] = matching["id"]
            if ordered:
                state["topics"][state["topic_id"]]["assignments"] = [
                    {"agent_id": targets[item.name], "task": item.task, "round_id": turn["id"]} for item in ordered
                ]
            self._save_member(state, {**turn, "topic_id": state["topic_id"]}, member, result, native)
            return state["topic_id"], targets

        turn["topic_id"], targets = await self._update(key, commit)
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

    async def _record_reply(self, key, turn, member, result, native, evidence_by_id, *, final=False, in_reply_to=None):
        if not result.content.strip():
            raise ValueError("Roundtable reply is empty")
        if not set(result.source_ids) <= evidence_by_id.keys():
            raise ValueError("Invalid roundtable evidence reference")

        def save(session, state):
            self._ensure_active(state, turn, member)
            follow_up = state["members"].get(result.follow_up.target_agent_id) if result.follow_up else None
            if follow_up and follow_up["id"] in (member["id"], store.HOST):
                follow_up = None
            recipient = follow_up["id"] if follow_up else in_reply_to
            user_name = None
            if not recipient and turn["target_agent_id"] == member["id"]:
                user_name = ChatMessage.get_by_id(turn["message_id"]).author_name or ""
            message = store.add_message(
                session, "assistant", result.content, round_id=turn["id"], actor=member,
                target_agent_id=recipient, target_user_name=user_name,
            )
            self._save_member(state, turn, member, result, native)
            topic = state["topics"].get(turn["topic_id"])
            sources = [
                {key: item.get(key) for key in ("id", "locator", "version", "line", "message_id")}
                for source_id in result.source_ids if (item := evidence_by_id.get(source_id))
            ]
            if topic:
                if final:
                    topic["summary"] = (result.summary or result.content)[:600]
                    topic["summary_sources"] = sources
                    self._record_findings(topic, result, message.id, member["id"], evidence_by_id, key)
                    if result.plan:
                        if topic["plan"]:
                            topic.setdefault("past_plans", []).append(topic["plan"])
                        topic["plan"] = {"id": message.id, "content": result.plan, "sources": sources}
                else:
                    topic["entries"].append({
                        "id": message.id, "kind": "assumption" if result.finding_kind == "unverified" else "suggestion",
                        "content": result.summary or result.content[:480], "round_id": turn["id"],
                        "agent_id": member["id"], "source_ids": [message.id], "sources": sources,
                    })
            return follow_up["name"] if follow_up else None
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

    async def _run_round(self, key, turn, budget):
        replies, pages = {}, {}
        reads = 0
        target = turn["target_agent_id"]
        if target and target != store.HOST:
            assignments = [(target, target, turn["instruction"], [])]
        else:
            host, response, native = await self._ask(key, turn, store.HOST, turn["instruction"], budget, "host")
            ordered, targets = await self._host_result(key, turn, host, response, native)
            assignments = [(item.name, targets[item.name], item.task, item.depends_on) for item in ordered]
        partial = False
        follow_ups = 0
        lineages = {name: (agent_id,) for name, agent_id, *_ in assignments}
        for index, (name, agent_id, instruction, needs) in enumerate(assignments):
            if any(dependency not in replies for dependency in needs):
                partial = True
                continue
            seen_evidence = {}
            context = {"dependencies": [replies[dependency] for dependency in needs], "evidence": [], "evidence_refs": []}
            try:
                while True:
                    member, result, native = await self._ask(key, turn, agent_id, instruction, budget, "member", materials=context)
                    if not result.lookup:
                        break
                    if reads >= 2:
                        partial = True
                        break
                    reads += 1
                    item = await self._read_evidence(key, result.lookup, list(pages.values()))
                    if item is None:
                        context["lookup_status"] = "Evidence not found or unavailable. Mark this unverified."
                    else:
                        pages[item["id"]] = item
                        seen_evidence[item["id"]] = item
                        context["evidence"] = [item]
                        context["evidence_refs"] = [
                            {k: previous[k] for k in ("id", "locator", "line", "version")}
                            for previous in seen_evidence.values() if previous is not item
                        ]
                if result.content.strip():
                    lineage = lineages[name]
                    next_member = await self._record_reply(
                        key, turn, member, result, native, seen_evidence,
                        in_reply_to=lineage[-2] if len(lineage) > 1 else None,
                    )
                    replies[name] = {"name": name, "content": (result.summary or result.content)[:500],
                                     "source_ids": result.source_ids}
                    if next_member and follow_ups < MAX_FOLLOW_UPS:
                        target_id = result.follow_up.target_agent_id
                        pending_agents = {item[1] for item in assignments[index + 1:]}
                        if target_id not in lineage and target_id not in pending_agents:
                            follow_ups += 1
                            next_name = f"{name} → {next_member}"
                            lineages[next_name] = (*lineage, target_id)
                            assignments.append((next_name, target_id, result.follow_up.task, [name]))
                else:
                    partial = True
            except RoundChanged:
                partial = True
            except (ValueError, RuntimeError):
                logger.warning("Roundtable member could not finish", exc_info=True)
                partial = True
        if not target and assignments and replies:
            summary_evidence = {source_id: {**item, "text": item["text"][:320]} for source_id, item in pages.items()}
            member, result, native = await self._ask(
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
                ))
            await self._record_reply(key, turn, member, result, native, summary_evidence, final=True)
        return partial
