"""Scripted OpenAI- and Anthropic-compatible model server for the OpenLIT end-to-end test.

The model name picks the behaviour:
  mock-length / mock-empty / mock-ok        one chat completion (finish length / empty stop / normal)
  agent[-bloat]:tool1,tool2,...             call the listed tools one per turn, then answer;
                                            -bloat reports prompt_tokens = 1000 x message count;
                                            tool1+tool2 in one step calls both in the same turn;
                                            w_* tools are sub-agents and get {"input": ...};
                                            transfer_to_* are handoffs and get {}
Anthropic (/v1/messages): claude-length / claude-empty / claude-ok, and claude-tokens-N (a normal
reply reporting N input tokens).
SERVED maps a requested model to the model the reply names (a dated snapshot, or a substitute), for
both APIs: a normal reply.
"""
import json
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
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        model = body.get("model", "")
        if self.path.endswith("/messages"):
            return self.anthropic(body, model)
        if body.get("stream"):
            return self.stream(model)
        if model == "mock-length":
            return self.send(completion(model, "The plan is: first, we", "length", 120, 64))
        if model == "mock-empty":
            return self.send(completion(model, "", "stop", 120, 0))
        if model == "mock-ok":
            return self.send(completion(model, "Done.", "stop", 120, 3))
        if model in SERVED:
            return self.send(completion(SERVED[model], "Done.", "stop", 120, 3))
        if model.startswith("agent"):
            head, plan = model.split(":", 1)
            plan = [step.split("+") for step in plan.split(",")] if plan else []
            msgs = body.get("messages", [])
            done = sum(1 for m in msgs if m.get("role") == "assistant" and m.get("tool_calls"))
            prompt = 1000 * len(msgs) if head.endswith("bloat") else 1500
            if done < len(plan):
                # w_* tools are sub-agents (Agent.as_tool), whose one argument is `input`
                tcs = [{"id": f"call_{done}_{i}", "type": "function",
                        "function": {"name": n, "arguments": json.dumps(
                            {} if n.startswith("transfer_to_") else
                            {"input" if n.startswith("w_") else "q": f"step {done}"})}}
                       for i, n in enumerate(plan[done])]
                return self.send(completion(model, None, "tool_calls", prompt, 12, tcs))
            return self.send(completion(model, "Here is what I found.", "stop", prompt, 8))
        return self.send({"error": {"message": f"unknown model {model}"}}, 400)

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
        if model.startswith("claude-tokens-"):
            prompt, model_kind = int(model.rsplit("-", 1)[1]), "claude-ok"
        elif model in SERVED:
            model_kind, model = "claude-ok", SERVED[model]
        else:
            model_kind = model
        stop, content, out = {"claude-length": ("max_tokens", "The plan is: first", 64),
                              "claude-empty": ("end_turn", "", 0),
                              "claude-ok": ("end_turn", "Done.", 3)}[model_kind]
        self.send({"id": "msg_1", "type": "message", "role": "assistant", "model": model,
                   "content": [{"type": "text", "text": content}] if content else [],
                   "stop_reason": stop, "stop_sequence": None,
                   "usage": {"input_tokens": prompt, "output_tokens": out}})


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
