"""Prepare and apply follow-up for digital-person delegations."""

import asyncio
from services.digital_person_notifications import delivery_status
import uuid
from collections import defaultdict

from services.prompt_sections import prompt_section
from models.chat_session import ChatMessage, ChatSession
from models.fields import utc_now
from services.chat_read_state import TERMINAL
from services.digital_person_companion import timestamp
from services.memory_secrets import redact
from services.digital_person_notifications import safe_model_reason
from services.digital_person_tasks import all_executions, find_execution


ACTIVE_TURNS = ('queued', 'running', 'stopping')
FOLLOWUP_LIMIT = 12
CHAT_DELEGATION_LIMIT = 5
MAX_AUTOMATIC_TAKEOVERS = 4
EXECUTION_LABELS = {
    'ready': 'Ready', 'waiting': 'Waiting for input or review',
    'queued': 'Queued', 'running': 'Running', 'stopping': 'Stopping',
    'completed': 'Turn ended', 'failed': 'Failed', 'error': 'Failed',
    'stopped': 'Stopped', 'missing': 'Unavailable',
}
FOLLOWUP_LABELS = {
    'completed': 'Closed', 'needs_user': 'Needs input',
    'stopped': 'Tracking stopped', 'superseded': 'Newer turn',
}
DELEGATION_REVIEW_RULES = (
    'Compare the full reply with the original goal. Treat completion claims as reports. '
    'If material gaps remain (untested cases, missing deliverables, or uncertain results), '
    'continue in the original chat when the worker can resolve them. Ask for the specific check '
    'or fix and its evidence, even if the reply says done. Ignore caveats outside the goal. '
    'Within existing user authorization, answer simple confirmations and choose concrete next steps through continue in the original chat. '
    'For an unfinished goal, keep taking over until automatic_takeovers > 3, then use needs_user with the remaining gap and required user action. '
    'Do not escalate merely because a reply asks whether to continue; vary ineffective instructions. '
    'Use needs_user earlier only for missing user-only information, new authorization, dangerous deletion, irreversible actions or work outside the authorized goal. '
    'For a pending tool permission, inspect question.tool_call and its exact arguments: use approve with question_id and an offered allow_once option_id for ordinary authorized operations. '
    'Never grant persistent permissions or approve dangerous deletion, irreversible or out-of-scope actions; ask the user instead. '
    'To complete, include evidence as a verbatim excerpt of the concrete result from the latest reply.'
)


def _inline_text(text, limit):
    line = ' '.join(redact(text).split())
    if len(line) > limit:
        line = line[:limit - 1] + '…'
    return line.translate(str.maketrans({char: '\\' + char for char in '\\`*_[]<>'}))


def render_delegation_list(items):
    if not items:
        return ''
    lines = []
    for item in items:
        question = item['question']
        followup = item.get('followup_state')
        status = item['status']
        if item.get('archived'):
            label = 'Archived'
        elif question:
            label = 'Needs approval' if question.get('method') == 'session/request_permission' else 'Needs input'
            if item.get('reported_question') == question['id']:
                label += ' (notified)'
        elif followup == 'pending' and status == 'completed':
            label = 'Follow-up pending'
        else:
            label = FOLLOWUP_LABELS.get(followup) or EXECUTION_LABELS.get(status, 'Unknown')
        goal = _inline_text(item.get('title') or item.get('root_instruction') or item['instruction'], 80)
        lines.append(f"- `{item['id']}` · {goal} · **{label}**")
        if item.get('summary'):
            lines.append('  ' + _inline_text(item['summary'], 300))
        if question and question['title']:
            lines.append('  ' + _inline_text(question['title'], 120))
        target = f"task_id={item['task_id']} workflow_id={item.get('workflow_id', '')}" if item.get('task_id') else f"session_id={item['session_id']}"
        lines.append(f"  project_id={item['project_id']} {target} origin_session_id={item['origin_session_id']}")
        updated = timestamp(item.get('updated_at')) or timestamp(item.get('created_at'))
        if updated:
            lines.append(f"  updated_at={updated.astimezone().isoformat(timespec='seconds')}")
    return prompt_section('delegations', '\n'.join(lines))


class NoDelegationProgress(ValueError):
    pass


def continuation_ids(request_id):
    return tuple(str(uuid.uuid5(uuid.NAMESPACE_URL, f'{request_id}:{role}'))
                 for role in ('input', 'assistant'))


def followup_request_id(item):
    version = (item.get('_task_source_signature') or item.get('task_signature')) if item.get('task_id') else item['message_id']
    return f"delegation-followup:{item['id']}:{version}"


def outstanding(items):
    return [item for item in items if item.get('followup_state') == 'pending']


def latest_per_session(items):
    """Project one task per execution chat; retain individual turns in storage."""
    selected = {}
    for item in sorted(reversed(list(items)), key=lambda row: str(row.get('updated_at') or row.get('created_at', '')), reverse=True):
        key = (item.get('project_id'), 'task' if item.get('task_id') else 'chat',
               item.get('task_id') or item.get('session_id') or item['id'])
        selected.setdefault(key, item)
    return list(selected.values())


def allows_action(item, action):
    if item.get('task_id'):
        if action['action'] == 'continue':
            return (item['status'] in ('completed', 'failed', 'waiting')
                    and not item.get('pending_confirmations')
                    and item.get('status_reason') not in ('user_stop', 'manual_review', 'manual_start', 'tool_approval', 'user_input'))
        return action['action'] in ('needs_user', 'notify') or (action['action'] == 'complete' and item['status'] == 'completed')
    if action['action'] == 'approve':
        return bool(item['question'] and item['question'].get('method') == 'session/request_permission')
    return action['action'] in ('needs_user','notify') or (item['status'] == 'completed' and not item['question'])


def validate_actions(actions, sources):
    if not isinstance(actions, list):
        raise ValueError('Invalid delegation actions')
    seen = set()
    for action in actions:
        if not isinstance(action, dict) or not isinstance(action.get('id'), str):
            raise ValueError('Invalid delegation action')
        key = action['id']
        kind = action.get('action')
        body = action.get('option_id') if kind == 'approve' else action.get('instruction') if kind == 'continue' else action.get('summary')
        if (key not in sources or key in seen or kind not in ('continue', 'complete', 'needs_user', 'notify', 'approve')
                or not isinstance(body, str) or not body.strip() or len(body) > 3000):
            raise ValueError('Invalid delegation action or source')
        if kind == 'approve' and (not isinstance(action.get('question_id'), str) or not action['question_id'].strip()):
            raise ValueError('Permission approval requires the current question ID')
        if kind == 'continue' and 'summary' in action and (
            not isinstance(action['summary'],str) or not action['summary'].strip() or len(action['summary'])>3000
        ):
            raise ValueError('Invalid delegation notification summary')
        seen.add(key)


def validate_summaries(updates, sources):
    if not isinstance(updates, list):
        raise ValueError('Invalid delegation summaries')
    seen = set()
    for update in updates:
        target = 'task_id' if isinstance(update, dict) and 'task_id' in update else 'session_id'
        if (not isinstance(update, dict)
                or set(update) != {'delegation_id', 'project_id', target, 'summary'}
                or any(not isinstance(value, str) or not value.strip() for value in update.values())):
            raise ValueError('Invalid delegation summary')
        key = update['delegation_id']
        source = sources.get(key)
        if (not source or key in seen or len(update['summary']) > 3000
                or target != ('task_id' if source.get('task_id') else 'session_id')
                or any(update[field] != source.get(field) for field in ('project_id', target))):
            raise ValueError('Invalid delegation summary source')
        seen.add(key)


def summary_version(item):
    return tuple(item.get(key) for key in (
        'project_id', 'session_id', 'task_id', 'message_id', 'execution_id', 'updated_at',
        'status', 'task_signature', 'summary', 'summary_updated_at'))


class DelegationManagement:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = asyncio.Lock()
        self.tracked = {}
        self.questions = {}

    def track(self, item):
        self.tracked[item['project_id'], item['message_id']] = item['id']

    def interaction(self, project_id, message_id, event_type, data):
        key = (project_id, message_id)
        if key not in self.tracked or not data.get('interaction_id'):
            return
        questions = self.questions.setdefault(key, {})
        identifier = data['interaction_id']
        if event_type == 'interaction_response':
            questions.pop(identifier, None)
        else:
            title = data.get('title') or data.get('prompt') or (data.get('tool_call') or {}).get('title')
            questions[identifier] = {'id': identifier, 'method': data.get('method'),
                                     'title': str(title or '')[:500],
                                     **{key: data[key] for key in ('tool_call', 'options') if key in data}}

    async def finished(self, project_id, message_id):
        key = (project_id, message_id)
        delegation_id = self.tracked.get(key)
        if delegation_id is None:
            return
        status = await self.runtime.projects.run_db(project_id, lambda _: (
            ChatMessage.select(ChatMessage.status).where(ChatMessage.id == message_id).scalar()
        ))
        if status in TERMINAL:
            await self.update_statuses({(delegation_id, message_id): 'completed' if status == 'succeeded' else status})
            self.tracked.pop(key, None)
            self.questions.pop(key, None)

    async def refresh(self, profile=None, *, task_notifications=True):
        if profile is not None and profile.enabled:
            await self.runtime.workflow_delegations.poll(profile, notify=task_notifications)
        state = await self.runtime.state()
        items = [item for item in outstanding(state['delegations'])
                 if not item.get('task_id') and item['status'] not in TERMINAL and item['status'] != 'missing']
        snapshots = await self.read(items)
        previous = {item['id']: item['status'] for item in items}
        changes = {(item['id'], item['message_id']): item['status'] for item in snapshots
                   if previous[item['id']] != item['status']}
        if changes:
            await self.update_statuses(changes)
        if profile is not None:
            async with self.lock:
                state = await self.runtime.state()
                items = {identifier:item for item in all_executions(state)
                         for identifier in (item['id'], item.get('execution_id', item['id']))}
                for run in state['runs']:
                    if not run.get('model_delegation_notice') or run['status']!='deferred':
                        continue
                    item = (run.get('delegation_snapshot') or next(
                        (item for item in all_executions(state) if item.get('notification_run_id') == run['id']), None)
                        or items.get(run.get('delegation_id')))
                    gate = dict(item,question=None) if item else None
                    if gate and await self._still_current(gate):
                        await self._report(dict(item,question=None),run['model_delegation_notice'],
                                           progress=run.get('notice_progress', True),profile=profile)

    async def update_statuses(self, changes):
        def update(state):
            for item in all_executions(state):
                key = (item['id'], item['message_id'])
                if key in changes and item['status'] not in TERMINAL:
                    item['status'] = changes[key]
                    item['updated_at'] = utc_now()
        await self.runtime.mutate(update)

    async def for_conversation(self, session_id, state=None):
        state = state if state is not None else await self.runtime.state()
        from services.digital_person_memory import allowed_projects
        from services.digital_person_channels import shared_origins
        origins = await asyncio.to_thread(shared_origins, session_id, state.get('main_session_id'))
        allowed = set(allowed_projects(self.runtime.projects))
        items = latest_per_session([item for item in state['delegations'] if item['origin_session_id'] in origins
                                   and item['project_id'] in allowed])
        selected = items[:CHAT_DELEGATION_LIMIT]
        statuses = {item['id']: item for item in await self.read(selected)}
        return [statuses[item['id']] for item in selected]

    async def read(self, items, *, include_content=False):
        projects = defaultdict(list)
        for item in items:
            projects[item['project_id']].append(item)

        async def from_project(project_id, batch):
            def select(_):
                fields = [ChatMessage.id, ChatMessage.session, ChatMessage.status, ChatSession.id, ChatSession.archived]
                if include_content:
                    fields.extend((ChatMessage.content, ChatMessage.created_at))
                rows = ChatMessage.select(*fields).join(ChatSession).where(
                    ChatSession.project_id == project_id, ChatMessage.id.in_([d['message_id'] for d in batch]))
                chats = {(row.session_id, row.id): (
                    row.status, row.content if include_content else '',
                    row.created_at.isoformat() if include_content and row.created_at else None, row.session.archived,
                ) for row in rows}
                from services.workflow_delegations import read_task
                tasks = {item['task_id']: read_task(item, include_content) for item in batch if item.get('task_id')}
                return chats, tasks

            if self.runtime.projects.get_project_by_id(project_id) is None:
                return [(item, 'missing', '', None, False) for item in batch]
            rows, tasks = await self.runtime.projects.run_db(project_id, select)
            return [(tasks[item['task_id']], tasks[item['task_id']]['status'], tasks[item['task_id']]['content'], None, tasks[item['task_id']]['archived'])
                    if item.get('task_id') else
                    (item, *rows.get((item['session_id'], item['message_id']), ('missing', '', None, False)))
                    for item in batch]

        groups = await asyncio.gather(*(from_project(pid, batch) for pid, batch in projects.items()))
        records = []
        for group in groups:
            for item, status, content, message_created_at, archived in group:
                if status == 'running' and self.runtime.chats.is_turn_queued(item.get('turn_id', '')):
                    status = 'queued'
                if status == 'succeeded':
                    status = 'completed'
                questions = self.questions.get((item['project_id'], item['message_id']), {})
                question = next(iter(questions.values()), None) if status in ACTIVE_TURNS else None
                record = {**item, 'status': status, 'content': content, 'question': question, 'archived': archived}
                if message_created_at:
                    record['message_created_at'] = message_created_at
                records.append(record)
        return records

    async def eligible(self, state):
        from services.digital_person_memory import allowed_projects
        allowed = set(allowed_projects(self.runtime.projects))
        active = [item for item in outstanding(state['delegations'])
                  if item['project_id'] in allowed or self.runtime.projects.get_project_by_id(item['project_id']) is None]
        if not active:
            return []
        home = await self.runtime.home()

        def idle_origins(_):
            ids = {item['origin_session_id'] for item in active}
            busy = ChatMessage.select(ChatMessage.session).where(
                ChatMessage.session.in_(ids), ChatMessage.status.in_(ACTIVE_TURNS))
            return {row.id for row in ChatSession.select(ChatSession.id).where(
                ChatSession.id.in_(ids), ChatSession.archived == False, ChatSession.id.not_in(busy))}

        idle = await self.runtime.projects.run_db(home.id, idle_origins)
        ready = []
        for item in await self.read(active):
            if item['archived']:
                continue
            if item['origin_session_id'] not in idle:
                continue
            if item.get('task_id'):
                from services.workflow_delegations import task_signature
                signature = task_signature(item)
                if item.get('coordinator_request_id') and item.get('followup_task_signature') == signature:
                    if item.get('coordinator_status') not in ('succeeded','completed','failed','error'):
                        continue
                    if item.get('reviewed_coordinator_request') == item['coordinator_request_id']:
                        continue
                elif item.get('reviewed_task_signature') == signature:
                    continue
                if item['status'] in TERMINAL or item['status'] in ('waiting','missing') or item.get('pending_confirmations'):
                    ready.append({**item, 'task_signature':signature})
                continue
            questions = self.questions.get((item['project_id'], item['message_id']), {})
            question = next((q for q in questions.values() if q['id'] != item.get('reported_question')), None)
            if item['status'] in TERMINAL or item['status'] == 'missing' or question:
                ready.append({**item, 'question': question})
        return ready[:FOLLOWUP_LIMIT]

    async def recover(self, eligible, profile):
        undecided = []
        async with self.lock:
            for item in eligible:
                saved = item.get('followup_decision')
                question = (item['question'] or {}).get('id')
                if saved and item.get('decision_question') == question:
                    if await self._apply_one(item, saved, profile) is False:
                        undecided.append(item)
                else:
                    undecided.append(item)
        return undecided

    async def attach(self, context, eligible):
        groups = context.get('_groups', [context])
        existing = {(m['project_id'], m['session_id'], m['id'])
                    for group in groups for m in group.get('conversation', [])}
        missing = [item for item in eligible if not item.get('task_id') and
                   (item['project_id'], item['session_id'], item['message_id']) not in existing]
        extras = await self.read(missing)
        if extras:
            context['delegation_messages'] = [{
                'id': item['message_id'], 'project_id': item['project_id'], 'session_id': item['session_id'],
                'role': 'assistant',
            } for item in extras]
        context['delegations'] = []
        for item in eligible:
            entry = redact({key: item[key] for key in (
                'id', 'project_id', 'session_id', 'message_id', 'origin_session_id', 'status', 'question',
            )})
            if item.get('task_id'):
                entry.update({key:item[key] for key in ('task_id','steps','status_reason','pending_confirmations','task_signature') if key in item})
            instruction = redact(item['instruction'])
            entry['goal'] = redact(item.get('root_instruction') or item['instruction'])
            entry['automatic_takeovers'] = item.get('automatic_takeovers', 0)
            if instruction != entry['goal']:
                entry['instruction'] = instruction
            if created_at := timestamp(item.get('created_at')):
                entry['created_at'] = created_at.isoformat()
            if item.get('notified'):
                entry['notified'] = True
            context['delegations'].append(entry)
        context['no_work'] = False

    async def summary_sources(self, context):
        # Only actual execution-session evidence in this assigned batch can update
        # a summary; origin/main conversations and unrelated IDs grant no access.
        scopes = {(row['project_id'], row.get('source_kind', 'chat'), row['session_id'])
                  for row in context.get('reflection_batch', [])}
        scopes.update((row['project_id'], 'chat', row['session_id'])
                      for row in context.get('delegation_messages', []))
        scopes.update((row['project_id'], 'task', row['task_id'])
                      for row in context.get('delegations', []) if row.get('task_id'))
        items = latest_per_session((await self.runtime.state())['delegations'])
        sources = {item['id']: dict(item) for item in items
                   if (item['project_id'], 'task' if item.get('task_id') else 'chat',
                       item.get('task_id') or item.get('session_id')) in scopes}
        from services.workflow_delegations import read_task, task_signature
        for item in sources.values():
            if item.get('task_id'):
                snapshot = await self.runtime.projects.run_db(item['project_id'], lambda _, item=item: read_task(item))
                item['_task_source_signature'] = task_signature(snapshot)
        context['delegation_summary_sources'] = redact([
            {'delegation_id': item['id'], 'project_id': item['project_id'],
             **({'task_id':item['task_id']} if item.get('task_id') else {'session_id':item['session_id']}),
             'summary': item.get('summary', ''),
             'goal': item.get('root_instruction') or item.get('instruction', '')}
            for item in sources.values()])
        return sources

    async def write_summaries(self, updates, sources):
        validate_summaries(updates, sources)
        from services.workflow_delegations import read_task, task_signature
        stale = set()
        for update in updates:
            source = sources[update['delegation_id']]
            if source.get('task_id'):
                snapshot = await self.runtime.projects.run_db(source['project_id'], lambda _, source=source: read_task(source))
                if snapshot['archived'] or task_signature(snapshot) != source.get('_task_source_signature'):
                    stale.add(source['id'])
        def write(state):
            written = []
            for update in updates:
                key = update['delegation_id']
                current = next((item for item in state['delegations'] if item['id'] == key), None)
                if key in stale or current is None or summary_version(current) != summary_version(sources[key]):
                    continue
                now = utc_now()
                current.update(summary=redact(update['summary']), summary_updated_at=now, updated_at=now)
                written.append(key)
            return written
        # mutate runs the read/compare/write in the existing serial DB executor.
        return await self.runtime.mutate(write)

    async def link_pending(self, context, eligible, summary_sources):
        """Attach one compact delegation directory to message-owned source groups."""
        groups = context.get('_groups', [context])
        scopes = {(group.get('origin_project_id'), group.get('source_kind', 'chat'), group.get('origin_session_id'))
                  for group in groups if group.get('conversation')}
        items = latest_per_session((await self.runtime.state())['delegations'])
        selected = {item['id']: item for item in items if (
            item['project_id'], 'task' if item.get('task_id') else 'chat',
            item.get('task_id') or item.get('session_id')) in scopes}
        selected.update((item['id'], item) for item in eligible)
        snapshots = await self.read([item for item in selected.values() if not item.get('task_id')])
        task_states = {(group.get('origin_project_id'), group.get('origin_session_id')):group.get('state', {})
                       for group in groups if group.get('source_kind') == 'task'}
        snapshots.extend({**item, **task_states.get((item['project_id'], item['task_id']), {})}
                         for item in selected.values() if item.get('task_id'))
        actionable = {item['id'] for item in eligible}
        directory = []
        for item in snapshots:
            kind = 'task' if item.get('task_id') else 'chat'
            identity = item.get('task_id') or item.get('session_id')
            entry = {key:item[key] for key in (
                'id', 'project_id', 'session_id', 'task_id', 'message_id', 'origin_session_id',
                'status', 'followup_state', 'question', 'automatic_takeovers', 'created_at', 'coordinator_status', 'coordinator_message_id',
            ) if item.get(key) is not None and item.get(key) != ''}
            entry.update(kind=kind, goal=item.get('root_instruction') or item.get('instruction', ''),
                         followup_allowed=item['id'] in actionable,
                         summary_allowed=item['id'] in summary_sources)
            if item.get('instruction') and item['instruction'] != entry['goal']:
                entry['instruction'] = item['instruction']
            if item.get('summary'):
                entry['summary'] = item['summary']
            if item.get('notified'):
                entry['notified'] = True
            directory.append(entry)
            for group in groups:
                if (group.get('origin_project_id'), group.get('source_kind', 'chat'), group.get('origin_session_id')) == (
                        item['project_id'], kind, identity):
                    group['delegation_id'] = item['id']
        context['_pending_delegations'] = redact(directory)
        context['_pending_task_states'] = {
            item['id']:{key:item[key] for key in ('status','status_reason','steps','pending_confirmations') if key in item}
            for item in snapshots if item.get('task_id')}

    async def rebase_summaries(self, sources, actions):
        """Only our accepted continuation may advance a summary's target version."""
        from services.workflow_delegations import read_task, task_signature
        from services.digital_person_tasks import resolve_task
        result = dict(sources)
        state = await self.runtime.state()
        for action in actions:
            old = sources.get(action['id'])
            current = resolve_task(state, action['id'])
            if (not old or action['action'] != 'continue' or not current
                    or current.get('request_id') != followup_request_id(old)
                    or current.get('summary_updated_at')):
                continue
            if old.get('task_id'):
                snapshot = await self.runtime.projects.run_db(old['project_id'], lambda _, old=old: read_task(old))
                if task_signature(snapshot) != old.get('_task_source_signature'):
                    continue
            result[old['id']] = dict(current)
            if current.get('task_id'):
                snapshot = await self.runtime.projects.run_db(current['project_id'], lambda _, current=current: read_task(current))
                result[old['id']]['_task_source_signature'] = task_signature(snapshot)
        return result

    async def flush_notices(self, audit, profile):
        ids = {row.get('run_id') for row in audit if row.get('state') == 'deferred'}
        outcomes = []
        for run in (await self.runtime.state())['runs']:
            if (run['status'] != 'deferred' or (run['id'] not in ids
                    and run.get('notification', {}).get('reason') != 'assessment_processing')):
                continue
            item = run.get('delegation_snapshot')
            if item and await self._still_current(item):
                outcomes.append(await self._report(item, run['model_delegation_notice'],
                    progress=run.get('notice_progress', False), profile=profile))
        return outcomes

    async def apply(self, actions, eligible, profile, *, audit=None, defer_notifications=False):
        sources = {item['id']: item for item in eligible}
        validate_actions(actions, sources)
        applied = set()
        async with self.lock:
            for action in actions:
                item = sources[action['id']]
                if not allows_action(item, action):
                    if audit is not None:
                        audit.append({'state':'suppressed','reason':'action_not_applicable'})
                    continue
                outcome = await self._apply_one(item, redact(action), profile, defer_notifications=defer_notifications)
                if audit is not None:
                    audit.append(outcome if isinstance(outcome, dict) else
                                 {'state':'suppressed','reason':'invalid_evidence' if outcome is False else 'unknown'})
                if outcome is not False:
                    applied.add(item['id'])
            for item in eligible:
                if item.get('task_id') and await self._still_current(item):
                    def reviewed(state, item=item):
                        target = find_execution(state, item)
                        if target:
                            target.update(reviewed_task_signature=item['task_signature'])
                            if (item.get('coordinator_request_id') and item.get('coordinator_status')
                                    in {'succeeded', 'completed', 'failed', 'error'}):
                                target['reviewed_coordinator_request'] = item['coordinator_request_id']
                    await self.runtime.mutate(reviewed)
                if (item['status'] == 'stopped' and not item['question'] and item['id'] not in applied
                        and await self._still_current(item)):
                    # A reviewed interruption with no applicable action needs no further assessment.
                    await self._finish(item, 'stopped')
        return applied


    async def _apply_one(self, item, action, profile, *, defer_notifications=False):
        runtime = self.runtime
        if not await self._still_current(item):
            return {'state':'suppressed','reason': await self._origin_blocker(item) or 'stale_result'}
        if action['action'] == 'approve':
            from services.intervention import intervention_manager
            question = item['question'] or {}
            if question.get('method') != 'session/request_permission' or action.get('question_id') != question.get('id'):
                return False
            pending = next((row['request'] for row in intervention_manager.list_pending_for_task(item.get('turn_id', ''))
                            if row['interaction_id'] == question['id']), None)
            if (not pending or pending.get('tool_call') != question.get('tool_call')
                    or not any(option.get('option_id') == action.get('option_id') and option.get('kind') == 'allow_once'
                               for option in pending.get('options', []))):
                return False
            delivered = intervention_manager.deliver_response(question['id'],
                {'outcome': {'outcome':'selected', 'option_id':action['option_id']}}, task_id=item['turn_id'])
            return {'state':'silent','reason':'internal_only'} if delivered else False
        def reserve(state):
            target = find_execution(state, item)
            if target.get('followup_state') != 'pending':
                return None
            if item['question'] and target.get('reported_question') == item['question']['id']:
                return None
            question_id = (item['question'] or {}).get('id')
            if target.get('decision_question') != question_id:
                target.pop('followup_decision', None)
            target['decision_question'] = question_id
            return target.setdefault('followup_decision', action)

        saved = await runtime.mutate(reserve)
        if saved is None:
            return {'state':'suppressed','reason':'duplicate'}
        if item.get('task_id'):
            return await self._apply_task(item, saved, profile, defer_notifications=defer_notifications)
        if saved['action'] == 'continue':
            if item['status'] != 'completed':
                await self._finish(item, 'needs_user')
                return
            try:
                await runtime.delegate(
                    item['project_id'], saved['instruction'], item['origin_session_id'],
                    followup_request_id(item), item['id'],
                    automatic_result_id=item['message_id'],
                )
            except NoDelegationProgress:
                stalled = {'action': 'needs_user', 'summary':
                           f"我已接管「{safe_model_reason(item.get('title') or item.get('root_instruction') or item['instruction'])[:80]}」4 次，目标仍未完成，需要你查看执行会话决定下一步。"}
                await runtime.mutate(lambda state: find_execution(state, item).update(followup_decision=stalled))
                return await self._report(item, stalled, profile=profile, defer=defer_notifications)
            except Exception:
                notice = await self._report(item, {'action':'notify','summary':
                    f"委派「{safe_model_reason(item.get('title') or item.get('root_instruction') or item['instruction'])[:80]}」自动跟进提交异常，"
                    f"是否已进入执行尚未确认。执行会话：{item['session_id']}（项目：{item['project_id']}），请查看该会话。",'summary_source':'system_status'},
                    progress=True, profile=profile, defer=defer_notifications)
                await self._finish(item, 'needs_user')
                return notice
            notice_decision = saved if saved.get('summary') else dict(saved,
                summary=f"委派「{safe_model_reason(item.get('title') or item.get('root_instruction') or item['instruction'])[:80]}」已提交自动跟进，等待执行结果。",
                summary_source='system_status')
            notice = await self._report(item,notice_decision,progress=True,profile=profile, defer=defer_notifications)
            await self._finish(item, 'continued')
            return notice
        if item['status'] in TERMINAL:
            completing = saved['action'] == 'complete'

            def latest_result(_):
                fields = [ChatMessage.id]
                if completing:
                    fields.append(ChatMessage.content)
                row = ChatMessage.select(*fields).where(ChatMessage.session == item['session_id'],
                    ChatMessage.role == 'assistant').order_by(ChatMessage.created_at.desc()).first()
                return (row.id, row.content if completing else '') if row else (None, '')

            latest, content = await runtime.projects.run_db(item['project_id'], latest_result)
            if latest != item['message_id']:
                await self._finish(item, 'superseded')
                return {'state':'suppressed','reason':'stale_result'}
            if completing:
                evidence = saved.get('evidence')
                excerpt = ' '.join(evidence.split()) if isinstance(evidence, str) else ''
                if not excerpt or len(excerpt) > 320 or excerpt not in ' '.join(redact(content).split()):
                    def release(state):
                        target = find_execution(state, item)
                        if target.get('followup_decision') == saved:
                            target.pop('followup_decision', None)
                            target.pop('decision_question', None)
                    await runtime.mutate(release)
                    return False
        return await self._report(item, saved, profile=profile, defer=defer_notifications)

    async def _apply_task(self, item, saved, profile, *, defer_notifications=False):
        from services.workflow_delegations import task_signature
        from services.digital_person_tasks import resolve_task
        current = resolve_task(await self.runtime.state(), item['id'])
        latest, = await self.read([item], include_content=saved['action'] == 'complete')
        if (not current or current.get('execution_id') != item.get('execution_id')
                or task_signature(latest) != item['task_signature'] or not allows_action(latest, saved)
                or latest.get('coordinator_status') in ('queued','running')):
            def release(state):
                target = find_execution(state, item)
                if target and target.get('followup_decision') == saved:
                    target.pop('followup_decision', None)
            await self.runtime.mutate(release)
            return False
        if saved['action'] == 'continue':
            try:
                await self.runtime.delegate(item['project_id'], saved['instruction'], item['origin_session_id'],
                    followup_request_id(item), item['id'], automatic_result_id=item['task_signature'])
            except NoDelegationProgress:
                saved = {'action':'needs_user', 'summary':'自动跟进已达上限，请查看任务决定下一步。'}
            except Exception:
                saved = {'action':'needs_user', 'summary':'任务跟进提交未确认，请查看原任务；未重新创建任务。'}
            else:
                decision = dict(saved, summary=saved.get('summary') or '已向原任务协调助手提交跟进，等待结果。')
                notice = await self._report(item, decision, progress=True, profile=profile, defer=defer_notifications)
                await self._finish(item, 'continued')
                return notice
        if saved['action'] == 'complete':
            excerpt = ' '.join(str(saved.get('evidence') or '').split())
            if excerpt and (len(excerpt) > 320 or excerpt not in ' '.join(redact(latest['content']).split())):
                await self.runtime.mutate(lambda state: find_execution(state, item).pop('followup_decision', None))
                return False
        return await self._report(item, saved, profile=profile, defer=defer_notifications)

    async def _still_current(self, item):
        if await self._execution_archived(item):
            return False
        if item.get('task_id') and item.get('task_signature'):
            from services.workflow_delegations import task_signature
            current, = await self.read([item])
            if task_signature(current) != item['task_signature']:
                return False
            return await self._origin_blocker(item) is None
        question = item['question']
        if question and question['id'] not in self.questions.get((item['project_id'], item['message_id']), {}):
            return False
        return await self._origin_blocker(item) is None

    async def _execution_archived(self, item):
        if self.runtime.projects.get_project_by_id(item['project_id']) is None:
            return False
        if item.get('task_id'):
            from models import Task
            return bool(await self.runtime.projects.run_db(item['project_id'], lambda _: Task.select(
                Task.archived).where(Task.id == item['task_id']).scalar()))
        return bool(await self.runtime.projects.run_db(item['project_id'], lambda _: (
            ChatSession.select(ChatSession.archived).where(
                ChatSession.id == item['session_id'], ChatSession.project_id == item['project_id'],
            ).scalar()
        )))

    async def _origin_blocker(self, item):
        home = await self.runtime.home()
        def read(_):
            session = ChatSession.get_or_none(ChatSession.id == item['origin_session_id'])
            if session is None or session.archived:
                return 'target_missing'
            if ChatMessage.select().where(ChatMessage.session == item['origin_session_id'],
                                           ChatMessage.status.in_(ACTIVE_TURNS)).exists():
                return 'source_busy'
            return None
        return await self.runtime.projects.run_db(home.id, read)

    @staticmethod
    def _result_state(item, decision):
        if decision['action']=='complete':
            return 'completed'
        if decision['action']=='notify':
            return 'stopped' if item['status']=='stopped' else 'needs_user' if item['status'] in ('failed','error','missing') else 'pending'
        return 'needs_user'

    async def _report(self, item, decision, *, progress=False, profile=None, defer=False):
        if await self._execution_archived(item):
            return {'state':'suppressed','reason':'execution_archived'}
        runtime = self.runtime
        question = item['question']
        version = question['id'] if question else item.get('task_signature') or item['message_id']
        run_key = f"{item['id']}:{version}" + (':progress' if progress else '')
        run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'workstep-managed-delegation:' + run_key))
        blocker = await self._origin_blocker(item)
        deferred = blocker is not None or defer
        notification = {'state':'deferred' if deferred else 'notifying',
                        'reason':blocker or ('assessment_processing' if defer else 'unknown')}
        run = {'id': run_id, 'created_at': utc_now(), 'trigger': 'delegation', 'kind': 'work',
               'origin_session_id': item['origin_session_id'], 'notification_sources': [item['id']],
               'delegation_execution_id': item.get('execution_id', item['id']),
               'status': 'deferred' if deferred else 'notifying', 'summary': decision['summary'], 'sources': {}, 'deliveries': [],
               'managed_followup': True, 'automatic_followup': True}
        run['notification'] = notification
        if progress or defer:
            run.update(model_delegation_notice=decision,delegation_id=item['id'],
                       notice_progress=progress,
                       delegation_snapshot={key:value for key,value in item.items() if key != 'content'})

        def reserve(state):
            target = find_execution(state, item)
            if not progress and target.get('followup_state') != 'pending':
                return False
            existing=next((row for row in state['runs'] if row['id']==run_id),None)
            if existing:
                if existing['status']!='deferred' or deferred:
                    return False
                run['created_at']=existing['created_at']
                existing.update(run)
                return True
            if target.get('notification_run_id') == run_id:
                return False
            target['notification_run_id'] = run_id
            state['runs'].insert(0, run.copy())
            return not deferred

        reserved = await runtime.mutate(reserve)
        if reserved:
            run['notification_attempted_at'] = utc_now().isoformat()
            try:
                run['deliveries'] = await runtime._notify(run['summary'], [item['id']], run_id)
                run['status'] = delivery_status(run['deliveries'])
                if any(row['status']=='delivered' for row in run['deliveries']):
                    run['notified_at'] = utc_now().isoformat()
            except Exception as exc:
                run.update(status='delivery_failed', error=str(exc)[:500])
            run['ended_at'] = utc_now()
            run['notification'] = {'state':run['status'], 'reason':'delivered' if run['status']=='notified'
                                   else 'delivery_failed' if run['status']=='delivery_failed' else 'quiet_hours' if run['deliveries'] else 'no_targets'}
            await runtime.mutate(lambda state: next(row for row in state['runs']
                                                    if row['id'] == run_id).update(run))
        else:
            state = await runtime.state()
            existing = next((row for row in state['runs'] if row['id'] == run_id), None)
            if existing and existing['status']=='deferred':
                return {**existing.get('notification', notification), 'run_id':run_id}
            if existing and existing['status'] in ('interrupted', 'notifying'):
                # The local message ID is stable even if a previous attempt committed it.
                await runtime._deliver_local(item['origin_session_id'], run['summary'], run_id, reflection=True)
                receipt = {'kind': 'local', 'session_id': item['origin_session_id'], 'status': 'delivered'}
                await runtime.mutate(lambda state: next(row for row in state['runs'] if row['id'] == run_id).update(
                    deliveries=[receipt], ended_at=utc_now(), status='notified'))
        if progress:
            await runtime.mutate(lambda state: find_execution(state, item).update(notified=True,notification_run_id=run_id))
            return {**run['notification'], 'run_id':run_id}
        await self._finish(item, 'pending' if question else self._result_state(item,decision),
                           run_id=run_id, question=question)
        return {**run['notification'], 'run_id':run_id}

    async def _finish(self, item, status, *, run_id=None, question=None):
        def finish(state):
            target = find_execution(state, item)
            if target.get('followup_state') != 'pending':
                return
            target.update(followup_state=status, status=item['status'])
            target['updated_at'] = utc_now()
            target.pop('followup_decision', None)
            target.pop('decision_question', None)
            if question:
                target['reported_question'] = question['id']
            if run_id:
                target.update(notified=True, notification_run_id=run_id)
        await self.runtime.mutate(finish)
