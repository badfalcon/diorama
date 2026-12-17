#!/usr/bin/env python3
"""
room_depth.py
------------------------------------------------------------
「空っぽの部屋」を指定した角度で描き、深度マップ(近い=明るい/遠い=暗い)
として出力するスクリプト。

- 写真からの角度推定は不要。角度はパラメータで自分で決める。
- これを画像生成API(例: Stability の Control:Structure)に「足場」として
  そのまま送ると、AIが角度を守ったまま別の部屋を描いてくれるか検証できる。
- GPU不要・numpy/Pillowのみ。ふつうの PC の CPU で数秒。

使い方:
    python lab/room_depth.py --out room.png
    python lab/room_depth.py --hfov 80 --pitch -8 --yaw 0  --out lab/room_1point.png
    python lab/room_depth.py --hfov 80 --pitch -8 --yaw 22 --out lab/room_2point.png
"""
import argparse, math
import numpy as np
from PIL import Image


def make_room_depth(width, height, hfov_deg, pitch_deg, yaw_deg,
                    room_w, room_h, room_d, cam_height):
    """部屋(直方体シェル)を真っ直ぐなレイで投影し、各画素の距離→深度マップ化。
    カメラ座標: x=右, y=下, z=前方(視線)。"""
    cx, cy = width / 2.0, height / 2.0
    f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)

    # 各画素のレイ方向(回転前)
    us, vs = np.meshgrid(np.arange(width), np.arange(height))
    dirs = np.stack([us - cx, vs - cy, np.full_like(us, f, dtype=float)], -1).astype(float)
    dirs /= np.linalg.norm(dirs, axis=-1, keepdims=True)

    # カメラ回転(pitch=見上げ/見下ろし, yaw=左右の振り)。yaw≠0で2点透視になる。
    p, y = math.radians(pitch_deg), math.radians(yaw_deg)
    Rx = np.array([[1, 0, 0],
                   [0, math.cos(p), -math.sin(p)],
                   [0, math.sin(p),  math.cos(p)]])
    Ry = np.array([[ math.cos(y), 0, math.sin(y)],
                   [0, 1, 0],
                   [-math.sin(y), 0, math.cos(y)]])
    R = Ry @ Rx
    d = dirs @ R.T
    dx, dy, dz = d[..., 0], d[..., 1], d[..., 2]

    # 部屋の各面(カメラ原点を内部に置く)。y下向きなので床は +、天井は -。
    y_floor = +cam_height
    y_ceil  = +cam_height - room_h
    x_left, x_right = -room_w / 2.0, +room_w / 2.0
    z_back = +room_d

    INF = 1e9
    t = np.full((height, width), INF)
    eps = 1e-9

    def consider(t_plane, cond):
        nonlocal t
        valid = (t_plane > 1e-6) & cond & (t_plane < t)
        t[:] = np.where(valid, t_plane, t)

    with np.errstate(divide="ignore", invalid="ignore"):
        # 床
        tf = y_floor / dy
        consider(tf, (dy > eps) & (dx*tf >= x_left) & (dx*tf <= x_right) & (dz*tf >= 0) & (dz*tf <= z_back))
        # 天井
        tc = y_ceil / dy
        consider(tc, (dy < -eps) & (dx*tc >= x_left) & (dx*tc <= x_right) & (dz*tc >= 0) & (dz*tc <= z_back))
        # 左壁
        tl = x_left / dx
        consider(tl, (dx < -eps) & (dy*tl >= y_ceil) & (dy*tl <= y_floor) & (dz*tl >= 0) & (dz*tl <= z_back))
        # 右壁
        tr = x_right / dx
        consider(tr, (dx > eps) & (dy*tr >= y_ceil) & (dy*tr <= y_floor) & (dz*tr >= 0) & (dz*tr <= z_back))
        # 奥壁
        tb = z_back / dz
        consider(tb, (dz > eps) & (dx*tb >= x_left) & (dx*tb <= x_right) & (dy*tb >= y_ceil) & (dy*tb <= y_floor))

    t_fin = np.where(t >= INF, np.nan, t)
    vmin, vmax = np.nanmin(t_fin), np.nanmax(t_fin)
    norm = (t_fin - vmin) / (vmax - vmin + 1e-9)
    near_bright = (1.0 - norm) * 255.0           # 近い=明るい
    img = np.where(np.isnan(t_fin), 0, near_bright).astype(np.uint8)
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--hfov", type=float, default=80.0, help="水平画角(度)。大きいほど広角")
    ap.add_argument("--pitch", type=float, default=-6.0, help="見下ろし(マイナス)/見上げ(プラス)")
    ap.add_argument("--yaw", type=float, default=0.0, help="0=1点透視, 数値を入れると2点透視")
    ap.add_argument("--room_w", type=float, default=6.0)
    ap.add_argument("--room_h", type=float, default=3.0)
    ap.add_argument("--room_d", type=float, default=7.0)
    ap.add_argument("--cam_height", type=float, default=1.2)
    ap.add_argument("--out", default="room.png")
    a = ap.parse_args()

    img = make_room_depth(a.width, a.height, a.hfov, a.pitch, a.yaw,
                          a.room_w, a.room_h, a.room_d, a.cam_height)
    Image.fromarray(img, mode="L").save(a.out)
    print(f"saved: {a.out}  ({a.width}x{a.height}, hfov={a.hfov}, pitch={a.pitch}, yaw={a.yaw})")


if __name__ == "__main__":
    main()
