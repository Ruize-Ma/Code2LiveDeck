import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from code2livedeck.client import APIError, Client, StreamIncompleteError, _parse_openai_sse, openai_messages, request_json


def sse(*objects):
    return "".join("data: " + (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)) + "\n\n" for obj in objects).encode()


def completion(content="Done", prompt_tokens=10):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}], "usage": {"prompt_tokens": prompt_tokens}}


class ClientTests(unittest.TestCase):
    def transport(self, handler):
        original = httpx.Client
        mock = patch("code2livedeck.client.httpx.Client", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
        mock.start()
        self.addCleanup(mock.stop)

    def test_sse_reassembles_unicode_text_and_tool_arguments(self):
        response = httpx.Response(200, content=sse(
            {"choices": [{"delta": {"content": "中文\u2028段落"}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "write_file", "arguments": '{"path":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"deck.html"}'}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 20}}, "[DONE]",
        ))
        data = _parse_openai_sse(response)
        message = data["choices"][0]["message"]
        self.assertEqual(message["content"], "中文\u2028段落")
        self.assertEqual(json.loads(message["tool_calls"][0]["function"]["arguments"]), {"path": "deck.html"})
        self.assertEqual(data["usage"]["prompt_tokens"], 20)

    def test_sse_disconnect_does_not_accept_partial_content(self):
        with self.assertRaises(StreamIncompleteError):
            _parse_openai_sse(httpx.Response(200, content=sse({"choices": [{"delta": {"content": "partial"}}]})))

    def test_sse_output_cap_drops_incomplete_tool(self):
        response = httpx.Response(200, content=sse({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "x", "function": {"name": "write_file", "arguments": '{"path":'}}]}, "finish_reason": "length"}]}, "[DONE]"))
        choice = _parse_openai_sse(response)["choices"][0]
        self.assertEqual(choice["finish_reason"], "length")
        self.assertNotIn("tool_calls", choice["message"])

    def test_tool_images_move_after_all_tool_results(self):
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        messages = [
            {"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}], "_finish_reason": "tool_calls"},
            {"role": "tool", "tool_call_id": "a", "content": [{"type": "text", "text": "viewing"}, image]},
            {"role": "tool", "tool_call_id": "b", "content": "second result"},
        ]
        converted = openai_messages(messages)
        self.assertEqual([m["role"] for m in converted], ["assistant", "tool", "tool", "user"])
        self.assertEqual(converted[1]["content"], "viewing")
        self.assertEqual(converted[-1]["content"], [image])
        self.assertIsInstance(messages[1]["content"], list)
        self.assertNotIn("_finish_reason", converted[0])

    def test_retry_then_success_and_stream_request(self):
        calls = []

        def handler(request):
            calls.append(json.loads(request.content))
            self.assertEqual(request.headers["Authorization"], "Bearer test-secret")
            if len(calls) == 1:
                return httpx.Response(429, json={"error": "rate limited"})
            return httpx.Response(200, content=sse({"choices": [{"delta": {"content": "Done"}, "finish_reason": "stop"}]}, "[DONE]"))

        self.transport(handler)
        with patch("code2livedeck.client.time.sleep"):
            result = request_json("http://test/v1/chat/completions", {"model": "demo"}, "test-secret", stream=True)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1]["stream"])
        self.assertEqual(result["choices"][0]["message"]["content"], "Done")

    def test_auth_failure_is_not_retried_and_key_is_redacted(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(401, text="Bad key test-secret")

        self.transport(handler)
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "events.jsonl"
            with self.assertRaises(APIError) as caught:
                request_json("http://test/v1/chat/completions", {}, "test-secret", event_log=events)
            self.assertEqual(caught.exception.category, "auth_error")
            self.assertNotIn("test-secret", str(caught.exception))
            self.assertNotIn("test-secret", events.read_text())
        self.assertEqual(len(calls), 1)

    def test_context_discovery_uses_authentication(self):
        response = httpx.Response(200, json={"data": [{"id": "demo", "max_model_len": 160000}]}, request=httpx.Request("GET", "http://test/v1/models"))
        with patch("code2livedeck.client.httpx.get", return_value=response) as get:
            client = Client("http://test/v1", "demo", "test-secret")
        self.assertEqual(client.max_model_len, 160000)
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer test-secret")

    def test_exact_context_error_clamps_and_retries(self):
        requests = []

        def send(url, payload, *args, **kwargs):
            requests.append(dict(payload))
            if len(requests) == 1:
                raise APIError("maximum context length is 16384, but there are 12000 input tokens", category="context_limit", retryable=False)
            return completion()

        client = Client("http://test/v1", "demo", max_model_len=16384)
        with patch("code2livedeck.client.request_json", side_effect=send):
            result = client([{"role": "user", "content": "request"}], [])
        self.assertEqual(requests[0]["max_tokens"], 12288)
        self.assertEqual(requests[1]["max_tokens"], 4128)
        self.assertEqual(result["content"], "Done")
        self.assertEqual(client.last_prompt_tokens, 10)

    def test_image_generation_json_request_is_supported(self):
        self.transport(lambda request: httpx.Response(200, json={"data": [{"b64_json": "AAAA"}]}))
        result = request_json("http://test/v1/images/generations", {"prompt": "image"}, attempts=1)
        self.assertEqual(result["data"][0]["b64_json"], "AAAA")


if __name__ == "__main__":
    unittest.main()
