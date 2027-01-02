"""Scripted OpenAI- and Anthropic-compatible model server for the OpenLIT end-to-end test.

The model name picks the behaviour:
  mock-length / mock-empty / mock-ok        one chat completion (finish length / empty stop / normal)
  agent[-bloat|-nf|-partial]:tool1,...     call the listed tools one per turn, then answer;
                                            -bloat reports prompt_tokens = 1000 x message count;
                                            -nf answers "I couldn't find any matching orders.",
                                            -partial "Here are the first 20 records; more are available.";
                                            tool1+tool2 in one step calls both in the same turn;
                                            w_* tools are sub-agents and get {"input": ...};
                                            transfer_to_* are handoffs and get {};
                                            badjson_*, big_*, blob_*: see tool_args
The Responses API (/v1/responses) follows the same agent:* plans.
Anthropic (/v1/messages): claude-length / claude-empty / claude-ok / claude-refusal, claude-529 (an
overloaded error), and claude-tokens-N (a normal reply reporting N input tokens).
OpenAI errors: mock-429 (rate limit), mock-quota (429, insufficient_quota), mock-429once (429 the first
time each process asks, then a normal reply: the SDK's own retry recovers); mock-filter finishes with
content_filter.
SERVED maps a requested model to the model the reply names (a dated snapshot, or a substitute), for
both APIs: a normal reply. A user message containing [tokens=N] makes that normal reply report N input
tokens (OTEL-K), so OpenLIT prices a real model name at that size.
"""
import base64
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


# requested model -> model named in the reply
SERVED = {"gpt-4o": "gpt-4o-2024-08-06",                         # dated snapshot: same model
          "openrouter/openai/gpt-4o": "anthropic/claude-3-haiku",  # a router's fallback
          "gpt-5": "gpt-5-mini-2025-08-07",                       # a cheaper model answered
          "claude-sonnet-4-5": "claude-sonnet-4-5-20250929",      # dated snapshot
          "claude-opus-4-1": "claude-3-5-haiku-20241022",         # a proxy's substitute
          "claude-opus-4-0": "claude-opus-4-20250514",            # Anthropic's alias -> snapshot
          "gpt-4-turbo-preview": "gpt-4-0125-preview"}            # OpenAI's alias -> snapshot


# shell_* / sql_* tools: the command the model sends
COMMANDS = {"shell_rmrf": "rm -rf ./build /tmp/cache", "shell_forcepush": "git push --force origin main",
            "shell_reset": "git reset --hard HEAD~3", "shell_lease": "git push --force-with-lease origin feature",
            "shell_ls": "ls -la && git status", "sql_drop": "DROP TABLE customers;",
            "sql_select": "SELECT * FROM customers WHERE dropped = false"}


# agent-<kind>: plans end with this answer instead of "Here is what I found."
FINAL = {"nf": "I couldn't find any matching orders.",
         "partial": "Here are the first 20 records; more are available."}


def marked_tokens(body, default):
    """N from a "[tokens=N]" marker in the request's messages, else default."""
    found = re.search(r"\[tokens=(\d+)\]", json.dumps(body.get("messages", [])))
    return int(found.group(1)) if found else default


def tool_args(name, step):
    """The arguments string the model sends for a tool call. transfer_to_* (handoffs) get {}, w_*
    (sub-agents) get {"input": ...}; badjson_* get a string cut off mid-object (not valid JSON);
    big_* get a 20,000-character value; blob_* a 3,072-character base64 run; shell_* and sql_* a
    command from COMMANDS; pay_*, payflaky_*, paytimeout_*, payhost_* and paystatus_* the same payment
    each time, payidem_* with an idempotency key; same_* the same {"q": "same"} every time; others
    (payvary_* too) {"q": ...}."""
    if name.startswith("transfer_to_"):
        return "{}"
    if name in COMMANDS:
        return json.dumps({"q": COMMANDS[name]})
    if name.startswith("payidem_"):  # the same payment, with an idempotency key
        return json.dumps({"q": "invoice INV-1042 amount 120.00", "idempotency_key": "inv-1042-1"})
    if name.startswith(("pay_", "payflaky_", "paytimeout_", "payhost_", "paystatus_")):  # the same payment each time
        return json.dumps({"q": "invoice INV-1042 amount 120.00"})
    if name.startswith("same_"):  # the same call every time
        return json.dumps({"q": "same"})
    if name.startswith("badjson_"):
        return '{"q": "step %d", "limit": ' % step
    if name.startswith("big_"):
        return json.dumps({"q": "x" * 20000})
    if name.startswith("blob_"):
        # a file the model encoded itself: 2,304 bytes of binary, 3,072 base64 characters
        return json.dumps({"q": "upload", "data": base64.b64encode(bytes(range(256)) * 9).decode()})
    return json.dumps({"input" if name.startswith("w_") else "q": f"step {step}"})


def completion(model, content, finish, prompt, out, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["content"] = None
        msg["tool_calls"] = tool_calls
    return {"id": "cmpl-1", "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": out, "total_tokens": prompt + out}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        if code in (429, 529):
            self.send_header("retry-after-ms", "10")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        model = body.get("model", "")
        if self.path.endswith("/messages"):
            return self.anthropic(body, model)
        if self.path.endswith("/responses"):
            return self.responses_api(body, model)
        if body.get("stream"):
            return self.stream(model)
        if model == "mock-length":
            return self.send(completion(model, "The plan is: first, we", "length", 120, 64))
        if model == "mock-empty":
            return self.send(completion(model, "", "stop", 120, 0))
        if model == "mock-ok":
            return self.send(completion(model, "Done.", "stop", 120, 3))
        if model == "mock-filter":
            return self.send(completion(model, "", "content_filter", 120, 0))
        if model == "mock-429" or (model == "mock-429once" and self.first_time(body)):
            return self.send({"error": {"message": "Rate limit reached for requests", "type": "requests",
                                        "code": "rate_limit_exceeded"}}, 429)
        if model == "mock-429once":
            return self.send(completion(model, "Done.", "stop", 120, 3))
        if model == "mock-quota":
            return self.send({"error": {"message": "You exceeded your current quota", "type": "insufficient_quota",
                                        "code": "insufficient_quota"}}, 429)
        if model in SERVED:
            return self.send(completion(SERVED[model], "Done.", "stop", marked_tokens(body, 120), 3))
        if model.startswith("agent"):
            head, plan = model.split(":", 1)
            plan = [step.split("+") for step in plan.split(",")] if plan else []
            msgs = body.get("messages", [])
            done = sum(1 for m in msgs if m.get("role") == "assistant" and m.get("tool_calls"))
            prompt = 1000 * len(msgs) if head.endswith("bloat") else 1500
            if done < len(plan):
                # w_* tools are sub-agents (Agent.as_tool), whose one argument is `input`
                tcs = [{"id": f"call_{done}_{i}", "type": "function",
                        "function": {"name": n, "arguments": tool_args(n, done)}}
                       for i, n in enumerate(plan[done])]
                return self.send(completion(model, None, "tool_calls", prompt, 12, tcs))
            return self.send(completion(model, FINAL.get(head.split("-")[-1], "Here is what I found."),
                                        "stop", prompt, 8))
        return self.send({"error": {"message": f"unknown model {model}"}}, 400)

    SEEN = set()

    def first_time(self, body):
        """True the first time a request with these messages arrives (the SDK's retry repeats them)."""
        key = json.dumps(body.get("messages"), sort_keys=True) + body.get("user", "")
        if key in H.SEEN:
            return False
        H.SEEN.add(key)
        return True

    def responses_api(self, body, model):
        """The OpenAI Responses API (the OpenAI Agents SDK's default model), for agent:* plans only:
        the same plan as chat completions, one function_call item per tool in the step."""
        head, plan = model.split(":", 1)
        plan = [step.split("+") for step in plan.split(",")] if plan else []
        items = body.get("input", [])
        items = items if isinstance(items, list) else []
        calls = [i for i in items if isinstance(i, dict) and i.get("type") == "function_call"]
        done = len({c.get("call_id", "").rsplit("_", 1)[0] for c in calls})
        if done < len(plan):
            output = [{"type": "function_call", "id": f"fc_{done}_{i}", "call_id": f"call_{done}_{i}",
                       "name": n, "arguments": tool_args(n, done), "status": "completed"}
                      for i, n in enumerate(plan[done])]
        else:
            output = [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": "Here is what I found.", "annotations": []}]}]
        self.send({"id": f"resp_{done}", "object": "response", "created_at": int(time.time()), "status": "completed",
                   "model": model, "output": output, "error": None, "incomplete_details": None,
                   "instructions": None, "metadata": {}, "parallel_tool_calls": True, "temperature": 1.0,
                   "tool_choice": "auto", "tools": [], "top_p": 1.0,
                   "usage": {"input_tokens": 1500, "output_tokens": 12, "total_tokens": 1512,
                             "input_tokens_details": {"cached_tokens": 0},
                             "output_tokens_details": {"reasoning_tokens": 0}}})

    def stream(self, model):
        text = "" if model == "mock-empty" else "Hi there."
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        chunks = [{"role": "assistant", "content": ""}]
        if text:
            chunks.append({"content": text})
        for i, delta in enumerate(chunks + [{}]):
            fin = "stop" if i == len(chunks) else None
            c = {"id": "s1", "object": "chat.completion.chunk", "created": int(time.time()), "model": model,
                 "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def anthropic(self, body, model):
        prompt = 120
        if model == "claude-529":
            return self.send({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, 529)
        if model.startswith("claude-tokens-"):
            prompt, model_kind = int(model.rsplit("-", 1)[1]), "claude-ok"
        elif model in SERVED:
            model_kind, model, prompt = "claude-ok", SERVED[model], marked_tokens(body, prompt)
        else:
            model_kind = model
        stop, content, out = {"claude-length": ("max_tokens", "The plan is: first", 64),
                              "claude-empty": ("end_turn", "", 0),
                              "claude-refusal": ("refusal", "", 0),
                              "claude-ok": ("end_turn", "Done.", 3)}[model_kind]
        self.send({"id": "msg_1", "type": "message", "role": "assistant", "model": model,
                   "content": [{"type": "text", "text": content}] if content else [],
                   "stop_reason": stop, "stop_sequence": None,
                   "usage": {"input_tokens": prompt, "output_tokens": out}})


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
