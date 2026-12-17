# Halden Trail Refund & Loan Bot

This repository implements a **stdio JSON‑RPC** bot that:

* Enforces the refund policy (amount limits, category exclusions, time windows).
* Automatically escalates policy‑violating refunds to the `#it-ops` channel.
* Auto‑approves compliant refunds and closes the ticket.
* Runs a daily overdue‑check for equipment loans and notifies the ops channel.
* Uses **idempotent** `world.call` messages for all mutating service interactions.
* Reloads the `policy.json` file on‑the‑fly, so policy changes take effect without redeployment.

## Protocol
The bot reads newline‑delimited JSON‑RPC requests from **stdin** and writes responses to **stdout**.

* `health` – returns `{ "ok": true }`.
* `deliver` – processes events such as `refund_requested` and `schedule.overdue_check`.

## Running
```bash
python main.py
```
The bot will wait for JSON‑RPC lines on stdin.

## Extending
Add new event kinds in `handle_deliver` and emit appropriate `world.call` messages. The policy can be edited directly in `policy.json`; the bot picks up changes automatically.
