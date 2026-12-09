import json
import tempfile
import unittest
from pathlib import Path

from code2livedeck.agent import run
from code2livedeck.client import APIError


class Runtime:
    def __init__(self, directory):
        self.ws = Path(directory)
        self.images = 0
        self.audit = []
        self.calls = []

    def dispatch(self, name, arguments):
        self.calls.append((name, arguments))
        self.audit.append({"event": "tool_executed"})
        return "result"


def tool_call(identifier, name="write_file", arguments=None):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments or {"path": "deck.html", "content": "hello"})}}


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Runtime(self.temp.name)
        self.case = {"pair_id": "demo", "prompt": "原始 request\r\n", "target_pages": None}

    def test_tool_round_preserves_prompt_and_records_results(self):
        seen = []

        def complete(messages, tools):
            seen.append(json.loads(json.dumps(messages)))
            return {"tool_calls": [tool_call("one")]} if len(seen) == 1 else {"content": "Done"}

        report = run(self.case, "system", [], self.runtime, complete)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["rounds"], 2)
        self.assertEqual(seen[1][1]["content"], self.case["prompt"])
        self.assertEqual(seen[1][-1], {"role": "tool", "tool_call_id": "one", "content": "result"})

    def test_resume_executes_only_pending_tool_calls(self):
        trace = self.runtime.ws / "_trace"
        trace.mkdir()
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": self.case["prompt"]},
            {"role": "assistant", "tool_calls": [tool_call("done"), tool_call("pending")]},
            {"role": "tool", "tool_call_id": "done", "content": "result"},
        ]
        (trace / "messages.json").write_text(json.dumps(messages))
        (trace / "agent_audit.json").write_text(json.dumps({"status": "running", "events": [], "api_calls": [{"usage": {"prompt_tokens": 10}}], "generated_images": 2}))

        def complete(messages, tools):
            self.assertEqual(messages[-1]["tool_call_id"], "pending")
            return {"content": "Done"}

        report = run(self.case, "system", [], self.runtime, complete, resume=True)
        self.assertEqual(len(self.runtime.calls), 1)
        self.assertEqual(report["generated_images"], 2)
        self.assertEqual(report["api_calls"][0]["usage"]["prompt_tokens"], 10)

    def test_completed_resume_does_not_call_model_again(self):
        original = run(self.case, "system", [], self.runtime, lambda *_: {"content": "Done"})

        def unexpected(*_):
            self.fail("completed tasks must not call the model again")

        self.assertEqual(run(self.case, "system", [], self.runtime, unexpected, resume=True), original)

    def test_resume_rejects_changed_prompt(self):
        run(self.case, "system", [], self.runtime, lambda *_: {"content": "Done"})
        with self.assertRaisesRegex(ValueError, "different"):
            run({**self.case, "prompt": "changed"}, "system", [], self.runtime, lambda *_: None, resume=True)

    def test_api_failure_is_saved_with_typed_status(self):
        def complete(*_):
            raise APIError("Authentication failed", category="auth_error", retryable=False)

        with self.assertRaises(APIError):
            run(self.case, "system", [], self.runtime, complete)
        report = json.loads((self.runtime.ws / "_trace/agent_audit.json").read_text())
        self.assertEqual(report["status"], "auth_failed")

    def test_output_limit_is_not_success(self):
        report = run(self.case, "system", [], self.runtime, lambda *_: {"content": "partial", "_finish_reason": "length"})
        self.assertEqual(report["status"], "output_limit")

    def test_invalid_tool_json_returns_feedback(self):
        call = tool_call("bad")
        call["function"]["arguments"] = "{"
        responses = iter([{"tool_calls": [call]}, {"content": "Done"}])
        run(self.case, "system", [], self.runtime, lambda *_: next(responses))
        messages = json.loads((self.runtime.ws / "_trace/messages.json").read_text())
        self.assertEqual(messages[3]["content"], "tool error: invalid JSON arguments")
        self.assertEqual(self.runtime.calls, [])


if __name__ == "__main__":
    unittest.main()
