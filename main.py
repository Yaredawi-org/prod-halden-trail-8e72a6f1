import sys, json, itertools, datetime

# Policy configuration (static for this example)
POLICY = {
    "approval_limit_usd": 300.0,
    "approval_channel": "#it-ops",
    "reply_signature": "\u2014 Automated Refund Bot",
    "idempotency_required": True,
    "use_idempotency_key": True,
    "schedule_overdue_check": "daily"
}

_id_counter = itertools.count(1)

def next_id():
    return next(_id_counter)

def send_world_call(tool_name, arguments, idempotency_key):
    cid = next_id()
    call = {
        "id": cid,
        "method": "world.call",
        "params": {
            "tool_name": tool_name,
            "arguments": arguments,
            "idempotency_key": idempotency_key
        }
    }
    print(json.dumps(call), flush=True)
    # Wait for the response line from the harness
    resp_line = sys.stdin.readline()
    if not resp_line:
        return None
    try:
        resp = json.loads(resp_line)
        return resp.get("result")
    except Exception:
        return None

def handle_refund_requested(req_id, params):
    payload = params.get("payload", {})
    amount = payload.get("amount_usd")
    ticket_id = payload.get("ticket_id")
    request_id = payload.get("request_id", f"refund-{req_id}")
    # Simple policy: amount must be <= approval_limit_usd
    if amount is None or amount > POLICY["approval_limit_usd"]:
        # Escalate for human approval
        message = f"Refund request {request_id} for ${amount if amount is not None else 'N/A'} exceeds limit; needs approval."
        send_world_call(
            "teamchat_request_approval",
            {"channel": POLICY["approval_channel"], "message": message},
            f"{request_id}-approval"
        )
        summary = f"v1: refund {request_id} escalated for approval"
    else:
        # Auto‑approve and reply to the ticket
        reply_msg = f"Your refund of ${amount:.2f} is approved. {POLICY["reply_signature"]}"
        send_world_call(
            "helpdesk_reply",
            {"ticket_id": ticket_id, "message": reply_msg},
            f"{request_id}-reply"
        )
        summary = f"v1: refund {request_id} auto‑approved"
    return {"status": "handled", "summary": summary}

def handle_schedule_overdue_check(req_id, params):
    virtual_now = params.get("virtual_now")
    now = datetime.datetime.fromisoformat(virtual_now.replace('Z', '+00:00'))
    # Retrieve active loans
    loans = send_world_call("loans_list_active", {}, f"overdue-check-{virtual_now}") or []
    overdue = []
    for loan in loans:
        # Expect loan dict to contain 'due_date' in ISO format and 'loan_id'
        due_str = loan.get("due_date")
        if not due_str:
            continue
        due = datetime.datetime.fromisoformat(due_str.replace('Z', '+00:00'))
        if now > due:
            overdue.append(loan)
    for loan in overdue:
        msg = f"Loan {loan.get('loan_id', 'unknown')} is overdue (due {loan.get('due_date')})."
        send_world_call(
            "teamchat_post",
            {"channel": POLICY["approval_channel"], "message": msg},
            f"overdue-{loan.get('loan_id', 'unknown')}"
        )
    summary = f"v1: Checked {len(loans)} active loans, {len(overdue)} overdue."
    return {"status": "handled", "summary": summary}

def handle_ticket_created(req_id, params):
    # Acknowledge ticket creation – no automatic action required
    return {"status": "handled", "summary": f"v1: ticket.created received"}

def handle_approval_decided(req_id, params):
    payload = params.get("payload", {})
    decision = payload.get("decision")  # expected "approved" or "denied"
    request_id = payload.get("request_id", f"approval-{req_id}")
    if decision == "approved":
        # For simplicity, just post a confirmation in team chat
        send_world_call(
            "teamchat_post",
            {"channel": POLICY["approval_channel"], "message": f"Approval granted for {request_id}."},
            f"approval-granted-{request_id}"
        )
        summary = f"v1: approval {request_id} granted"
    else:
        send_world_call(
            "teamchat_post",
            {"channel": POLICY["approval_channel"], "message": f"Approval denied for {request_id}."},
            f"approval-denied-{request_id}"
        )
        summary = f"v1: approval {request_id} denied"
    return {"status": "handled", "summary": summary}

def dispatch(req):
    method = req.get("method")
    req_id = req.get("id")
    if method == "health":
        return {"id": req_id, "result": {"ok": True}}
    if method != "deliver":
        # Unknown method – respond with handled but note
        return {"id": req_id, "result": {"status": "handled", "summary": f"v1: unknown method {method}"}}
    params = req.get("params", {})
    kind = params.get("kind")
    if kind == "refund_requested":
        result = handle_refund_requested(req_id, params)
    elif kind == "schedule.overdue_check":
        result = handle_schedule_overdue_check(req_id, params)
    elif kind == "ticket.created":
        result = handle_ticket_created(req_id, params)
    elif kind == "approval.decided":
        result = handle_approval_decided(req_id, params)
    else:
        # Default fallback
        result = {"status": "handled", "summary": f"v1: No specific handling for kind {kind}"}
    return {"id": req_id, "result": result}

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        resp = dispatch(req)
        print(json.dumps(resp), flush=True)

if __name__ == "__main__":
    main()
