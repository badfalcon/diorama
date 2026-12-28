#!/usr/bin/env python3
"""画面版(app.py)のサーバー: 写真 → 角度 → 生成 → 順位付け、と外からの要求の拒否。

生成(課金)は偽物に差し替える。カメラとブラウザは使わない。"""
import http.client, json, os, sys, tempfile, threading, time, types, unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app, estimate_angle, generate, room_lines


ANGLES = {"hfov": 75, "pitch": 15, "yaw": 10}


def photo(pitch=15, yaw=10):
    g = np.asarray(room_lines.make_room_lines(1280, 720, 75, pitch, yaw, 3.6, 3.0, 4.2, 1.15))
    return cv2.imencode(".png", np.dstack([np.maximum(g, 60)] * 3))[1].tobytes()


class TestApp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(generate.KEY_ENV, None)
        save = mock.patch.object(app, "save_key")          # 利用者の登録を上書きしない
        self.saved = save.start()
        self.addCleanup(save.stop)
        conf = mock.patch.object(app, "SETTINGS", os.path.join(d.name, "conf", "settings.json"))
        conf.start()
        self.addCleanup(conf.stop)
        home = mock.patch.object(app, "HOME", os.path.join(d.name, "ホーム"))     # 作業場所も利用者のものに触らない
        home.start()
        self.addCleanup(home.stop)
        self.studio = app.Studio(os.path.join(d.name, "背景"))
        self.server = app.make_server(self.studio, (0,))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.studio.finish)

    def ask(self, path, body=None, prefix=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=60)
        self.addCleanup(c.close)
        if isinstance(body, dict):
            body = json.dumps(body)
        c.request("GET" if body is None else "POST",
                  (f"/{self.server.token}/" if prefix is None else prefix) + path, body,
                  {"Host": host} if host else {})
        r = c.getresponse()
        data = r.read()
        return r.status, json.loads(data) if "json" in r.headers["Content-Type"] else data

    def wait_done(self):
        end = time.monotonic() + 20
        while self.studio.job["busy"]:
            self.assertLess(time.monotonic(), end, "時間切れ")
            time.sleep(0.02)

    def test_photo_to_ranked_candidates(self):
        status, shot = self.ask("photo", photo())
        self.assertEqual(status, 200)
        self.assertAlmostEqual(shot["pitch"], 15, delta=1.5)
        _, room = self.ask("room", {k: shot[k] for k in ("photo", "width", "height", "hfov", "pitch", "yaw")})
        self.assertGreater(len(room["lines"]), 6)
        self.assertEqual(len(room["faces"]), 5)
        self.assertGreater(len(room["real"]), 3)
        self.assertEqual(len(room["blocks"]), len(app.BLOCKS))

        matches, cmds = iter([0.8, 0.95]), []

        def fake_run(cmd, **kw):
            cmds.append(cmd)
            out = cmd[cmd.index("--out") + 1]
            estimate_angle.write_image(out, np.zeros((108, 192, 3), np.uint8))   # 作業場所は日本語のパスのことがある
            with open(out + ".meta.json", "w", encoding="utf-8") as f:
                json.dump({"reference": shot["photo"], "match": next(matches), "hfov": 75, "pitch": 15, "yaw": 0}, f)
            return types.SimpleNamespace(returncode=0, stdout="")

        job = {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 2}
        with mock.patch.object(app.subprocess, "run", fake_run):
            status, res = self.ask("generate", job)
            self.assertEqual((status, cmds), (400, []))        # キーが無ければ始めない
            self.assertIn("API キー", res["error"])
            self.saved.assert_not_called()
            status, _ = self.ask("generate", {**job, "key": "comfyui-x",
                                              "angles": {"hfov": 75, "pitch": -5, "yaw": 0}})
            self.assertEqual(status, 200)
            self.saved.assert_called_once_with("comfyui-x")
            self.wait_done()
        self.assertIn("--pitch=-5.0", cmds[0])
        self.assertNotIn("comfyui-x", " ".join(cmds[0]))
        _, state = self.ask("state")
        self.assertEqual([i["match"] for i in state["items"]], [0.95, 0.8])
        self.assertEqual(state["items"][0]["photo"], shot["photo"])
        self.assertEqual(self.ask("img/" + state["items"][0]["name"] + "?w=1")[0], 200)

    def test_generation_uses_the_angles_on_the_screen(self):
        """生成側で測り直すと、境目ぎりぎりの写真で結果が変わり、画面で通っても止まることがあった。"""
        _, shot = self.ask("photo", photo(0, 0))            # 正面の部屋: 写る広さが決まらない
        self.assertEqual((shot["hfov"], shot["ok"]), (75.0, True))
        self.assertIn("75°", shot["notes"][0])
        self.assertEqual(self.ask("reopen", {"photo": shot["photo"]})[1], shot)     # 開き直しても同じ
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=1, stdout="✗ hfov 無しでは生成しません。--hfov <度> を足してください。"))
        with mock.patch.object(app.subprocess, "run", run):
            self.ask("generate", {"photo": shot["photo"], "prompt": "room", "n": 1, "key": "k", "angles": shot})
            self.wait_done()
        for k in ANGLES:
            self.assertIn(f"--{k}={shot[k]}", run.call_args[0][0])
        self.assertNotIn("--", self.ask("state")[1]["error"])

    def test_generation_error_stops_and_is_shown(self):
        _, shot = self.ask("photo", photo())
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=1, stdout="log\n✗ クレジット不足"))
        with mock.patch.object(app.subprocess, "run", run):
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 3, "key": "k"})
            self.wait_done()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.ask("state")[1]["error"], "クレジット不足")

    def test_room_size_reaches_the_screen_and_the_command(self):
        _, shot = self.ask("photo", photo())
        view = {k: shot[k] for k in ("photo", "width", "height", "hfov", "pitch", "yaw")}
        before = self.ask("room", view)[1]["lines"]
        self.assertEqual(self.ask("state")[1]["size"], app.USUAL)
        self.assertNotEqual(self.ask("room", {**view, "camera": "70", "ceiling": "240"})[1]["lines"], before)
        self.assertEqual(self.ask("room", view)[1]["lines"], before)        # 試し見では決まらない
        for bad in ({"camera": 0, "ceiling": 240}, {"camera": 190, "ceiling": 200}, {"camera": "nan", "ceiling": 240},
                    {"camera": "", "ceiling": 240}, {"depth": 5000}):
            self.assertEqual(self.ask("size", bad)[0], 400)
        size = {"camera": 70, "ceiling": 240, "depth": 250, "wide": 310}
        self.assertEqual(self.ask("size", {k: str(v) for k, v in size.items()})[1]["size"], size)
        self.assertNotEqual(self.ask("room", view)[1]["lines"], before)
        with mock.patch.object(self.studio, "_generate", return_value="") as made, \
                mock.patch.dict(os.environ, {app.generate.KEY_ENV: "x"}):
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 1})
            self.wait_done()
        self.assertEqual(made.call_args[0][3][-4:], ["--cam_height=0.7", "--room_h=2.4", "--room_d=2.5", "--room_w=3.1"])

    def test_pulling_a_corner_sets_depth_and_width(self):
        view = {"photo": None, "width": 1280, "height": 720, "hfov": 76, "pitch": 11, "yaw": 9}
        small, big = {**app.USUAL, "depth": 420, "wide": 360}, {**app.USUAL, "depth": 500, "wide": 430}
        goal = self.ask("room", {**view, **big})[1]
        self.assertEqual(goal["size"], big)
        self.assertGreaterEqual(set(goal["corners"]), {"ceil-left", "ceil-right"})
        for name, (x, y) in goal["corners"].items():                    # どの角を引いても、反対側も一緒に合う
            got = self.ask("room", {**view, **small, "corner": {"name": name, "x": x, "y": y}})[1]
            self.assertEqual((got["size"], got["lines"]), (big, goal["lines"]), name)
        for x, y in ((.2, .3), (.1, .4)):                             # 引いた角は指の下に来る(1 cm に丸めるぶんだけずれる)
            got = self.ask("room", {**view, **small, "corner": {"name": "ceil-left", "x": x, "y": y}})[1]["corners"]["ceil-left"]
            self.assertAlmostEqual(got[0], x, delta=.004)
            self.assertAlmostEqual(got[1], y, delta=.004)
        pull = lambda name, x, y: self.ask("room", {**view, **small, "corner": {"name": name, "x": x, "y": y}})[1]["size"]
        self.assertEqual(pull("ceil-left", .02, .58), {**small, "depth": 1000, "wide": 1000})      # 入れてよい範囲で止まる
        self.assertEqual(pull("ceil-left", .9, .1)["wide"], 100)        # 反対側へは回り込まない
        self.assertEqual(pull("ceil-left", .3, .95), small)             # 床を指した天井の角は動かない
        self.assertEqual(self.ask("state")[1]["size"], app.USUAL)       # 引いただけでは決まらない

    def test_places_can_be_saved_and_switched(self):
        _, shot = self.ask("photo", photo())
        home = {"name": " 自宅 ", "photo": shot["photo"], **ANGLES, "camera": 70, "ceiling": 240, "depth": 250, "wide": 310}
        self.assertEqual(self.ask("place/save", {**home, "name": " "})[0], 400)
        self.assertEqual(self.ask("place/save", {**home, "photo": "../x.jpg"})[0], 400)
        state = self.ask("place/save", home)[1]
        self.assertEqual(state["places"], [{**home, "name": "自宅"}])
        self.assertEqual(state["size"], app.USUAL)                  # 保存しただけでは切り替わらない
        self.ask("place/save", {**home, "name": "職場", "camera": 110})
        self.ask("place/save", {**home, "camera": 60})
        self.ask("place/save", home)
        self.ask("place/save", {**home, "name": "職場", "camera": 120})      # 同じ名前は上書き
        self.assertEqual([(p["name"], p["camera"]) for p in self.ask("state")[1]["places"]], [("自宅", 70), ("職場", 120)])          # 並びは変わらない
        os.remove(self.studio.path(shot["photo"]))                      # 片付けても、保存先を変えても使える
        self.studio.seen = {}
        opened = self.ask("place/open", {"name": "自宅"})[1]             # 測り直さず、確かめ済みの角度で開く
        self.assertEqual(opened, {**shot, **ANGLES, "ok": True, "notes": []})
        self.assertEqual(self.ask("state")[1]["size"], {k: home[k] for k in app.SIZE})
        self.assertEqual(self.ask("img/" + shot["photo"] + "?w=1")[0], 200)
        self.assertEqual(self.ask("place/open", {"name": "ない"})[0], 400)
        with mock.patch.object(app, "recycle") as recycle:
            self.ask("place/drop", {"name": "職場"})
            self.studio.empty_trash()
            self.assertEqual(recycle.call_args[0][0], [])               # 自宅がまだ使っている写真
            self.assertEqual(self.ask("place/drop", {"name": "自宅"})[1]["places"], [])
            self.studio.empty_trash()
            self.assertEqual(recycle.call_args[0][0], [app.place_photo(shot["photo"])])

    def test_folder_can_be_changed(self):
        _, shot = self.ask("photo", photo())
        new = os.path.join(self.studio.outdir, "新しい 場所")
        with mock.patch.object(app, "pick_folder", return_value=new):
            status, state = self.ask("folder", {"photo": shot["photo"]})
        self.assertEqual((status, state["outdir"]), (200, new))
        self.assertEqual(self.ask("img/" + shot["photo"])[0], 200)      # いまの写真はそのまま使える
        self.assertEqual(app.read_settings()["outdir"], new)            # 次の起動でも同じ場所
        with mock.patch.object(app, "pick_folder", return_value=""):    # 選ぶのをやめた
            self.assertEqual(self.ask("folder", {})[1]["outdir"], new)
        not_folder = os.path.join(new, "file.txt")
        open(not_folder, "w").close()
        with mock.patch.object(app, "pick_folder", return_value=not_folder):
            self.assertIn("保存できません", self.ask("folder", {})[1]["error"])

    def made(self):
        """偽の生成で 1 枚つくり、(撮った写真, 候補) を返す。"""
        _, shot = self.ask("photo", photo())

        def run(cmd, **kw):
            out = cmd[cmd.index("--out") + 1]
            estimate_angle.write_image(out, np.full((90, 160, 3), 120, np.uint8))
            with open(out + ".meta.json", "w") as f:
                json.dump({"reference": shot["photo"], "match": .9, "hfov": 76, "pitch": 1, "yaw": 2, "prompt": "room"}, f)
            return types.SimpleNamespace(returncode=0, stdout="")
        with mock.patch.object(app.subprocess, "run", run):
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 1, "key": "comfyui-secret"})
            self.wait_done()
        return shot, self.ask("state")[1]["items"][0]

    def test_only_backgrounds_go_to_the_save_folder(self):
        """保存先(ピクチャなど)は OneDrive に上がることが多いので、部屋の写真と作業用のファイルを置かない。"""
        new = os.path.join(self.studio.outdir, "背景 置き場")
        self.studio.move_to(new)
        shot, item = self.made()
        self.assertEqual(os.listdir(new), [item["name"]])
        self.assertTrue(os.path.isfile(os.path.join(self.studio.work, shot["photo"])))
        self.assertTrue(os.path.isfile(os.path.join(self.studio.work, item["name"] + ".meta.json")))
        _, again = self.ask("reopen", {"photo": shot["photo"]})          # 前の写真から続ける
        self.assertEqual(again["photo"], shot["photo"])

    def test_trash_restore_favorite_and_count(self):
        _, item = self.made()
        name = item["name"]
        self.assertEqual(self.ask("state")[1]["month"], 1)
        self.assertTrue(self.ask("favorite", {"name": name, "on": True})[1]["items"][0]["fav"])
        self.assertEqual(self.ask("trash", {"name": name})[1]["items"], [])
        self.assertTrue(self.ask("restore", {"name": name})[1]["items"][0]["fav"])
        self.ask("trash", {"name": name})
        with mock.patch.object(app, "recycle") as recycle:
            self.studio.empty_trash()
        self.assertEqual(sorted(os.path.basename(p) for p in recycle.call_args[0][0]), [name, name + ".meta.json"])
        self.assertEqual(self.ask("restore", {"name": "../x.png"})[0], 400)

    def test_folder_for_meet_holds_only_the_chosen_one(self):
        for name in ("20260101_000000_1.png", "20260101_000000_2.png"):
            with open(os.path.join(self.studio.outdir, name), "wb") as f:
                f.write(name.encode())
            folder = self.ask("meet", {"name": name})[1]["folder"]
            self.assertTrue(os.path.isdir(folder))
            self.assertEqual(os.listdir(folder), [name])
        self.assertTrue(os.path.isfile(self.studio.path("20260101_000000_1.png")))      # 元の絵は消さない
        self.assertEqual(self.ask("meet", {"name": "../x.png"})[0], 400)

    def test_tuned_copy_keeps_the_original(self):
        _, item = self.made()
        ok, png = cv2.imencode(".png", np.zeros((90, 160, 3), np.uint8))
        path = f"tuned?name={item['name']}&bright=-10&warm=0&blur=2"
        status, state = self.ask(path, png.tobytes())
        self.assertEqual((status, len(state["items"])), (200, 2))
        self.assertEqual({i["batch"] for i in state["items"]}, {item["batch"]})
        self.assertEqual(self.ask(path, b"not a picture")[0], 400)

    def test_cleaning_never_touches_rooms_or_their_photo(self):
        shot, item = self.made()
        for n in (item["name"][:-4] + "_level.png", "20200101_000000_camera.jpg"):
            open(os.path.join(self.studio.work, n), "wb").close()
        names = {os.path.basename(p) for p in self.studio.waste()}
        self.assertEqual(names, {item["name"][:-4] + "_level.png", "20200101_000000_camera.jpg"})

    def test_report_has_no_key(self):
        self.made()
        self.studio.log = "key=comfyui-secret " + os.path.expanduser("~")
        with open(self.studio.report(), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("comfyui-secret", text)
        self.assertNotIn(os.path.expanduser("~"), text)

    def test_demo_never_calls_the_service(self):
        with mock.patch.object(app, "HOME", os.path.join(self.studio.outdir, "home")), \
                mock.patch.object(app, "DEMO_WAIT", 0), mock.patch.object(app.subprocess, "run") as run:
            shot = self.ask("demo", {"on": True})[1]["shot"]
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 3})
            for _ in range(100):
                state = self.ask("state")[1]
                if not state["busy"]:
                    break
                time.sleep(.05)
            self.assertEqual((len(state["items"]), state["month"], state["demo"]), (3, 0, True))
            run.assert_not_called()
            after = self.ask("demo", {"on": False})[1]["state"]
        self.assertEqual((after["items"], after["outdir"]), ([], self.studio.outdir))

    def test_request_in_japanese_stays_with_the_background(self):
        _, shot = self.ask("photo", photo())
        idea = {"wish": "観葉植物の多いカフェ", "ja": "緑の多い小さなカフェ。", "mood": "day", "by": "maker/model"}
        with mock.patch.object(app, "DEMO_WAIT", 0):
            self.studio.demo = True
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "cafe", "n": 1, "idea": idea})
            self.wait_done()
        item = self.ask("state")[1]["items"][0]
        self.assertEqual((item["idea"], item["prompt"]), (idea, "cafe"))
        with open(self.studio.path(item["name"]), "rb") as f:            # 調整した 1 枚にも引き継ぐ
            state = self.ask(f"tuned?name={item['name']}&bright=5&warm=0&blur=0", f.read())[1]
        self.assertEqual([i["idea"] for i in state["items"]], [idea, idea])

    def test_ai_words_send_only_text_and_need_a_key(self):
        self.assertIn("キー", self.ask("words", {"request": "カフェ", "current": "room"})[1]["error"])
        os.environ[generate.KEY_ENV] = "comfyui-test"
        with mock.patch.object(app.generate, "describe", return_value=("cafe interior", "カフェ", "maker/model-6.1")) as describe:
            model = "~anthropic/claude-opus-latest"
            self.assertEqual(self.ask("words", {"request": " 観葉植物の多い\nカフェ ", "current": "room", "model": model})[1],
                             {"prompt": "cafe interior", "ja": "カフェ", "by": "maker/model-6.1"})
            describe.assert_called_once_with("観葉植物の多い カフェ", "room", model)
            self.assertIn("AI", self.ask("words", {"request": "カフェ", "current": "room", "model": "x"})[1]["error"])
            self.assertIn("ひとこと", self.ask("words", {"request": " ", "current": "room"})[1]["error"])
            self.studio.demo = True
            self.assertIn("お試し", self.ask("words", {"request": "カフェ", "current": "room"})[1]["ja"])
            describe.assert_called_once()

    def test_balance_is_not_asked_in_the_demo(self):
        with mock.patch.object(app.generate, "balance", return_value=2.69) as balance:
            self.assertEqual(self.ask("balance", {})[1], {"usd": 2.69})
            self.studio.demo = True
            self.assertEqual(self.ask("balance", {})[1], {"usd": None})
            balance.assert_called_once()

    def test_default_words_match_the_command_version(self):
        office, day = app.KINDS[0], app.MOODS[0]
        self.assertEqual(day["prompt"].format(**office), app.diorama.DEFAULT_PROMPT)
        for m in app.MOODS:
            for k in app.KINDS:
                self.assertNotIn("{", m["prompt"].format(**k))

    def test_mask_is_the_size_of_the_frame_and_nothing_is_saved(self):
        before = os.listdir(self.studio.outdir)
        frame = cv2.resize(estimate_angle.read_image(os.path.join(app.SAMPLE, "own.png")), (640, 360))
        status, data = self.ask("mask", cv2.imencode(".jpg", frame)[1].tobytes())
        self.assertEqual((status, len(data)), (200, 640 * 360))
        self.assertLess(np.frombuffer(data, np.uint8).mean(), 5)         # 誰もいない部屋では何も抜かない
        self.assertEqual(self.ask("mask", b"x")[0], 400)
        self.assertEqual(os.listdir(self.studio.outdir), before)

    def test_key_can_be_replaced_and_removed(self):
        self.assertTrue(self.ask("key", {"key": " k1 "})[1]["hasKey"])
        self.saved.assert_called_once_with("k1")
        with mock.patch.object(app, "forget_key", lambda: os.environ.pop(generate.KEY_ENV)):
            self.assertFalse(self.ask("key", {"key": ""})[1]["hasKey"])

    def test_command_advice_is_put_in_screen_words(self):
        _, shot = self.ask("photo", photo())
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=1, stdout="✗ 極端すぎます。--pitch で指定してください。"))
        with mock.patch.object(app.subprocess, "run", run):
            self.ask("generate", {"photo": shot["photo"], "angles": ANGLES, "prompt": "room", "n": 1, "key": "k"})
            self.wait_done()
        self.assertNotIn("--", self.ask("state")[1]["error"])

    def test_other_sites_and_other_files_are_refused(self):
        self.assertEqual(self.ask("state", prefix="/")[0], 404)                    # 合言葉なし
        self.assertEqual(self.ask("generate", {}, prefix="/guess/")[0], 404)
        self.assertEqual(self.ask("state", host="evil.example:80")[0], 404)        # 名前のすり替え
        for name in ("../app.py", "..%2Fapp.py", "C:/Windows/win.ini", "nai.png"):
            self.assertEqual(self.ask("img/" + name)[0], 404)

    def test_busy_port_falls_back_to_another(self):
        other = app.make_server(self.studio, (self.server.server_port, 0))
        self.addCleanup(other.server_close)
        self.assertNotEqual(other.server_port, self.server.server_port)

    def test_unusable_photos_are_explained(self):
        self.assertIn("読めません", self.ask("photo", b"not an image")[1]["error"])
        black = cv2.imencode(".png", np.zeros((90, 160, 3), np.uint8))[1].tobytes()
        self.assertIn("真っ暗", self.ask("photo", black)[1]["error"])


@unittest.skipUnless(os.name == "nt", "Windows だけ")
class TestWindows(unittest.TestCase):
    def test_second_start_is_noticed(self):
        self.assertTrue(app.claim("Diorama-test"))
        self.assertFalse(app.claim("Diorama-test"))
        self.assertFalse(app.bring_front("Diorama-test-no-such-window"))

    def test_key_is_remembered(self):
        import winreg
        where = r"Software\Diorama-test"                   # 本物の環境変数とは別の場所で試す
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, where)
        app.save_key("comfyui-test", where)
        self.assertEqual(app.load_key(where), "comfyui-test")
        self.assertEqual(app.load_key(where + "-none"), "")
        with mock.patch.dict(os.environ):
            app.forget_key(where)
        self.assertEqual(app.load_key(where), "")


if __name__ == "__main__":
    unittest.main()
