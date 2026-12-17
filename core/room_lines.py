#!/usr/bin/env python3
"""
room_lines.py
------------------------------------------------------------
「空っぽの部屋」を指定した角度で描き、稜線(ワイヤーフレーム)の足場として
出力するスクリプト。黒地に白い線で、部屋(直方体シェル)の12辺だけを描く。

- 写真からの角度推定は不要。角度はパラメータで自分で決める。
- これを画像生成API(例: Stability の Control:Structure)に「足場」として
  そのまま送ると、AIが角度を守ったまま別の部屋を描いてくれる。線は最終画像
  には残らず内装に置き換わる(=足場は撤去される)。
- GPU不要・numpy/Pillowのみ。ふつうの PC の CPU で数秒。

なぜ深度(room_depth.py)ではなく線か:
  Phase 0 の実測で、2点透視(yaw≠0)では深度足場が frontal に崩れ角度が消える一方、
  同じジオメトリを鮮明な線で与えると2点透視が保たれた。Control:Structure は
  くっきりした構造エッジに反応するため。深度は1点透視向けに room_depth.py に残す。

カメラ座標は room_depth.py と同一規約: x=右, y=下, z=前方(視線)。カメラは原点、
部屋の面は world 軸整列、視線を R=Ry@Rx で回す。yaw≠0 で2点透視になる。

使い方:
    python core/room_lines.py --out room.png
    python core/room_lines.py --hfov 80 --pitch -8 --yaw 0  --out room.png
    python core/room_lines.py --hfov 80 --pitch -8 --yaw 22 --out room.png
"""
import argparse, math
import numpy as np
from PIL import Image, ImageDraw


# --- 「水平で生成 → 射影変換で pitch を付ける」経路 ---------------------------
# 実測: 生成AIは足場がどうであれ水平カメラの絵を描く(見上げ/見下ろしを戻し、
# 縦線も垂直に描き直す)。そこで水平(pitch=0)の足場で広めに生成し、pitch は
# あとから射影変換で付ける。同じ位置でカメラの向きだけ変えた絵は、射影変換で
# 厳密に作れる(奥行き情報は不要)。

def _tilt_matrix(pitch_deg):
    """水平カメラ座標 → pitch だけ傾けたカメラ座標(x=右, y=下, z=前方)。"""
    t = math.radians(pitch_deg)
    return np.array([[1, 0, 0],
                     [0, math.cos(t), math.sin(t)],
                     [0, -math.sin(t), math.cos(t)]])


def level_plan(width, height, hfov_deg, pitch_deg, max_pixels=9_437_184, margin=1.03):
    """目的の画角(width x height, hfov, pitch)を欠けなく覆う「水平カメラ」の
    キャンバスを決め、(幅, 高さ, hfov) を返す。地平線は上下中央に来る。

    max_pixels は Stability の総画素上限。margin は端の欠け防止の余白。"""
    f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    to_level = _tilt_matrix(pitch_deg).T
    rays = [to_level @ np.array([sx * width / 2.0, sy * height / 2.0, f])
            for sx in (-1, 1) for sy in (-1, 1)]          # 目的画角の四隅の視線
    if min(r[2] for r in rays) > 1e-6:
        ax = margin * max(abs(r[0] / r[2]) for r in rays)
        ay = margin * max(abs(r[1] / r[2]) for r in rays)
    if min(r[2] for r in rays) <= 1e-6 or ay / ax > 2.5:   # 2.5 = API の縦横比上限
        raise ValueError(f"pitch {pitch_deg:+.1f}度 は極端すぎて、水平の絵から作れません。"
                         "--pitch で常識的な値(概ね -20〜+25度)を指定してください。")
    gw, gh = float(width), width * ay / ax
    s = min(1.0, math.sqrt(max_pixels / (gw * gh)))
    return int(gw * s), int(gh * s), math.degrees(2.0 * math.atan(ax))


def tilt_from_level(img, width, height, hfov_deg, pitch_deg):
    """level_plan のキャンバスで生成した水平カメラの画像 img を、pitch だけ傾けた
    目的の画角(width x height, hfov)の見え方へ射影変換する。API が拡大縮小して
    返していても、縦横比が同じなら追従する。"""
    _, _, level_hfov = level_plan(width, height, hfov_deg, pitch_deg)
    f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    fs = (img.width / 2.0) / math.tan(math.radians(level_hfov) / 2.0)
    Kt = np.array([[f, 0, width / 2.0], [0, f, height / 2.0], [0, 0, 1.0]])
    Ks = np.array([[fs, 0, img.width / 2.0], [0, fs, img.height / 2.0], [0, 0, 1.0]])
    Hm = Ks @ _tilt_matrix(pitch_deg).T @ np.linalg.inv(Kt)   # 出力画素 → 入力画素
    Hm = Hm / Hm[2, 2]
    return img.transform((width, height), Image.Transform.PERSPECTIVE,
                         tuple(Hm.flatten()[:8]), Image.Resampling.BICUBIC)


def _turn(pitch_deg, yaw_deg):
    """カメラの向き R=Ry@Rx(camera -> world。pitch=見上げ/見下ろし, yaw=左右の振り)。room_depth.py と同一。"""
    p, y = math.radians(pitch_deg), math.radians(yaw_deg)
    Rx = np.array([[1, 0, 0],
                   [0, math.cos(p), -math.sin(p)],
                   [0, math.sin(p),  math.cos(p)]])
    Ry = np.array([[ math.cos(y), 0, math.sin(y)],
                   [0, 1, 0],
                   [-math.sin(y), 0, math.cos(y)]])
    return Ry @ Rx


def room_edges(width, height, hfov_deg, pitch_deg, yaw_deg,
               room_w, room_h, room_d, cam_height):
    """部屋(直方体シェル)の12辺。カメラ原点を内部に置く。y下向きなので床は +、天井は -。
    room_depth.py と同じ座標定義に揃える。"""
    return box_edges((width, height, hfov_deg, pitch_deg, yaw_deg),
                     (-room_w / 2.0, +room_w / 2.0), (+cam_height, +cam_height - room_h), (0.0, room_d))


def box_edges(view, xs, ys, zs):
    """直方体の12辺を forward 投影し、near-plane クリップした線分を
    {(頂点, 頂点): ((x1,y1),(x2,y2))} で返す(画素)。頂点は (左右, 下/上, 手前/奥) の 0/1。
    view は (幅, 高さ, hfov, pitch, yaw)。"""
    width, height, hfov_deg, pitch_deg, yaw_deg = view
    cx, cy = width / 2.0, height / 2.0
    f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    Rt = _turn(pitch_deg, yaw_deg).T        # world -> camera(投影用)

    # 8頂点を (i,j,k) で持つ。i:x, j:y, k:z の 0/1。
    verts = {(i, j, k): np.array([xs[i], ys[j], zs[k]], dtype=float)
             for i in range(2) for j in range(2) for k in range(2)}

    # 12辺 = 1軸だけ 0→1 で変わる頂点対。重複しないよう集合で作る。
    edges = set()
    for i in range(2):
        for j in range(2):
            for k in range(2):
                if i == 0: edges.add(((0, j, k), (1, j, k)))
                if j == 0: edges.add(((i, 0, k), (i, 1, k)))
                if k == 0: edges.add(((i, j, 0), (i, j, 1)))

    segs = {}
    eps = 1e-3

    def project(c):
        """カメラ座標 c=(x,y,z) を画素へ。z>0 前提(呼ぶ前にクリップ済み)。"""
        return (cx + f * c[0] / c[2], cy + f * c[1] / c[2])

    for a, b in edges:
        ca, cb = Rt @ verts[a], Rt @ verts[b]
        za, zb = ca[2], cb[2]
        if za <= eps and zb <= eps:
            continue                       # 両端ともカメラ後方 → 描かない
        # 片端が後方なら near-plane(z=eps)まで切り詰める
        if za <= eps:
            ca = ca + (eps - za) / (zb - za) * (cb - ca)
        elif zb <= eps:
            cb = cb + (eps - zb) / (za - zb) * (ca - cb)
        segs[a, b] = (project(ca), project(cb))
    return segs


def spot(view, point, y):
    """box_edges の逆: 画素 point を通る視線が、高さ y の水平面(y 下向き。床は +、天井は -)に当たる所の
    (左右 x, 奥行き z)。カメラの前で当たらなければ None。"""
    width, height, hfov_deg, pitch_deg, yaw_deg = view
    f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    ray = _turn(pitch_deg, yaw_deg) @ np.array([point[0] - width / 2.0, point[1] - height / 2.0, f])
    if ray[1] * y <= 0 or ray[2] <= 0:
        return None
    return float(y / ray[1] * ray[0]), float(y / ray[1] * ray[2])


def room_segments(*args):
    """room_edges の線分だけの一覧。足場と、画面版(app.py)の重ね表示の両方で使う。"""
    return list(room_edges(*args).values())


FACES = {"floor": (1, 0), "ceil": (1, 1), "left": (0, 0), "right": (0, 1), "back": (2, 1)}


def room_faces(*args):
    """床・天井・左・右・奥の面を {名前: [(x,y), ...]} で返す(画素)。画面版の見本用。
    面は凸なので、その面の辺の端点を重心のまわりに並べれば多角形になる。"""
    return _faces(room_edges(*args), FACES)


CORNERS = {"floor-left": (0, 0), "floor-right": (1, 0), "ceil-left": (0, 1), "ceil-right": (1, 1)}


def room_corners(*args):
    """奥の壁の角のうち、絵の中に入るものを {名前: (x,y)} で返す(画素)。"""
    width, height = args[:2]
    edges = room_edges(*args)
    ends = {name: edges[(i, 0, 1), (i, 1, 1)][j] for name, (i, j) in CORNERS.items() if ((i, 0, 1), (i, 1, 1)) in edges}
    return {name: p for name, p in ends.items() if 0 <= p[0] <= width and 0 <= p[1] <= height}


def block_faces(view, cam_height, x0, x1, h0, h1, z0, z1):
    """部屋に置いた直方体(h は床からの高さ)の、カメラから見える面を {名前: 多角形} で返す。"""
    names = {"front": (2, 0)}
    if h1 < cam_height:
        names["top"] = (1, 1)
    if h0 > cam_height:
        names["under"] = (1, 0)
    if x0 > 0:
        names["side"] = (0, 0)
    if x1 < 0:
        names["side"] = (0, 1)
    return _faces(box_edges(view, (x0, x1), (cam_height - h0, cam_height - h1), (z0, z1)), names)


def draw_order(boxes, cam_height):
    """直方体(block_faces と同じ 6 つの数)を、奥から手前へ描く順に並べた番号。
    レンズより高い棚では、載っている物より棚が手前になる。"""
    eye = (0.0, cam_height, 0.0)

    def hides(a, b):
        """a が b を隠しうるか。間に仕切りの面があり、レンズが b の側にあれば隠せない。"""
        return not any((a[i] >= b[i + 1] - 1e-9 and e <= a[i]) or (a[i + 1] <= b[i] + 1e-9 and e >= a[i + 1])
                       for i, e in zip((0, 2, 4), eye))
    left, order = list(range(len(boxes))), []
    while left:                                     # 残りのどれも隠さないもの = いちばん奥
        back = next((i for i in left if not any(hides(boxes[i], boxes[j]) for j in left if j != i)), left[0])
        left.remove(back)
        order.append(back)
    return order


def _faces(edges, names):
    out = {}
    for name, (axis, side) in names.items():
        pts = [p for (a, b), seg in edges.items() if a[axis] == b[axis] == side for p in seg]
        if pts:
            cx, cy = np.mean(pts, axis=0)
            out[name] = sorted(set(pts), key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    return out


def make_room_lines(width, height, hfov_deg, pitch_deg, yaw_deg,
                    room_w, room_h, room_d, cam_height, line_w=4):
    """部屋の12辺を描く。戻り値は L(グレースケール) の PIL.Image(黒地・白線)。"""
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    for a, b in room_segments(width, height, hfov_deg, pitch_deg, yaw_deg,
                              room_w, room_h, room_d, cam_height):
        draw.line([a, b], fill=255, width=line_w)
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
    ap.add_argument("--line_w", type=int, default=4, help="線の太さ(px)")
    ap.add_argument("--out", default="room.png")
    a = ap.parse_args()

    img = make_room_lines(a.width, a.height, a.hfov, a.pitch, a.yaw,
                          a.room_w, a.room_h, a.room_d, a.cam_height, a.line_w)
    img.save(a.out)
    print(f"saved: {a.out}  ({a.width}x{a.height}, hfov={a.hfov}, "
          f"pitch={a.pitch}, yaw={a.yaw}, line_w={a.line_w})")


if __name__ == "__main__":
    main()
