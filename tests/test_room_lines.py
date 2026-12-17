#!/usr/bin/env python3
"""「水平で生成 → 射影変換で pitch を付ける」経路のテスト。

狙い: 生成AIは足場がどうであれ水平カメラの絵を描く(見上げ/見下ろしを戻す)。
そこで水平の足場で広めに生成し、pitch はあとから射影変換で付ける。変換後の絵が
「最初から pitch を付けて描いた足場」と重ならなければ意味がないので、そこをガードする。
"""
import os, sys, unittest

import numpy as np
from PIL import Image, ImageChops, ImageFilter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core"))
import room_lines

W, H, HFOV = 640, 360, 74.6
ROOM = dict(room_w=6.0, room_h=3.0, room_d=7.0, cam_height=1.2, line_w=3)


def _level_scaffold(pitch, yaw=0.0):
    gw, gh, ghfov = room_lines.level_plan(W, H, HFOV, pitch)
    return room_lines.make_room_lines(gw, gh, ghfov, 0.0, yaw, **ROOM)


def _stray_fraction(a, b, tol_px=2):
    """a の線画素のうち、b の線から tol_px より離れているものの割合。"""
    a = a.convert("L").point(lambda v: 255 if v > 100 else 0)
    near_b = (b.convert("L").point(lambda v: 255 if v > 100 else 0)
              .filter(ImageFilter.MaxFilter(2 * tol_px + 1)))
    stray = ImageChops.subtract(a, near_b).histogram()[255]   # a が白で b の近くでない
    return stray / float(a.histogram()[255])


class TestLevelPlan(unittest.TestCase):
    def test_tilted_canvas_has_no_missing_area(self):
        for pitch in (17.7, -12.0, 0.0):
            gw, gh, _ = room_lines.level_plan(W, H, HFOV, pitch)
            white = Image.new("L", (gw, gh), 255)
            out = room_lines.tilt_from_level(white, W, H, HFOV, pitch)
            self.assertEqual(out.size, (W, H))
            self.assertEqual(out.getextrema()[0], 255, f"pitch={pitch}: 欠けがある")

    def test_canvas_stays_within_api_pixel_limit(self):
        gw, gh, _ = room_lines.level_plan(3840, 2160, HFOV, 25.0)
        self.assertLessEqual(gw * gh, 9_437_184)

    def test_impossible_pitch_is_rejected(self):
        with self.assertRaises(ValueError):
            room_lines.level_plan(W, H, HFOV, 80.0)


class TestTiltFromLevel(unittest.TestCase):
    def test_tilted_level_scaffold_overlaps_pitched_scaffold(self):
        for pitch, yaw in ((17.7, 0.0), (-12.0, 0.0), (17.7, 20.0)):
            tilted = room_lines.tilt_from_level(_level_scaffold(pitch, yaw), W, H, HFOV, pitch)
            direct = room_lines.make_room_lines(W, H, HFOV, pitch, yaw, **ROOM)
            self.assertLess(_stray_fraction(direct, tilted), 0.05,
                            f"pitch={pitch} yaw={yaw}: 直接描いた線が変換後の絵に無い")
            self.assertLess(_stray_fraction(tilted, direct), 0.05,
                            f"pitch={pitch} yaw={yaw}: 変換後の絵に余計な線がある")

    def test_output_size_can_differ_from_photo_size(self):
        # Meet 向けに、写真(例 2560x1440)より小さい 1920x1080 等へ直接出す。
        # 縦横比が同じなら構図は変わらないはず。
        big_w, big_h = 2 * W, 2 * H
        gw, gh, ghfov = room_lines.level_plan(big_w, big_h, HFOV, 17.7)
        level = room_lines.make_room_lines(gw, gh, ghfov, 0.0, 0.0, **dict(ROOM, line_w=6))
        out = room_lines.tilt_from_level(level, W, H, HFOV, 17.7)
        direct = room_lines.make_room_lines(W, H, HFOV, 17.7, 0.0, **ROOM)
        self.assertEqual(out.size, (W, H))
        self.assertLess(_stray_fraction(direct, out), 0.05)
        self.assertLess(_stray_fraction(out, direct), 0.05)

    def test_follows_api_rescaling(self):
        level = _level_scaffold(17.7)
        half = level.resize((level.width // 2, level.height // 2), Image.LANCZOS)
        tilted = room_lines.tilt_from_level(half, W, H, HFOV, 17.7)
        direct = room_lines.make_room_lines(W, H, HFOV, 17.7, 0.0, **ROOM)
        self.assertEqual(tilted.size, (W, H))
        self.assertLess(_stray_fraction(direct, tilted, tol_px=3), 0.05)


class TestFaces(unittest.TestCase):
    def test_faces_tile_the_picture(self):
        """5 つの面は、画面のどの点もちょうど 1 回ずつ覆う(ねじれ・欠けが無い)。"""
        import cv2
        for pitch, yaw in ((0, 0), (23, 2), (-15, 30), (11, -40)):
            n = np.zeros((450, 800), np.uint8)
            for pts in room_lines.room_faces(800, 450, 76, pitch, yaw, 3.6, 3.0, 4.2, 1.15).values():
                m = np.zeros_like(n)
                cv2.fillPoly(m, [np.clip(np.round(pts), -1e6, 1e6).astype(np.int32)], 1)
                n += m
            self.assertGreater((n == 1).mean(), 0.98, (pitch, yaw))


class TestSpot(unittest.TestCase):
    def test_recovers_the_room_from_any_back_corner(self):
        seen = set()
        for hfov, pitch, yaw, (w, h, d, cam) in (
                (75, 0, 0, (3.6, 3.0, 4.2, 1.15)), (76, 11, 9, (4.3, 3.0, 5.0, 1.15)), (95, -12, 25, (2.5, 2.4, 3.1, 1.6)),
                (110, 20, -35, (8.0, 4.5, 6.0, 0.7)), (60, 5, 3, (1.2, 2.2, 9.5, 1.1))):
            view = (1280, 720, hfov, pitch, yaw)
            for name, point in room_lines.room_corners(*view, w, h, d, cam).items():
                x, z = room_lines.spot(view, point, cam - h if name.startswith("ceil") else cam)
                self.assertAlmostEqual(x, w / 2 if name.endswith("right") else -w / 2, places=6, msg=(view, name))
                self.assertAlmostEqual(z, d, places=6, msg=(view, name))
                seen.add(name)
        self.assertEqual(seen, set(room_lines.CORNERS))

    def test_hand_worked_point(self):
        x, z = room_lines.spot((200, 200, 90, 0, 0), (0, 50), -1)       # 左へ 1、上へ 0.5、前へ 1 の視線
        self.assertAlmostEqual(x, -2)
        self.assertAlmostEqual(z, 2)

    def test_rays_that_miss_give_none(self):
        level = (200, 200, 90, 0, 0)
        self.assertIsNone(room_lines.spot(level, (100, 150), -1))       # 下向きの視線は天井に当たらない
        self.assertIsNone(room_lines.spot(level, (100, 50), 1))         # 上向きの視線は床に当たらない
        self.assertIsNone(room_lines.spot(level, (100, 100), 1))        # 水平
        self.assertIsNone(room_lines.spot((200, 200, 90, 0, 60), (200, 50), -1))     # 当たるが、奥の壁とは逆の側


class TestDrawOrder(unittest.TestCase):
    def test_shelf_covers_what_is_on_it_when_seen_from_below(self):
        shelf, on_it = (-1.7, -0.75, 0.0, 2.25, 3.8, 4.2), (-1.62, -1.25, 2.25, 2.55, 3.85, 4.15)
        self.assertEqual(room_lines.draw_order([shelf, on_it], 0.7), [1, 0])     # 見上げる: 棚が手前
        self.assertEqual(room_lines.draw_order([shelf, on_it], 2.4), [0, 1])     # 見下ろす: 物が手前
        desk = (-1.6, 1.2, 0.0, 0.72, 3.0, 3.6)
        self.assertEqual(room_lines.draw_order([desk, shelf, on_it], 0.7), [2, 1, 0])   # 近い机がいちばん手前


if __name__ == "__main__":
    unittest.main()
