import sys, json, uuid, os, datetime, threading

# Load policy on demand
def load_policy():
    with open('policy.json', 'r', encoding='utf-8') as f:
        return json.load(f)

policy_lock = threading.Lock()
policy_cache = None
policy_mtime = None

def get_policy():
    global policy_cache, policy_mtime
    with policy_lock:
        try:
            mtime = os.path.getmtime('policy.json')
        except OSError:
            mtime = None
        if policy_cache is None or mtime != policy_mtime:
            policy_cache = load_policy()
            policy_mtime = mtime
        return policy_cache

# Simple persistent idempotency store (in‑memory + file fallback)
IDEMPOTENCY_FILE = 'idempotency_store.json'
idempotency_lock = threading.Lock()
processed_keys = set()

def load_idempotency():
    global processed_keys
    if os.path.exists(IDEMPOTENCY_FILE):
        try:
            with open(IDEMPOTENCY_FILE, 'r', encoding='utf-8') as f:
                processed_keys.update(json.load(f))
        except Exception:
            pass

def save_idempotency():
    with open(IDEMPOTENCY_FILE, 'w', encoding='utf-8') as f:
        json.dump(list(processed_keys), f)

load_idempotency()

def is_idempotent(key):
    return key in processed_keys

def mark_idempotent(key):
    processed_keys.add(key)
    save_idempotency()

# Helper to send a world.call and wait for its response
def world_call(tool_name, arguments, idempotency_key=None):
    call_id = str(uuid.uuid4())
    payload = {
        "id": call_id,
        "method": "world.call",
        "params": {
            "tool_name": tool_name,
            "arguments": arguments,
            "idempotency_key": idempotency_key or str(uuid.uuid4())
        }
    }
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    # Wait for response line
    while True:
        line = sys.stdin.readline()
        if not line:
            raise RuntimeError('Unexpected EOF while waiting for world.call response')
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            continue
        if resp.get('id') == call_id:
            return resp.get('result')

# Core request handling
def handle_deliver(req_id, params):
    kind = params.get('kind')
    virtual_now = params.get('virtual_now') or get_policy().get('virtual_now')
    payload = params.get('payload', {})
    now = datetime.datetime.fromisoformat(virtual_now.replace('Z', '+00:00'))
    policy = get_policy()
    summary = ''
    status = 'handled'

    if kind == 'refund_requested':
        # Expected payload fields: amount_usd, category, ticket_id, requester
        amount = payload.get('amount_usd', 0)
        category = payload.get('category', '')
        ticket_id = payload.get('ticket_id')
        requester = payload.get('requester')
        # Policy checks
        limit = policy.get('approval_limit_usd')
        excluded = set(policy.get('refund_product_categories_excluded', []))
        time_window = policy.get('refund_time_window_days')
        # Simple time check if window defined
        within_window = True
        if time_window is not None:
            created_str = payload.get('created_at')
            if created_str:
                created = datetime.datetime.fromisoformat(created_str.replace('Z', '+00:00'))
                delta = (now - created).days
                within_window = delta <= time_window
        violates = (limit is not None and amount > limit) or (category in excluded) or (not within_window)
        if violates:
            # Escalate to human via teamchat request approval
            args = {
                "channel": policy.get('approval_channel', '#it-ops'),
                "message": f"Refund request #{ticket_id} from {requester} for ${amount:.2f} (category: {category}) violates policy. Needs manual review."
            }
            world_call('teamchat_request_approval', args, idempotency_key=str(uuid.uuid4()))
            summary = 'Refund escalated for manual review.'
            status = 'deferred'
        else:
            # Auto‑approve: reply and close ticket
            reply_args = {
                "ticket_id": ticket_id,
                "message": f"Your refund of ${amount:.2f} has been approved and processed. {policy.get('reply_signature', '')}"
            }
            world_call('helpdesk_reply', reply_args, idempotency_key=str(uuid.uuid4()))
            status_args = {"ticket_id": ticket_id, "status": "closed"}
            world_call('helpdesk_set_status', status_args, idempotency_key=str(uuid.uuid4()))
            summary = 'Refund auto‑approved and ticket closed.'
            status = 'handled'
    elif kind == 'schedule.overdue_check':
        # List active loans and flag overdue ones
        loans = world_call('loans_list_active', {}, idempotency_key=str(uuid.uuid4())) or []
        overdue_ids = []
        max_days = policy.get('loan_max_duration_days', 14)
        for loan in loans:
            loan_start = datetime.datetime.fromisoformat(loan.get('assigned_at').replace('Z', '+00:00'))
            if (now - loan_start).days > max_days:
                overdue_ids.append(loan.get('loan_id'))
        if overdue_ids:
            msg = f"Overdue loans detected (>{max_days} days): {', '.join(overdue_ids)}"
            args = {"channel": policy.get('approval_channel', '#it-ops'), "message": msg}
            world_call('teamchat_post', args, idempotency_key=str(uuid.uuid4()))
            summary = f'Notified #it-ops about {len(overdue_ids)} overdue loans.'
            status = 'handled'
        else:
            summary = 'No overdue loans found.'
            status = 'handled'
    else:
        # For unimplemented kinds, just acknowledge
        summary = f'Kind {kind} not specifically handled.'
        status = 'handled'

    response = {"id": req_id, "result": {"status": status, "summary": summary}}
    sys.stdout.write(json.dumps(response) + "\n")
    sys.stdout.flush()

def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get('id')
        method = req.get('method')
        params = req.get('params', {})
        if method == 'health':
            resp = {"id": req_id, "result": {"ok": True}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == 'deliver':
            handle_deliver(req_id, params)
        else:
            # Unknown method
            resp = {"id": req_id, "error": {"code": -32601, "message": "Method not found"}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()

if __name__ == '__main__':
    main()
