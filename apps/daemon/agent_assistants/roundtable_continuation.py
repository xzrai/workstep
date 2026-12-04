"""Validate coordinator decisions and recover the outstanding part of a discussion."""

import re

INLINE_REPORT_LIMIT = 500


def dependency_report_fields(content, summary=None):
    text = content or ""
    if len(text) > INLINE_REPORT_LIMIT:
        return {"full_report_available": True}
    if summary and text and text != summary:
        return {"report": text}
    return {}


def unfinished_work(state, *, message_bodies=None):
    topic = state["topics"].get(state["topic_id"])
    if not topic or not topic.get("assignments") or state["clarification"]:
        return []
    feedback = {
        (entry["round_id"], entry["agent_id"], entry.get("work_key")): entry
        for entry in topic["entries"] if entry.get("round_id") and entry.get("agent_id")
        and entry["kind"] in {"suggestion", "assumption"}
    }
    work = []
    for assignment in topic["assignments"]:
        if assignment.get("cancelled"):
            continue
        agent_id = assignment["agent_id"]
        member_name = state["members"][agent_id]["name"]
        work_key = assignment.get("work_key") or member_name
        entry = feedback.get((assignment.get("round_id"), agent_id, work_key))
        if not entry and not assignment.get("work_key"):
            entry = feedback.get((assignment.get("round_id"), agent_id, None))
        # Older boards saved topological order but omitted individual dependencies.
        needs = assignment.get("depends_on")
        reply = None
        if entry:
            message_id = entry.get("result_message_id", entry["id"])
            if entry.get("full_report_available"):
                report_fields = {"full_report_available": True}
            elif entry.get("report"):
                report_fields = {"report": entry["report"]}
            elif message_bodies and message_id in message_bodies:
                report_fields = dependency_report_fields(message_bodies[message_id], entry["content"])
            else:
                report_fields = {}
            reply = {
                "name": work_key, "content": entry["content"],
                "kind": entry["kind"], "source_ids": [],
                **report_fields,
                "reference": {
                    "name": state["members"][agent_id]["name"], "agent_id": agent_id,
                    "message_id": message_id,
                },
            }
        work.append({
            "name": work_key, "agent_id": agent_id, "task": assignment["task"],
            "dispatch": assignment.get("dispatch"), "lineage": assignment.get("lineage"),
            "round_id": assignment.get("round_id"), "dispatch_message_id": assignment.get("dispatch_message_id"),
            "depends_on": needs if needs is not None else [item["name"] for item in work],
            "reply": reply,
        })
    return work if topic.get("summary_requests") or any(item["reply"] is None for item in work) else []


def pending_direct_work(state):
    work = state.get("direct_work")
    if work and work["topic_id"] == state["topic_id"] and (work.get("summary_requests") or any(
        assignment["reply"] is None and not assignment.get("cancelled") for assignment in work["assignments"]
    )):
        return work
    return None


def resume_source(state):
    if state["active_round_id"]:
        return None
    if direct := pending_direct_work(state):
        return direct["round_id"]
    if host_round := state.get("pending_host_round_id"):
        return host_round
    work = unfinished_work(state)
    if not work:
        return None
    return next((item["round_id"] for item in work if item["reply"] is None and item["round_id"]),
                state["topics"][state["topic_id"]].get("pending_summary_round_id"))


def is_continuation_nudge(instruction):
    text = instruction.strip().casefold()
    if text and all(char in "?？" for char in text):
        return True
    # Whole-message acknowledgements keep the accepted work moving. Leave
    # questions, qualifications and topic changes to the coordinator.
    return text.rstrip("。.!！").strip() in {
        "继续", "接着来", "继续吧", "好", "好的", "好啊", "还好", "可以", "行", "嗯", "没问题",
        "continue", "go ahead", "ok", "okay", "yes",
    }


# Match complete clauses promising future work. A concrete result in a separate
# clause remains eligible, even if the host opens with a commitment.
_PROMISE = re.compile(
    r"(?:(?:(?:我|我们|接下来|稍后)(?:会|将|来|负责|继续|马上|现在就))"
    r"[^。！？\n]*?(?:规划|安排|处理|制定|整理|准备|设计|讨论|分析|跟进|推进|完成)[^。！？\n]*"
    r"|(?:仍|就|继续|将|会)?按(?:照)?[^。！？\n]*(?:方向|思路|范围)(?:来|进行|继续)?(?:规划|推进|整理|设计|执行)"
    r"|(?:i|we)(?:['’]ll| will| (?:am|are) going to)\s+"
    r"(?:plan|arrange|prepare|draft|design|discuss|work on|put together|organize|handle|continue|follow up)\b.*)",
    re.IGNORECASE,
)
_ACK = re.compile(r"好的?|收到|明白了?|了解了?|没问题|sure|ok(?:ay)?|understood", re.I)
_ACK_PREFIX = re.compile(rf"^(?:{_ACK.pattern})[，,。.!！\s]+", re.I)
_AFFIRMATIVE = re.compile(r"是的?|对的?|可以|yes|yeah", re.I)
_POLAR_QUESTION = re.compile(
    r"吗[？?。\s]*$|是否|是不是|可不可以|能不能|"
    r"^\s*(?:is|are|was|were|do|does|did|has|have|can|could|will|would|should)\b", re.I,
)
_CONFIRM_ONLY = re.compile(
    r"(?:只需|只要|只用|仅需|仅|只)(?:回复|确认|答复|回答)|(?:不用|无需|不要)(?:执行|开始|动手|展开)"
    r"|\b(?:just|only) (?:confirm|acknowledge|reply)\b|\b(?:do not|don't) (?:start|execute|proceed)\b", re.I,
)


def grounded_answer(result, user_request):
    evidence = result.answer_evidence
    if not evidence or evidence.user_quote not in user_request or evidence.result_quote not in result.content:
        return False
    if _CONFIRM_ONLY.search(user_request):
        return True
    # Checking the public reply too prevents quoting the noun in "I will prepare a plan".
    for text in (result.content, evidence.result_quote):
        clauses = re.split(r"[。！？.!?；;\n]+", _ACK_PREFIX.sub("", text.strip()))
        clauses = [clause.strip() for clause in clauses if clause.strip()]
        if not clauses or all(_ACK.fullmatch(clause) or _PROMISE.fullmatch(clause) for clause in clauses):
            return False
        if all(_AFFIRMATIVE.fullmatch(clause) for clause in clauses) and not _POLAR_QUESTION.search(user_request):
            return False
    return True


def grounded_deferral(result, user_request, topic_title):
    decision = result.defer_work
    if decision is None or decision.user_quote not in user_request:
        return False
    changes_topic = bool(result.new_topic or (result.topic and result.topic != topic_title))
    if decision.reason == "change_topic":
        return bool(result.topic and changes_topic)
    return not changes_topic
