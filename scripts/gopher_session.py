"""Send a list of Gopher requests one by one, approving allowlisted prompts when the policy allows it.

Usage: python scripts/gopher_session.py <requests.json> <out.json>
requests.json: [{"mode": "question"|"action", "message": "..."}, ...]. Stops at the first unknown or refusal
of the approve step. Replies are untrusted: verify project changes with fl_state afterwards.
"""
import json, sys
from fl_studio import tools

KEEP = ("ok", "code", "message", "status", "request_id", "answer_lines", "approval_texts", "approval_buttons",
        "enabled_buttons", "same_name_elements", "button", "latch_id", "completion_basis")

def brief(result):
    return {key: result.get(key) for key in KEEP if result.get(key) not in (None, [], "")}

def run_one(item):
    request = {"action": "ask", "mode": item["mode"], "message": item["message"], "timeout_s": 30}
    if item["mode"] == "action":
        request["confirm_user_requested_change"] = True
    steps = [("ask", tools.gopher_ask(request))]
    for _ in range(3):  # at most three prompts per request
        last = steps[-1][1]
        if last.get("status") == "pending":
            steps.append(("reply", tools.gopher_ask({"action": "reply", "wait_s": 30})))
            continue
        if last.get("status") != "awaiting_approval":
            break
        texts = last.get("approval_texts") or []
        steps.append(("approve", tools.gopher_ask({"action": "approve", "request_id": steps[0][1].get("request_id"),
                                                    "expected_prompt": texts[0] if texts else ""})))
        if not steps[-1][1].get("ok"):
            break
    return [{"step": name, **brief(result)} for name, result in steps]

def main():
    items = json.load(open(sys.argv[1], encoding="utf-8"))
    log = []
    for item in items:
        steps = run_one(item)
        log.append({"request": item, "steps": steps})
        final = steps[-1]
        print(item["mode"], "|", item["message"][:70], "->", final.get("status"), final.get("code") or "",
              "| approvals:", sum(1 for s in steps if s["step"] == "approve"))
        for line in (final.get("answer_lines") or [])[:6]:
            print("    ", line[:230])
        json.dump(log, open(sys.argv[2], "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        if final.get("status") in ("unknown", "awaiting_approval") or final.get("latch_id"):
            print("STOP: unresolved state"); return 2
    return 0

sys.exit(main())
