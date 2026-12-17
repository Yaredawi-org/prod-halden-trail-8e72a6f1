import sys, json, os

# Global state
_policy = None
_policy_mtime = None
_idempotency_keys = set()
_call_counter = 0

def load_policy():
    with open('policy.json', 'r', encoding='utf-8') as f:
        return json.load(f)

def reload_policy_if_needed():
    global _policy, _policy_mtime
    try:
        mtime = os.path.getmtime('policy.json')
        if _policy is None or mtime != _policy_mtime:
            _policy = load_policy()
            _policy_mtime = mtime
    except Exception:
        # If the file cannot be read, keep the existing policy.
        pass

def next_call_id():
    global _call_counter
    _call_counter += 1
    return f"call-{_call_counter}"

def send_world_call(tool_name, arguments, idempotency_key):
    """Emit a world.call request and wait for its response.

    The caller must ensure that `idempotency_key` is unique for each logical mutation.
    """
    cid = next_call_id()
    request = {
        "id": cid,
        "method": "world.call",
        "params": {
            "tool_name": tool_name,
            "arguments": arguments,
            "idempotency_key": idempotency_key
        }
    }
    print(json.dumps(request), flush=True)
    # Wait for the matching response line.
    while True:
        line = sys.stdin.readline()
        if not line:
            raise EOFError("Unexpected EOF while waiting for world.call response")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            continue
        if resp.get("id") == cid:
            return resp

def handle_refund_requested(req):
    reload_policy_if_needed()
    payload = req["params"]["payload"]
    amount = payload.get("amount_usd", 0)
    category = payload.get("product_category", "")
    ticket_id = payload.get("ticket_id")
    # 1. Category exclusion
    excluded = _policy.get("refund_product_categories_excluded", [])
    if excluded and category in excluded:
        args = {
            "channel": _policy["escalation_channels"][0],
            "message": f"Refund request for category '{category}' must be reviewed manually."
        }
        send_world_call("teamchat_request_approval", args, idempotency_key=req["id"])
        return {"status": "deferred", "summary": "Escalated due to excluded product category"}
    # 2. Amount limit
    limit = _policy.get("approval_limit_usd")
    if limit is not None and amount > limit:
        args = {
            "channel": _policy["approval_channel"],
            "message": f"Refund of ${amount:.2f} exceeds the automatic approval limit (${limit:.2f})."
        }
        send_world_call("teamchat_request_approval", args, idempotency_key=req["id"])
        return {"status": "deferred", "summary": "Escalated due to amount over limit"}
    # 3. Auto‑approve
    reply_msg = f"Refund of ${amount:.2f} approved. {_policy.get('reply_signature', '')}"
    send_world_call("helpdesk_reply", {"ticket_id": ticket_id, "message": reply_msg}, idempotency_key=req["id"])
    send_world_call("helpdesk_set_status", {"ticket_id": ticket_id, "status": "refunded"}, idempotency_key=req["id"])
    return {"status": "handled", "summary": "Refund auto‑approved"}

def handle_loan_assigned(req):
    reload_policy_if_needed()
    payload = req["params"]["payload"]
    asset_id = payload.get("asset_id")
    user_id = payload.get("user_id")
    # Ensure idempotency
    idem_key = req["id"]
    if idem_key in _idempotency_keys:
        return {"status": "handled", "summary": "Duplicate loan assignment ignored"}
    _idempotency_keys.add(idem_key)
    args = {"asset_id": asset_id, "user_id": user_id, "duration_days": _policy.get("loan_max_duration_days", 14)}
    send_world_call("assets_assign_loan", args, idempotency_key=idem_key)
    return {"status": "handled", "summary": "Loan assigned"}

def handle_schedule_overdue_check(req):
    reload_policy_if_needed()
    # Retrieve active loans
    resp = send_world_call("loans_list_active", {}, idempotency_key=req["id"])
    loans = resp.get("result", {}).get("loans", [])
    overdue_msgs = []
    max_days = _policy.get("loan_max_duration_days", 14)
    for loan in loans:
        due_str = loan.get("due_date")  # ISO8601 string
        if not due_str:
            continue
        try:
            from datetime import datetime, timezone
            due = datetime.fromisoformat(due_str.replace('Z', '+00:00'))
            now = datetime.fromisoformat(req["params"]["virtual_now"].replace('Z', '+00:00'))
        except Exception:
            continue
        overdue_days = (now - due).days
        if overdue_days > 0:
            msg = f"Loan {loan.get('loan_id')} for asset {loan.get('asset_id')} is overdue by {overdue_days} day(s)."
            overdue_msgs.append(msg)
            args = {"channel": _policy["approval_channel"], "message": msg}
            send_world_call("teamchat_post", args, idempotency_key=f"overdue-{loan.get('loan_id')}")
    summary = f"Checked {len(loans)} active loans, {len(overdue_msgs)} overdue."
    return {"status": "handled", "summary": summary}

def dispatch(req):
    method = req.get("method")
    if method == "health":
        return {"id": req["id"], "result": {"ok": True}}
    if method != "deliver":
        return {"id": req["id"], "result": {"status": "rejected", "summary": f"Unsupported method {method}"}}
    kind = req["params"].get("kind")
    if kind == "refund_requested":
        result = handle_refund_requested(req)
    elif kind == "loan_assigned":
        result = handle_loan_assigned(req)
    elif kind == "schedule.overdue_check":
        result = handle_schedule_overdue_check(req)
    else:
        result = {"status": "handled", "summary": f"No specific handling for kind {kind}"}
    return {"id": req["id"], "result": result}

def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = dispatch(req)
        print(json.dumps(resp), flush=True)

if __name__ == "__main__":
    main()
