import os
import unittest
from unittest.mock import Mock, patch

import requests

from daily_news.legacy.llm import JsonModel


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
        with patch("daily_news.legacy.llm.requests.post", return_value=_ok_response()) as post:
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
        with patch("daily_news.legacy.llm.requests.post", return_value=_ok_response()) as post:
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

    def test_retries_transient_read_timeout_then_succeeds(self):
        model = JsonModel("http://localhost:1/v1", "test")
        with (
            patch(
                "daily_news.legacy.llm.requests.post",
                side_effect=[requests.ReadTimeout("slow"), _ok_response()],
            ) as post,
            patch("daily_news.legacy.llm.time.sleep") as sleep,
        ):
            self.assertEqual(model.complete("test", {}), {"ok": True})
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_raises_after_exhausting_retries(self):
        model = JsonModel("http://localhost:1/v1", "test")
        with (
            patch(
                "daily_news.legacy.llm.requests.post",
                side_effect=requests.ReadTimeout("private endpoint"),
            ) as post,
            patch("daily_news.legacy.llm.time.sleep") as sleep,
            self.assertRaisesRegex(
                RuntimeError, "^Model request failed: ReadTimeout$"
            ),
        ):
            model.complete("test", {})
        self.assertEqual(post.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
