#!/usr/bin/env python3
"""generate.py の API 呼び出しまわり(送信先・キー・失敗の分類)。requests.post をモックする。

2026-12-10 に Stability の画像 API は Comfy の窓口(stability.comfy.org)へ移った。
パスとパラメータは同じで、キーは Comfy のもの(環境変数 COMFY_API_KEY)。
"""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import generate


class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self.headers = {"finish-reason": "SUCCESS", "seed": "7"}
        self.content = b"png"
        self._body = body or {}
        self.text = str(body)

    def json(self):
        return self._body


def _call(resp, env=None, **kw):
    """足場 1 枚を投げて (結果 or 例外, 送信内容) を返す。"""
    sent = {}

    def fake_post(url, headers=None, files=None, data=None, timeout=None):
        sent.update(url=url, headers=headers)
        return resp

    with tempfile.TemporaryDirectory() as d:
        guide = os.path.join(d, "guide.png")
        with open(guide, "wb") as f:
            f.write(b"scaffold")
        with mock.patch.object(generate.requests, "post", fake_post), \
                mock.patch.dict(os.environ, env or {}, clear=True):
            try:
                return generate.generate_structure(guide, "room", **kw), sent
            except generate.StabilityError as e:
                return e, sent


class TestEndpoint(unittest.TestCase):
    def test_posts_to_comfy_host_with_key_from_env(self):
        _, sent = _call(_Resp(200), env={"COMFY_API_KEY": "comfyui-abc"})
        self.assertEqual(
            sent["url"], "https://stability.comfy.org/v2beta/stable-image/control/structure")
        self.assertEqual(sent["headers"]["Authorization"], "Bearer comfyui-abc")

    def test_old_stability_key_alone_is_not_used(self):
        # Stability のキーは Comfy では通らない。黙って送らず、未設定として知らせる。
        err, sent = _call(_Resp(200), env={"STABILITY_API_KEY": "sk-old"})
        self.assertIsInstance(err, generate.StabilityError)
        self.assertIn("COMFY_API_KEY", str(err))
        self.assertEqual(sent, {})


class TestFailures(unittest.TestCase):
    def test_retired_endpoint_is_not_retried(self):
        err, _ = _call(_Resp(410, {"name": "endpoint_sunset"}), key="k")
        self.assertIsInstance(err, generate.StabilityError)
        self.assertFalse(err.retryable)
        self.assertIn("廃止", str(err))

    def test_server_error_is_retryable(self):
        err, _ = _call(_Resp(503), key="k")
        self.assertTrue(err.retryable)

    def test_bad_key_is_not_retried(self):
        err, _ = _call(_Resp(401), key="k")
        self.assertFalse(err.retryable)


class TestRetry(unittest.TestCase):
    """一時的な失敗だけを、上限つきで再試行する。"""

    def _run(self, *results, max_retries=2):
        with mock.patch.object(generate, "generate_structure", side_effect=results) as m, \
                mock.patch.object(generate.time, "sleep"):
            return generate.generate_with_retry("g.png", "room", seed=5, max_retries=max_retries), m

    def test_gives_up_after_limit(self):
        err = generate.StabilityError("429", retryable=True)
        (content, info), m = self._run(*[err] * 10)
        self.assertIsNone(content)
        self.assertEqual(info["status"], "failed")
        self.assertEqual(m.call_count, 3)

    def test_permanent_failure_is_not_retried(self):
        (_, info), m = self._run(generate.StabilityError("402", retryable=False))
        self.assertEqual((info["status"], m.call_count), ("failed", 1))

    def test_filtered_result_is_retried_with_another_seed(self):
        (content, info), m = self._run((b"x", {"finish_reason": "CONTENT_FILTERED"}),
                                       (b"ok", {"finish_reason": "SUCCESS"}))
        self.assertEqual((content, info["status"]), (b"ok", "ok"))
        self.assertNotEqual(m.call_args_list[0].kwargs["seed"], m.call_args_list[1].kwargs["seed"])


if __name__ == "__main__":
    unittest.main()


class TestDescribe(unittest.TestCase):
    """部屋の希望を英語の文章にする。送るのは文章だけで、失敗の再試行は上限付き。"""
    ANSWER = {"model": "maker/model-6.1", "choices": [{"message": {"content": " cafe,  plants \n\n 観葉植物の カフェ "}}]}

    def _describe(self, *resps, env={"COMFY_API_KEY": "comfyui-abc"}):
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, headers, json))
            return resps[len(calls) - 1]

        with mock.patch.object(generate.requests, "post", fake_post), \
                mock.patch.object(generate.time, "sleep"), mock.patch.dict(os.environ, env, clear=True):
            try:
                return generate.describe("カフェ", "room", "~maker/model-latest"), calls
            except generate.StabilityError as e:
                return e, calls

    def test_sends_text_with_comfy_key_and_reads_the_answer(self):
        text, calls = self._describe(_Resp(200, self.ANSWER))
        self.assertEqual(text, ("cafe, plants", "観葉植物の カフェ", "maker/model-6.1"))        # 実際に答えた版も返す
        url, headers, body = calls[0]
        self.assertEqual((url, headers), (generate.TEXT_URL, {"X-API-KEY": "comfyui-abc"}))
        self.assertEqual((set(body), body["model"]), ({"model", "messages", "reasoning"}, "~maker/model-latest"))
        self.assertTrue(all(isinstance(m["content"], str) for m in body["messages"]))      # 画像は入らない
        self.assertIn("カフェ", body["messages"][1]["content"])
        for empty in ({}, {"choices": []}, {"choices": [{"message": {"content": None}}]}):
            self.assertIn("もう一度", str(self._describe(_Resp(200, empty))[0]))

    def test_retries_once_then_explains(self):
        err, calls = self._describe(_Resp(429), _Resp(429), _Resp(200, self.ANSWER))
        self.assertIsInstance(err, generate.StabilityError)
        self.assertEqual(len(calls), 2)
        err, calls = self._describe(_Resp(402))
        self.assertIn("クレジット", str(err))
        self.assertEqual(len(calls), 1)
        err, calls = self._describe(_Resp(404))                          # 終わったモデルは、別のものを案内する
        self.assertIn("別の AI", str(err))
        self.assertEqual(len(calls), 1)

    def test_balance_sends_only_the_key_and_never_raises(self):
        good = {"amount_cents": 269.4, "currency": "usd"}
        for resp, want in ((_Resp(200, good), 2.694), (_Resp(200, {**good, "currency": "eur"}), None), (_Resp(401), None),
                           (_Resp(200, {"message": "gone"}), None), (_Resp(200, [1]), None), (generate.requests.exceptions.Timeout(), None)):
            with mock.patch.object(generate.requests, "get", side_effect=[resp]) as get, \
                    mock.patch.dict(os.environ, {"COMFY_API_KEY": "comfyui-abc"}, clear=True):
                self.assertEqual(generate.balance(), want)
            get.assert_called_once_with(generate.BALANCE_URL, headers={"X-API-KEY": "comfyui-abc"}, timeout=10)
        with mock.patch.object(generate.requests, "get") as get, mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(generate.balance())
            get.assert_not_called()

    def test_no_key_sends_nothing(self):
        err, calls = self._describe(_Resp(200, self.ANSWER), env={})
        self.assertIn("COMFY_API_KEY", str(err))
        self.assertEqual(calls, [])
