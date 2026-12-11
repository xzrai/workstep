"""Factual notification audit projection; no content, recipients or config inference."""
import re

from services.memory_secrets import redact


def safe_model_reason(value):
    """Expose a short attributed reason, excluding common credentials and addresses."""
    if not isinstance(value, str):
        return ''
    value = redact(value)
    value = re.sub(r'(?i)\b(?:api[_-]?key|token|password|secret)["\']?\s*[:=]\s*(["\']).*?\1', '[凭据已隐藏]', value)
    value = re.sub(r'(?i)\b(?:bearer\s+\S+|(?:api[_-]?key|token|password|secret)[\"\']?\s*[:=]\s*[\"\']?[^\s,，;；\"\'}]+|sk-[\w-]+)', '[凭据已隐藏]', value)
    value = re.sub(r'https?://[^\s<>]+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}', '[地址已隐藏]', value)
    value = re.sub(r'(?<!\w)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?|/(?:Users|home|private|tmp)/[^\s，；]+', '[地址已隐藏]', value)
    return value.strip()[:1000]

STATES = {'partially_notified', 'silent', 'suppressed', 'deferred', 'notifying', 'notified',
          'delivery_failed', 'failed', 'cancelled', 'unknown'}
REASONS = {'model_silent', 'no_work', 'internal_only', 'proactive_disabled',
           'archived_source', 'contact_policy', 'source_busy', 'duplicate',
           'disabled', 'quiet_hours', 'face_welcome', 'target_missing',
           'stale_result', 'invalid_evidence', 'action_not_applicable',
           'delivered', 'delivery_failed', 'no_targets', 'assessment_failed', 'receipt_unavailable', 'unknown'}


def notification_receipts(run):
    # Main-session status is a separate persisted receipt, not a channel policy.
    return [*(run.get('deliveries') or []), *([run['main_notification']] if run.get('main_notification') else [])]


def notification_projection(run):
    receipts = notification_receipts(run)
    statuses = [row.get('status') for row in receipts]
    if 'delivered' in statuses:
        return {'state': 'notified' if all(status == 'delivered' for status in statuses) else 'partially_notified',
                'reason': 'delivered'}
    if any(status in ('failed', 'delivery_failed') for status in statuses):
        return {'state': 'delivery_failed', 'reason': 'delivery_failed'}
    if any(status in ('queued', 'pending', 'notifying') for status in statuses):
        return {'state':'notifying','reason':'unknown'}
    if statuses and all(status == 'suppressed' for status in statuses):
        return {'state':'suppressed','reason':'quiet_hours'}
    if statuses:
        return {'state':'unknown','reason':'receipt_unavailable'}
    saved = run.get('notification') or {}
    if run.get('status') == 'interrupted' or saved.get('state') == 'notified':
        return {'state':'unknown','reason':'unknown'}
    if saved.get('state') in STATES:
        result = {'state': saved['state'], 'reason': saved.get('reason') if saved.get('reason') in REASONS else 'unknown'}
        return result
    status = run.get('status')
    state = status if status in STATES and status != 'notified' else 'unknown'
    reason = 'assessment_failed' if status == 'failed' else 'delivery_failed' if status == 'delivery_failed' else 'unknown'
    return {'state': state, 'reason': reason}


def notification_audit(run, runs):
    by_id = {row['id']: row for row in runs}
    notices = []
    for notice in run.get('delegation_notifications') or []:
        # Follow only an explicitly recorded link; never join legacy tasks by similarity.
        linked = by_id.get(notice.get('run_id'))
        if notice.get('run_id') and linked is None:
            notices.append({'state':'unknown','reason':'receipt_unavailable'})
        else:
            notices.append(notification_projection(linked or {'notification': notice}))
    return {'notification': notification_projection(run), 'delegation_notifications': notices}


def delivery_failure_reason(error):
    # Transport exceptions may contain URLs, addresses, IDs or credentials.
    known = {
        '来源会话已归档': '来源会话已归档',
        'The source project for the notification does not exist': '通知来源项目已不存在',
        'The source session of the notification has been archived or deleted': '通知目标会话已归档或删除',
        'Notification binding has been disconnected or disabled. Please reselect the receiving session.': '通知绑定已断开或关闭，请重新选择接收会话',
    }
    return known.get(error) or safe_model_reason(error) or '通知投递失败'


def delivery_status(receipts):
    if any(row.get('status') in ('failed', 'delivery_failed') for row in receipts):
        return 'delivery_failed'
    return 'notified' if any(row.get('status') == 'delivered' for row in receipts) else 'silent'
