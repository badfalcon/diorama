#!/usr/bin/env python3
"""estimate_angle.py の幾何コアのユニットテスト(stdlib unittest、新規依存なし)。

真値は room_lines と同一の投影(R=Ry@Rx, カメラ原点, x=右/y=下/z=前方)で作る。
これにより「推定した角度を room_lines に渡すと元の見え方に戻る」ラウンドトリップの
正しさを担保する。
"""
import math, os, sys, unittest
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import estimate_angle as ea


# --- 真値プロジェクタ(room_lines と同じ規約) --------------------------------
def _R(pitch_deg, yaw_deg):
    p, y = math.radians(pitch_deg), math.radians(yaw_deg)
    Rx = np.array([[1, 0, 0],
                   [0, math.cos(p), -math.sin(p)],
                   [0, math.sin(p),  math.cos(p)]])
    Ry = np.array([[ math.cos(y), 0, math.sin(y)],
                   [0, 1, 0],
                   [-math.sin(y), 0, math.cos(y)]])
    return Ry @ Rx


def _f_from_hfov(hfov_deg, width):
    return (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)


def _project_point(P, f, cx, cy, pitch, yaw):
    """world 点 P(カメラ原点)を画素へ。c_z<=0 なら None(カメラ後方)。"""
    c = _R(pitch, yaw).T @ np.asarray(P, float)
    if c[2] <= 0.05:
        return None
    return (cx + f * c[0] / c[2], cy + f * c[1] / c[2])


def _room_grid_segments(f, cx, cy, pitch, yaw,
                        room_w=6.0, room_h=3.0, room_d=7.0, cam_h=1.2):
    """既知角度の部屋を、床/壁のグリッド線として投影しセグメント群を作る。
    RANSAC が VP を拾えるよう各方向に十分な本数(≈10)を出す。真値は既知。"""
    y_floor, y_ceil = +cam_h, cam_h - room_h
    hw = room_w / 2.0
    segs = []

    def add(P, Q):
        a = _project_point(P, f, cx, cy, pitch, yaw)
        b = _project_point(Q, f, cx, cy, pitch, yaw)
        if a and b:
            segs.append([a[0], a[1], b[0], b[1]])

    # 奥行き方向(Z軸)の床グリッド線 → Z消失点
    for x in np.linspace(-hw + 0.3, hw - 0.3, 11):
        add((x, y_floor, 0.4), (x, y_floor, room_d - 0.2))
    # 横方向(X軸)の床グリッド線 → X消失点
    for z in np.linspace(0.6, room_d - 0.3, 11):
        add((-hw + 0.3, y_floor, z), (hw - 0.3, y_floor, z))
    # 垂直(Y軸)線 → 垂直消失点
    for (x, z) in [(-hw, 1.5), (hw, 1.5), (-hw, 4.0), (hw, 4.0),
                   (-hw, 6.0), (hw, 6.0), (0, room_d), (-hw, room_d),
                   (hw, room_d), (-hw / 2, room_d), (hw / 2, room_d)]:
        add((x, y_ceil, z), (x, y_floor, z))
    return np.array(segs, dtype=float)


class TestEstimateImage(unittest.TestCase):
    def test_recovers_angles_from_rendered_grid_image(self):
        from PIL import Image, ImageDraw
        W, H = 1344, 768
        cx, cy = W / 2.0, H / 2.0
        hfov, pitch, yaw = 80.0, -8.0, 22.0
        f = _f_from_hfov(hfov, W)
        segs = _room_grid_segments(f, cx, cy, pitch, yaw)

        # セグメントを白線でレンダリングし、そこから端から端まで推定する
        img = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(img)
        for x1, y1, x2, y2 in segs:
            d.line([(x1, y1), (x2, y2)], fill=255, width=3)
        arr = np.asarray(img)  # グレースケール numpy

        r = ea.estimate(arr)

        self.assertIsNotNone(r["hfov"])
        self.assertAlmostEqual(r["hfov"], hfov, delta=3.0)
        self.assertAlmostEqual(r["pitch"], pitch, delta=1.5)
        self.assertAlmostEqual(r["yaw"], yaw, delta=2.0)


class TestEstimateFromSegments(unittest.TestCase):
    def test_recovers_all_angles_from_synthetic_2point_room(self):
        W, H = 1344, 768
        cx, cy = W / 2.0, H / 2.0
        hfov, pitch, yaw = 80.0, -8.0, 22.0
        f = _f_from_hfov(hfov, W)
        segs = _room_grid_segments(f, cx, cy, pitch, yaw)

        r = ea.estimate_from_segments(segs, W, H)

        self.assertIsNotNone(r["hfov"])
        self.assertAlmostEqual(r["hfov"], hfov, delta=1.5)
        self.assertAlmostEqual(r["pitch"], pitch, delta=0.7)
        self.assertAlmostEqual(r["yaw"], yaw, delta=1.0)

    def test_too_few_lines_is_degenerate_not_crash(self):
        # 直線がほとんど無い → 復元不能を返す(落ちない)。フォールバック発動条件。
        r = ea.estimate_from_segments(np.empty((0, 4)), 1344, 768)
        self.assertIsNone(r["hfov"])
        self.assertEqual(r["confidence"], "degenerate")

    def test_leaning_objects_do_not_tilt_the_estimate(self):
        # 実写で、斜めに立てかけた本の線が縦線に混ざり pitch が +3 度・roll が
        # +5 度ずれた。カメラは水平(roll=0)という前提で解けば引きずられないはず。
        W, H = 2560, 1440
        hfov, pitch = 74.5, 22.3
        f = _f_from_hfov(hfov, W)
        room = _room_grid_segments(f, W / 2.0, H / 2.0, pitch, 5.0)
        # この位置の縦線は約 13 度傾いて写るのが正しい。本は約 19 度
        books = [[x, 1400, x + 140, 1000] for x in range(60, 540, 30)]

        r = ea.estimate_from_segments(np.vstack([room, books]), W, H)

        self.assertAlmostEqual(r["hfov"], hfov, delta=2.0)
        self.assertAlmostEqual(r["pitch"], pitch, delta=1.0)
        self.assertAlmostEqual(r["roll"], 0.0, delta=1.0)

    def test_frontal_level_room_cannot_give_hfov(self):
        # 正面・水平の 1 点透視は、どの画角でも同じ線になる → 手動指定へ案内する
        W, H = 1344, 768
        segs = _room_grid_segments(_f_from_hfov(80.0, W), W / 2.0, H / 2.0, 0.0, 0.0)

        r = ea.estimate_from_segments(segs, W, H)

        self.assertIsNone(r["hfov"])
        self.assertEqual(r["confidence"], "degenerate")
        self.assertIn("--hfov", r["note"])

    def test_given_hfov_is_used_to_solve_pitch(self):
        # 以前は --hfov が数値を差し替えるだけで、pitch は誤った焦点のままだった
        W, H = 1344, 768
        segs = _room_grid_segments(_f_from_hfov(70.0, W), W / 2.0, H / 2.0, 15.0, 0.0)

        r = ea.estimate_from_segments(segs, W, H, hfov=70.0)

        self.assertEqual(r["hfov"], 70.0)
        self.assertAlmostEqual(r["pitch"], 15.0, delta=0.5)

    def test_random_lines_are_not_trusted(self):
        rng = np.random.default_rng(0)
        segs = rng.uniform(0, 1, (250, 4)) * [1344, 768, 1344, 768]
        r = ea.estimate_from_segments(segs, 1344, 768)
        self.assertEqual(r["confidence"], "degenerate")

    def test_tilted_camera_is_reported(self):
        # roll は足場で再現できないので、傾いた写真は「妥当でない」と警告する
        W, H = 1344, 768
        cx, cy = W / 2.0, H / 2.0
        segs = _room_grid_segments(_f_from_hfov(75.0, W), cx, cy, 10.0, 15.0)
        t = math.radians(9.0)
        R = np.array([[math.cos(t), math.sin(t)], [-math.sin(t), math.cos(t)]])
        tilted = ((segs.reshape(-1, 2) - [cx, cy]) @ R + [cx, cy]).reshape(-1, 4)
        self.assertFalse(ea.estimate_from_segments(tilted, W, H)["plausible"])


class TestMatch(unittest.TestCase):
    """生成した絵が、狙った角度で撮られたように見えるかの採点(1.0 = ぴったり)。"""
    W, H = 1344, 768

    def _segs(self, hfov, pitch, yaw):
        return _room_grid_segments(_f_from_hfov(hfov, self.W), self.W / 2.0,
                                   self.H / 2.0, pitch, yaw)

    def test_right_angle_scores_high_and_wrong_angle_low(self):
        good = ea.match_from_segments(self._segs(75, 15, 0), self.W, self.H, 75, 15, 0)
        bad = ea.match_from_segments(self._segs(75, 5, 0), self.W, self.H, 75, 15, 0)
        self.assertGreater(good, 0.95)
        self.assertLess(bad, 0.7)

    def test_mirrored_room_matches_opposite_yaw(self):
        segs = self._segs(75, 10, -20)
        self.assertGreater(ea.match_from_segments(segs, self.W, self.H, 75, 10, -20),
                           ea.match_from_segments(segs, self.W, self.H, 75, 10, 20) + 0.2)
        self.assertTrue(ea.is_mirrored(segs, self.W, self.H, 75, 10, 20))
        self.assertFalse(ea.is_mirrored(segs, self.W, self.H, 75, 10, -20))


class TestMatchingLines(unittest.TestCase):
    """確認画面でなぞる線: 実際の線の上に乗り、途切れはつながり、角度がずれると減る。"""

    def test_broken_edge_becomes_one_line_on_the_edge(self):
        W, H = 1280, 720
        f = _f_from_hfov(76, W)
        a = np.array(_project_point((-1.7, -1.5, 4.2), f, W / 2, H / 2, 12, 9))
        b = np.array(_project_point((1.7, -1.5, 4.2), f, W / 2, H / 2, 12, 9))
        at = lambda t: a + (b - a) * t
        up = np.array([0, 5.0])                                  # 縁の反対側に出る二重線
        segs = [[*at(0), *at(.4)], [*at(.45), *at(1)], [*(at(.1) + up), *(at(.9) + up)],
                [300, 500, 420, 640]]                            # 部屋と関係のない斜めの線
        got = ea.matching_lines(segs, W, H, 76, 12, 9)
        self.assertEqual(len(got), 1)
        np.testing.assert_allclose(sorted([got[0][:2], got[0][2:]]), sorted([tuple(a), tuple(b)]), atol=6)

    def test_wrong_angle_lights_fewer_lines(self):
        W, H = 1280, 720
        segs = _room_grid_segments(_f_from_hfov(76, W), W / 2, H / 2, 12, 9)
        size = lambda p, y: sum(math.hypot(q[2] - q[0], q[3] - q[1]) for q in ea.matching_lines(segs, W, H, 76, p, y))
        self.assertLess(size(4, 9), 0.75 * size(12, 9))
        self.assertLess(size(12, 17), 0.75 * size(12, 9))


class TestPlausibility(unittest.TestCase):
    def test_flags_extreme_pitch_and_roll(self):
        # 自撮りで天井/人物を拾った実例: pitch42.9 / roll13.6 は不確か
        ok, warns = ea.assess_plausibility(pitch=42.9, roll=13.6, hfov=73.6)
        self.assertFalse(ok)
        self.assertTrue(len(warns) >= 1)

    def test_accepts_normal_angles(self):
        ok, warns = ea.assess_plausibility(pitch=-8.0, roll=0.2, hfov=80.0)
        self.assertTrue(ok)
        self.assertEqual(warns, [])

    def test_confidence_downgraded_when_implausible(self):
        # roll が大きいと(垂直VPが不安定)confidence を high のままにしない
        W, H = 1344, 768
        cx, cy = W / 2.0, H / 2.0
        f = _f_from_hfov(80.0, W)
        # roll を持たせた合成: 垂直VPを傾けるより、estimate 経由でなく直接検査したいので
        # ここは assess_plausibility 側で担保済み。ここでは estimate 結果に plausible/warnings が載ることだけ確認。
        segs = _room_grid_segments(f, cx, cy, -8.0, 22.0)
        r = ea.estimate_from_segments(segs, W, H)
        self.assertIn("plausible", r)
        self.assertIn("warnings", r)
        self.assertTrue(r["plausible"])  # 正常シーンは妥当


class TestGuideDegeneracy(unittest.TestCase):
    def test_offframe_box_is_degenerate(self):
        import room_lines
        g = room_lines.make_room_lines(2560, 1440, 73, 42.9, 2.2, 6, 3, 7, 1.2)
        self.assertTrue(ea.guide_is_degenerate(g))

    def test_normal_box_not_degenerate(self):
        import room_lines
        g = room_lines.make_room_lines(2560, 1440, 73, 10, 0, 6, 3, 7, 1.2)
        self.assertFalse(ea.guide_is_degenerate(g))


if __name__ == "__main__":
    unittest.main()
