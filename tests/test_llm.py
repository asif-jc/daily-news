import os
import unittest
from unittest.mock import Mock, patch

from news.llm import JsonModel


def _ok_response():
    response = Mock(status_code=200)
    response.raise_for_status.return_value = None
    response.json.return_value = {
        "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]
    }
    return response


class JsonModelPayloadTests(unittest.TestCase):
    def test_defaults_to_chat_template_kwargs(self):
        model = JsonModel("http://localhost:1/v1", "test")
        with patch("news.llm.requests.post", return_value=_ok_response()) as post:
            self.assertEqual(model.complete("test", {}), {"ok": True})
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", payload)

    def test_uses_reasoning_effort_when_configured(self):
        env = {
            "NEWS_LLM_BASE_URL": "http://localhost:1/v1",
            "NEWS_LLM_MODEL": "test",
            "NEWS_LLM_REASONING_EFFORT": "none",
        }
        with patch.dict(os.environ, env, clear=True):
            model = JsonModel.from_env()
        with patch("news.llm.requests.post", return_value=_ok_response()) as post:
            self.assertEqual(model.complete("test", {}), {"ok": True})
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertNotIn("chat_template_kwargs", payload)

    def test_empty_reasoning_effort_uses_default_flag(self):
        env = {
            "NEWS_LLM_BASE_URL": "http://localhost:1/v1",
            "NEWS_LLM_MODEL": "test",
            "NEWS_LLM_REASONING_EFFORT": "",
        }
        with patch.dict(os.environ, env, clear=True):
            model = JsonModel.from_env()
        self.assertIsNone(model.reasoning_effort)
