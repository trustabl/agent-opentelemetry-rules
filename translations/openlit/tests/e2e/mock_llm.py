"""Scripted OpenAI- and Anthropic-compatible model server for the OpenLIT end-to-end test.

The model name picks the behaviour:
  mock-length / mock-empty / mock-ok        one chat completion (finish length / empty stop / normal)
  agent[-bloat]:tool1,tool2,...             call the listed tools one per turn, then answer;
                                            -bloat reports prompt_tokens = 1000 x message count
Anthropic (/v1/messages): claude-length / claude-empty / claude-ok.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def completion(model, content, finish, prompt, out, tool_call=None):
    msg = {"role": "assistant", "content": content}
    if tool_call:
        msg["content"] = None
        msg["tool_calls"] = [tool_call]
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
        if model.startswith("agent"):
            head, plan = model.split(":", 1)
            plan = plan.split(",") if plan else []
            msgs = body.get("messages", [])
            done = sum(1 for m in msgs if m.get("role") == "tool")
            prompt = 1000 * len(msgs) if head.endswith("bloat") else 1500
            if done < len(plan):
                tc = {"id": f"call_{done}", "type": "function",
                      "function": {"name": plan[done], "arguments": json.dumps({"q": f"step {done}"})}}
                return self.send(completion(model, None, "tool_calls", prompt, 12, tc))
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
        stop, content, out = {"claude-length": ("max_tokens", "The plan is: first", 64),
                              "claude-empty": ("end_turn", "", 0),
                              "claude-ok": ("end_turn", "Done.", 3)}[model]
        self.send({"id": "msg_1", "type": "message", "role": "assistant", "model": model,
                   "content": [{"type": "text", "text": content}] if content else [],
                   "stop_reason": stop, "stop_sequence": None,
                   "usage": {"input_tokens": 120, "output_tokens": out}})


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
