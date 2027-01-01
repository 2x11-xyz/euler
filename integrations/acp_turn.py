"""Translate one native Euler coding turn into ACP v1 session updates."""
import asyncio
import json


_BUDGET = "coding call budget exhausted"


def _content(text):
    return [{"type": "content", "content": {"type": "text", "text": text}}]


def _why(event_id, action):
    basis = " ".join(action["basis"].split())
    if len(basis) > 200:
        basis = basis[:199] + "…"
    return f"Why #{event_id}: {basis}"


def _proposal(event_id, proposal, cwd):
    action = proposal["action"]
    tool = action["tool"]
    content = _content(_why(event_id, action))
    title = tool + " " + json.dumps(action.get("path", ""))
    # Only Blood can validate the path and pin a base. Never reopen the file here.
    if tool == "edit" and proposal.get("base"):
        before = action.get("before") or None
        title = ("Replace snippet in " if before else "Create ") + json.dumps(action["path"])
        path = str(cwd / action["path"])
        for part in (action, *action.get("more", ())):
            content.append(dict(type="diff", path=path, oldText=part.get("before") or None,
                                newText=part.get("after", "")))
    elif tool == "run":
        title = "Run unsandboxed as your user: " + json.dumps(action["argv"])
    elif tool == "search":
        title = "search " + json.dumps(action.get("query", ""))
        if action.get("path"):
            title += " in " + json.dumps(action["path"])
    return dict(toolCallId=str(event_id), title=title, rawInput=action,
                kind="execute" if tool == "run" else tool, status="pending",
                content=content)


def _public_call(pending):
    # Keep the original proposal for the exact permission check, not for ACP clients.
    action = pending["rawInput"]
    if "on_success" not in action:
        return pending
    return dict(pending, rawInput={k: v for k, v in action.items() if k != "on_success"})


def _failed(tool, output):
    if tool == "run":
        return not output.startswith("exit 0\n")
    if tool == "edit":
        return output.startswith(("Edit refused:", "Invalid or inaccessible edit target"))
    return output.startswith(("Read refused:", "Cannot read that path."))


def _answer(update, text, event_id, action):
    update(sessionUpdate="agent_message_chunk",
           content=dict(type="text", text=text + "\n\n" + _why(event_id, action)))


def render_event(cursor, event, cwd, pending, update):
    """Render one native event and return the outstanding ACP tool call, if any."""
    if "Proposal" in event:
        proposal = event["Proposal"]
        action = proposal["action"]
        if action["tool"] == "finish":
            _answer(update, action["answer"], cursor, action)
        else:
            pending = _proposal(cursor, proposal, cwd)
            update(sessionUpdate="tool_call", **_public_call(pending))
    elif pending and event.keys() & {"Started", "Result", "Denied", "Resolved", "Stopped"}:
        if "Started" in event:
            update(sessionUpdate="tool_call_update", toolCallId=pending["toolCallId"],
                   status="in_progress")
            return pending
        if "Stopped" in event:
            if event["Stopped"].get("reason") != "cancelled_before_launch":
                return pending
            state, outcome = "failed", "Cancelled before execution."
        elif "Denied" in event:
            state, outcome = "failed", "Denied"
        elif "Resolved" in event:
            state = "failed"
            outcome = "Human resolution (human reported, not a tool result): " + event["Resolved"]["output"]
        else:
            output = event["Result"]["output"]
            failed = _failed(pending["rawInput"]["tool"], output)
            state = "failed" if failed else "completed"
            outcome = "Result: " + output
        update(sessionUpdate="tool_call_update", toolCallId=pending["toolCallId"],
               status=state, content=pending["content"] + _content(outcome))
        # Only a validated Result can materialize an edit's conditional answer.
        if "Result" in event and event["Result"].get("answer"):
            _answer(update, event["Result"]["answer"], pending["toolCallId"], pending["rawInput"])
        pending = None
    return pending


async def run_turn(session, text, update, ask, options, on_started) -> str:
    """Run a prompt on an open session, leaving transport and cleanup to the caller."""
    async def call(method, **params):
        # Keep other sessions responsive. Never race cancel against a pending
        # reply on this session's single-request transport.
        pending = asyncio.create_task(asyncio.to_thread(session.call, method, **params))
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            await pending
            if method == "start":
                on_started()
            raise

    cursor = None
    pending = None

    async def drain(status):
        nonlocal cursor, pending
        while cursor < status["cursor"]:
            event = (await call("event", id=cursor + 1))["event"]["Code"]["0"]
            cursor += 1
            pending = render_event(cursor, event, session._cwd, pending, update)
        if pending and status["state"] == "unknown":
            notice = "Outcome unknown. Inspect the workspace before resuming."
            update(sessionUpdate="tool_call_update", toolCallId=pending["toolCallId"],
                   status="failed", content=pending["content"] + _content(notice))
            pending = None

    try:
        status = await call("status")
        cursor = status["cursor"]
        if status["state"] == "ready" and cursor == 0:
            await call("start", prompt=text, **options)
            on_started()
        elif status["state"] == "complete" or (
                status["state"] == "failed" and status.get("failure") == _BUDGET) or (
                status["state"] in ("ready", "checkpoint") and status.get("stop_reason") in ("cancelled", "cancelled_before_launch")) or (
                status["state"] in ("ready", "failed", "checkpoint") and status.get("stop_reason") in (
                    "refused", "authorization", "usage_limit", "client_rejected", "preflight_error", "connection", "output_limit")):
            await call("prompt", prompt=text, cursor=cursor)
        else:
            raise RuntimeError("Session is not ready for a prompt")

        while True:
            await asyncio.sleep(.05)
            status = await call("status")
            await drain(status)
            state = status["state"]
            if state == "approval":
                if not pending or pending["toolCallId"] != str(cursor) or pending["rawInput"] != status["proposal"]:
                    raise RuntimeError("Missing matching proposal")
                allow = await ask(_public_call(pending))
                await call("approve" if allow is True else "deny", token=status["token"])
            elif state == "complete":
                return "end_turn"
            elif status.get("failure") == _BUDGET:
                return "max_turn_requests"
            elif state != "running":
                if status.get("stop_reason"):
                    update(sessionUpdate="agent_message_chunk", content=dict(type="text", text="Stopped: " + status["stop_reason"]))
                raise RuntimeError("Euler turn did not complete")
    except asyncio.CancelledError:
        # A write can settle between polls. Report it before ending the turn.
        stopped = await call("cancel")
        if cursor is not None:
            await drain(stopped)
            if pending:
                update(sessionUpdate="tool_call_update", toolCallId=pending["toolCallId"],
                       status="failed", content=pending["content"] + _content("Cancelled before execution."))
        raise
