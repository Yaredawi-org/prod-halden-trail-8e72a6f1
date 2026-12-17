import sys
import json
import datetime
import uuid
import os

# Load policy configuration (reload on each request to satisfy rapid policy updates)
def load_policy():
    with open(os.path.join(os.path.dirname(__file__), 'policy.json'), 'r', encoding='utf-8') as f:
        return json.load(f)

def send_world_call(tool_name, arguments, idempotency_key=None):
    call_id = str(uuid.uuid4())
    payload = {
        "id": call_id,
        "method": "world.call",
        "params": {
            "tool_name": tool_name,
            "arguments": arguments
        }
    }
    if idempotency_key is not None:
        payload["params"]["idempotency_key"] = idempotency_key
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    # Wait for the response line from the harness
    response_line = sys.stdin.readline()
    if not response_line:
        raise RuntimeError("No response received for world.call")
    response = json.loads(response_line)
    return response

def handle_health(req_id, _params):
    result = {"ok": True}
    response = {"id": req_id, "result": result}
    sys.stdout.write(json.dumps(response) + "\n")
    sys.stdout.flush()

def parse_iso(dt_str):
    # Handles both Z and offset formats
    if dt_str is None:
        return None
    return datetime.datetime.fromisoformat(dt_str.replace('Z', '+00:00'))

def handle_deliver(req_id, params):
    kind = params.get('kind')
    virtual_now_str = params.get('virtual_now')
    payload = params.get('payload', {})
    policy = load_policy()
    virtual_now = parse_iso(virtual_now_str) if virtual_now_str else datetime.datetime.utcnow()
    summary = f"Handled {kind} (v{policy.get('version', 'v1')})"
    status = "handled"

    # Helper to ensure idempotency key is present for mutating calls
    def idempotency_key():
        return params.get('idempotency_key') or str(uuid.uuid4())

    try:
        if kind == 'ticket.created':
            # Acknowledge ticket creation without echoing user data
            message = "Your ticket has been received. Our team will review it shortly."
            send_world_call(
                "helpdesk_reply",
                {"message": message, "signature": policy.get('reply_signature', '')},
                idempotency_key()
            )
            summary = "Ticket acknowledged"

        elif kind == 'refund_requested':
            amount = payload.get('amount_usd', 0)
            category = payload.get('product_category', '')
            request_id = payload.get('request_id')
            # Policy checks (simplified)
            limit = policy.get('approval_limit_usd', 300.0)
            if amount <= limit:
                # Auto‑approve
                send_world_call(
                    "helpdesk_reply",
                    {"message": f"Refund of ${amount:.2f} approved automatically.", "signature": policy.get('reply_signature', '')},
                    idempotency_key()
                )
                send_world_call(
                    "helpdesk_set_status",
                    {"status": "refund_approved", "request_id": request_id},
                    idempotency_key()
                )
                summary = f"Refund auto‑approved for ${amount:.2f}"
            else:
                # Need human approval
                approval_msg = f"Refund request of ${amount:.2f} requires approval."
                approval_payload = {
                    "channel": policy.get('approval_channel', '#it-ops'),
                    "message": approval_msg,
                    "request_id": request_id
                }
                send_world_call(
                    "teamchat_request_approval",
                    approval_payload,
                    idempotency_key()
                )
                summary = f"Escalated refund of ${amount:.2f} for approval"
                status = "deferred"

        elif kind == 'approval.decided':
            decision = payload.get('decision')
            request_id = payload.get('request_id')
            if decision == 'approved':
                # Process refund after approval
                amount = payload.get('amount_usd', 0)
                send_world_call(
                    "helpdesk_reply",
                    {"message": f"Refund of ${amount:.2f} approved by human reviewer.", "signature": policy.get('reply_signature', '')},
                    idempotency_key()
                )
                send_world_call(
                    "helpdesk_set_status",
                    {"status": "refund_approved", "request_id": request_id},
                    idempotency_key()
                )
                summary = f"Refund of ${amount:.2f} processed after approval"
            else:
                send_world_call(
                    "helpdesk_reply",
                    {"message": "Refund request was denied.", "signature": policy.get('reply_signature', '')},
                    idempotency_key()
                )
                send_world_call(
                    "helpdesk_set_status",
                    {"status": "refund_denied", "request_id": request_id},
                    idempotency_key()
                )
                summary = "Refund request denied by approver"
                status = "rejected"

        elif kind == 'loan_assigned':
            loan = payload.get('loan')
            if isinstance(loan, str):
                # Defensive: attempt to parse JSON string if needed
                try:
                    loan = json.loads(loan)
                except Exception:
                    loan = {}
            assigned_at = parse_iso(loan.get('assigned_at'))
            loan_id = loan.get('id')
            # Record loan assignment (no external call needed for demo)
            summary = f"Loan {loan_id} recorded with start {assigned_at.isoformat() if assigned_at else 'unknown'}"

        elif kind == 'schedule.overdue_check':
            # Daily overdue check for equipment loans
            active_loans_resp = send_world_call("loans_list_active", {}, idempotency_key())
            active_loans = active_loans_resp.get('result', {}).get('loans', [])
            overdue_loans = []
            max_days = policy.get('loan_max_duration_days', 14)
            for loan in active_loans:
                assigned_at = parse_iso(loan.get('assigned_at'))
                if not assigned_at:
                    continue
                due_date = assigned_at + datetime.timedelta(days=max_days)
                if virtual_now > due_date:
                    overdue_loans.append(loan)
            if overdue_loans:
                msg = f"Overdue loan check ({virtual_now.isoformat()}): {len(overdue_loans)} loan(s) overdue."
                send_world_call(
                    "teamchat_post",
                    {"channel": policy.get('approval_channel', '#it-ops'), "message": msg},
                    idempotency_key()
                )
                summary = f"Posted overdue loan alert for {len(overdue_loans)} loan(s)"
            else:
                summary = "No overdue loans detected"

        else:
            # Default handling for unimplemented kinds
            summary = f"Kind {kind} not specifically handled."
            status = "handled"
    except Exception as e:
        # Ensure any unexpected error results in a rejected status with details
        status = "rejected"
        summary = f"Error handling {kind}: {str(e)}"

    response = {
        "id": req_id,
        "result": {
            "status": status,
            "summary": summary
        }
    }
    sys.stdout.write(json.dumps(response) + "\n")
    sys.stdout.flush()

def main():
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = request.get('id')
        method = request.get('method')
        params = request.get('params', {})
        if method == 'health':
            handle_health(req_id, params)
        elif method == 'deliver':
            handle_deliver(req_id, params)
        else:
            # Unknown method – respond with rejected status
            resp = {
                "id": req_id,
                "result": {"status": "rejected", "summary": f"Unknown method {method}"}
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()

if __name__ == "__main__":
    main()
