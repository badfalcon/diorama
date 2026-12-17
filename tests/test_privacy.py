#!/usr/bin/env python3
"""プライバシー(モードA)テスト: API へ送るのは合成足場＋テキストのみで、
参照写真のピクセル(バイト列)は送信ペイロードに含まれないことをガードする
(CLAUDE.md 制約3 / テスト期待)。requests.post をモックして実送信内容を検査。
"""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import generate
import estimate_angle, room_lines


class _FakeResp:
    status_code = 200
    headers = {"finish-reason": "SUCCESS", "seed": "42"}
    content = b"\x89PNG-fake-generated-bytes"


class TestModeAPrivacy(unittest.TestCase):
    def test_reference_photo_bytes_not_sent_only_scaffold(self):
        ref_bytes = b"REFERENCE-PHOTO-SECRET-PIXELS-should-never-leave-PC"
        scaffold_bytes = b"SYNTHETIC-SCAFFOLD-white-lines-on-black"
        with tempfile.TemporaryDirectory() as d:
            ref = os.path.join(d, "reference.png")
            scaffold = os.path.join(d, "scaffold.png")
            with open(ref, "wb") as f:
                f.write(ref_bytes)
            with open(scaffold, "wb") as f:
                f.write(scaffold_bytes)

            captured = {}

            def fake_post(url, headers=None, files=None, data=None, timeout=None):
                # 実際に送られるファイルバイトを読み取って記録
                captured["file_bytes"] = files["image"].read()
                captured["data"] = data
                captured["headers"] = headers
                return _FakeResp()

            with mock.patch.object(generate.requests, "post", fake_post):
                content, info = generate.generate_structure(
                    scaffold, "cozy room", seed=1, key="test-key")

        # 送られたのは足場のバイトだけ。参照写真は一切含まれない。
        self.assertEqual(captured["file_bytes"], scaffold_bytes)
        self.assertNotIn(ref_bytes, captured["file_bytes"])
        # data(テキスト等)にも参照写真は無い
        blob = repr(captured["data"]).encode()
        self.assertNotIn(ref_bytes, blob)
        # 生成結果は正しく返る
        self.assertEqual(content, _FakeResp.content)


class TestWholeRun(unittest.TestCase):
    """写真 → 推定 → 足場 → 生成 → 射影変換 → 採点 を通しで動かす(API だけ偽物)。"""

    def test_only_scaffold_leaves_and_result_is_scored(self):
        sent = []

        def fake_post(url, headers=None, files=None, data=None, timeout=None):
            sent.append(files["image"].read())
            resp = _FakeResp()
            resp.content = sent[-1]          # 「足場どおりの部屋」が返ってきた体
            return resp

        with tempfile.TemporaryDirectory() as d:
            photo, out, guide = (os.path.join(d, n) for n in ("photo.png", "out.png", "guide.png"))
            room_lines.make_room_lines(1280, 720, 75, 15, 0, 3.6, 3.0, 4.2, 1.15).save(photo)
            argv = ["estimate_angle.py", "--image", photo, "--generate",
                    "--prompt", "room", "--hfov", "75", "--pitch", "15", "--yaw", "0",
                    "--out", out, "--guide-out", guide, "--debug-out", os.path.join(d, "dbg.png")]
            with mock.patch.object(generate.requests, "post", fake_post), \
                    mock.patch.dict(os.environ, {generate.KEY_ENV: "comfyui-secret"}), \
                    mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                estimate_angle.main()
            with open(guide, "rb") as f:
                self.assertEqual(sent, [f.read()])       # 送ったのは足場 1 枚だけ
            with open(out + ".meta.json", encoding="utf-8") as f:
                text = f.read()

        self.assertNotIn("comfyui-secret", text)
        self.assertGreater(json.loads(text)["match"], 0.9)


if __name__ == "__main__":
    unittest.main()
