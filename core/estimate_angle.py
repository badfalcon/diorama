#!/usr/bin/env python3
"""
estimate_angle.py
------------------------------------------------------------
参照写真（部屋の写真）から、実カメラの角度（hfov・pitch・yaw）を推定する。
古典的コンピュータビジョン: 直線検出 → 「水平に置かれたカメラ(roll=0)で、直交する
3 方向の線でできた部屋を撮った」と仮定し、線を最も多く説明する hfov・pitch・yaw を
総当たりで探す。推定した角度は room_lines.py に渡して「同じ撮られ方」の線足場を組む。

方針:
- 依存は opencv-python のみ（contrib 不使用）。直線検出は LSD→HoughLinesP。
- 推定は完全ローカル(CPU)。参照写真のピクセルは API へ送らない（モードA）。
- 推定は"壊れうる部品"。全角度に手動オーバーライドを用意し、失敗時は手動値に
  フォールバックする。

座標規約は room_lines.py / room_depth.py と一致: x=右, y=下, z=前方(視線)。
"""
import math
import os
import sys
import numpy as np

# 隣の room_lines・generate を読めるように。インストール版の Python(embeddable)は、スクリプトの場所を探さない
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ターゲットは Windows。既定コンソール(cp932)で ✓/→ 等により
# UnicodeEncodeError で落ちないよう標準出力を UTF-8 に統一。
import sys as _sys
for _s in (_sys.stdout, _sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# --------------------------------------------------------------------------- #
#  幾何コア（numpy/math のみ。cv2 非依存でユニットテストできる）
# --------------------------------------------------------------------------- #
def read_image(path):
    """画像を読む(読めなければ None)。cv2.imread は日本語のパスを開けない。"""
    import cv2
    try:
        data = np.fromfile(path, np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def write_image(path, img):
    """画像を保存する。形式は拡張子で決まる。"""
    import cv2
    import os
    ok, data = cv2.imencode(os.path.splitext(path)[1], img)
    if not ok:
        raise ValueError(f"画像を保存できません: {path}")
    data.tofile(path)


def assess_plausibility(pitch, roll, hfov):
    """推定角度が物理的に妥当か検査し、(ok, 警告リスト) を返す。
    webカメラ/室内の常識的範囲を外れる値は「推定が壊れているサイン」。
    - |roll| が大きい: 垂直VPが傾き pitch も信用できない(水平な部屋のはず)。
    - |pitch| が極端: 天井/人物などの誤検出で過大になりがち。
    """
    warns = []
    if roll is not None and abs(roll) > 6.0:
        warns.append(f"roll {roll:+.1f}度: カメラが横に傾き、垂直VPが不安定です"
                     "(pitchも信用できません)。水平な部屋なら推定を誤っています。")
    if pitch is not None and abs(pitch) > 30.0:
        warns.append(f"pitch {pitch:+.1f}度: 極端です。天井や人物の線を拾った"
                     "誤検出の可能性が高い(webカメラは概ね-20〜+25度)。")
    if hfov is not None and not (40 <= hfov <= 120):
        warns.append(f"hfov {hfov:.0f}度: 常識的な画角(40〜120)を外れています。")
    return (len(warns) == 0), warns


def guide_is_degenerate(img, min_coverage=0.30):
    """組んだ線足場が「ほぼ空/画面外に飛んでいる」かを判定する。極端な推定角度を
    そのまま生成に送って崩壊させる事故を防ぐ最終セーフティネット。
    白線の外接矩形が画像の min_coverage 未満しか覆わなければ degenerate。"""
    a = np.asarray(img.convert("L") if hasattr(img, "convert") else img)
    ys, xs = np.where(a > 128)
    if len(xs) == 0:
        return True
    cover = ((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)) / (a.shape[0] * a.shape[1])
    return cover < min_coverage


MAX_LINES = 250        # 長い線ほど当てになるので上位だけ使う(計算量も抑える)
HFOV_RANGE = (44, 120)
# 足場の部屋の幅・高さ・奥行き・カメラ高(m)。小さめにする: 生成は足場の箱より小さい部屋を
# 描きがちで、箱が大きいと余った線が継ぎ目や照明として残る(実測)。
LEVEL_ROOM = (3.6, 3.0, 4.2, 1.15)
MATCH_OK = 0.85        # 生成した絵の一致度がこれ以上なら角度は合っているとみなす(実測)
MIN_SUPPORT = 0.25     # これ未満しか説明できないなら、部屋の線が写っていない


def _lines(segs, W, H):
    """線分 Nx4 → (中点 m, 単位向き d, 長さ w)。座標は画像中心が原点、半幅が 1。"""
    s = np.asarray(segs, float).reshape(-1, 4)
    v = s[:, 2:] - s[:, :2]
    n = np.hypot(v[:, 0], v[:, 1])
    k = np.argsort(-n, kind="stable")[:MAX_LINES]
    k = k[n[k] > 1e-6]
    m = ((s[k, :2] + s[k, 2:]) / 2.0 - [W / 2.0, H / 2.0]) / (W / 2.0)
    return m, v[k] / n[k, None], n[k]


def _support(L, hfov, P, Y, thr):
    """pitch 候補 P × yaw 候補 Y の表で、「部屋の3方向(奥行き・横・縦)のどれかの
    消失点を向いている線」の長さの割合(0〜1)を返す。thr は許す角度のずれ(rad)。"""
    m, d, w = L
    F = 1.0 / math.tan(math.radians(hfov) / 2.0)
    p, y = np.radians(P)[:, None, None], np.radians(Y)[None, :, None]
    best = 0.0
    # 各軸のカメラ座標での向き(R^T の列。room_lines と同じ R = Ry @ Rx)
    for X, Yc, Z in ((-np.sin(y), np.sin(p) * np.cos(y), np.cos(p) * np.cos(y)),
                     (np.cos(y), np.sin(p) * np.sin(y), np.cos(p) * np.sin(y)),
                     (0.0, np.cos(p), -np.sin(p))):
        tx, ty = F * X - m[:, 0] * Z, F * Yc - m[:, 1] * Z     # 中点 → 消失点
        sin = np.abs(d[:, 0] * ty - d[:, 1] * tx) / (np.hypot(tx, ty) + 1e-9)
        best = np.maximum(best, np.clip(1.0 - (sin / thr) ** 2, 0.0, None))
    return (best * w).sum(-1) / w.sum()


def _solve(L, hfov, pitch=None, yaw=None):
    """hfov を決めたときの最良の (支持率, pitch, yaw)。粗く探してから細かく詰める。"""
    P = np.arange(-35.0, 35.1, 1.0) if pitch is None else np.array([pitch])
    Y = np.arange(-44.0, 45.1, 2.0) if yaw is None else np.array([yaw])
    for thr in (0.04, 0.02):
        s = _support(L, hfov, P, Y, thr)
        i, j = np.unravel_index(s.argmax(), s.shape)
        top = float(s[i, j]), float(P[i]), float(Y[j])
        if pitch is None:
            P = P[i] + np.arange(-2.0, 2.01, 0.25)
        if yaw is None:
            Y = Y[j] + np.arange(-3.0, 3.01, 0.5)
    return top


def _roll(L, hfov, pitch, yaw):
    """写真の傾き(度)。求めた角度のまま線を回し、いちばん合う傾きを返す(点検用)。"""
    m, d, w = L
    def sup(r):
        t = math.radians(r)
        R = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
        return _support((m @ R, d @ R, w), hfov, [pitch], [yaw], 0.02)[0, 0]
    return float(max(np.arange(-12.0, 12.1, 0.5), key=lambda r: (sup(r), -abs(r))))


# --------------------------------------------------------------------------- #
#  統合: セグメント群 → 角度
# --------------------------------------------------------------------------- #
def estimate_from_segments(segs, W, H, hfov=None, pitch=None, yaw=None):
    """線分群から hfov/pitch/yaw を推定して dict で返す。手で与えた角度は固定し、
    残りをそれに合わせて解く。hfov が決まらないとき(直線不足・正面のシーン)は
    hfov=None・confidence='degenerate'。"""
    L = _lines(segs, W, H)
    res = dict(W=W, H=H, n_lines=len(L[2]), support=0.0, hfov=hfov, focal=None,
               pitch=pitch or 0.0, yaw=yaw or 0.0, roll=0.0,
               confidence="degenerate", note="")
    sup, rival = 0.0, 0.0
    if len(L[2]) >= 8:
        tries = {h: _solve(L, h, pitch, yaw)
                 for h in ([hfov] if hfov is not None else range(HFOV_RANGE[0], HFOV_RANGE[1] + 1, 2))}
        top = max(tries, key=lambda h: tries[h][0])
        if hfov is None:
            tries.update({h: _solve(L, h, pitch, yaw) for h in (top - 1, top - 0.5, top + 0.5, top + 1)})
            top = max(tries, key=lambda h: tries[h][0])
        sup = tries[top][0]
        # かけ離れた画角でも同じくらい説明できるなら、画角は決まっていない
        rival = max((t[0] for h, t in tries.items() if abs(h - top) > 8), default=0.0) / max(sup, 1e-9)

    if sup < MIN_SUPPORT:
        res["note"] = ("部屋の直線(床・壁・天井の境目など)が足りず、角度を推定できません。"
                       "部屋が広く写った写真を使うか、--hfov/--pitch/--yaw で指定してください。")
    elif rival > 0.98 or (hfov is None and not HFOV_RANGE[0] < top < HFOV_RANGE[1]):
        res["note"] = ("正面/平行なシーンのため1枚からFOV(hfov)を幾何的に復元できません。"
                       "webカメラの型番の画角(ノート70〜78/広角85〜100)を --hfov で指定してください。")
    else:
        res.update(hfov=float(top), pitch=tries[top][1], yaw=tries[top][2],
                   confidence=("high" if sup >= 0.35 and rival < 0.97 else "medium"))
        res["roll"] = _roll(L, top, res["pitch"], res["yaw"])
    res["support"] = sup
    if res["hfov"] is not None:
        res["focal"] = (W / 2.0) / math.tan(math.radians(res["hfov"]) / 2.0)

    # 妥当性ガード: ありえない角度は high 確度のまま採用せず、警告して降格する。
    res["plausible"], res["warnings"] = assess_plausibility(
        res["pitch"], res["roll"], res["hfov"])
    if not res["plausible"] and res["confidence"] in ("high", "medium"):
        res["confidence"] = "low"
    return res


def match_from_segments(segs, W, H, hfov, pitch, yaw):
    """狙った角度で説明できる線の割合 ÷ いちばん都合の良い角度での割合(0〜1)。
    1 に近いほど、狙った角度で撮られたように見える。"""
    L = _lines(segs, W, H)
    if len(L[2]) < 8:
        return 0.0
    here = float(_support(L, hfov, [pitch], [yaw], 0.02)[0, 0])
    best = max(_solve(L, h)[0] for h in range(HFOV_RANGE[0], HFOV_RANGE[1] + 1, 4))
    return here / max(best, here, 1e-9)


def is_mirrored(segs, W, H, hfov, pitch, yaw):
    """生成が部屋の向きを左右逆に描いたか(狙いが斜めのときだけ判定する)。"""
    L = _lines(segs, W, H)
    if abs(yaw) < 5 or len(L[2]) < 8:
        return False
    sup, _, got = _solve(L, hfov, pitch)
    return sup >= MIN_SUPPORT and abs(got) >= 5 and got * yaw < 0


def matching_lines(segs, W, H, hfov, pitch, yaw):
    """写真の中の線のうち、この角度の部屋の線とみなせるものを [(x1,y1,x2,y2), ...] で返す(画素)。
    写真に重ねると実際の角や縁の上に乗り、角度がずれるほど減る。

    途切れた線はつなぎ、縁の両側に出る二重線は 1 本にする。線の向きは検出した向きではなく
    消失点へ向けて引くので、わずかなずれも目で見える。"""
    m, d, n = _lines(segs, W, H)
    n = n / (W / 2.0)
    F = 1.0 / math.tan(math.radians(hfov) / 2.0)
    (sp, cp), (sy, cy) = ((math.sin(t), math.cos(t)) for t in (math.radians(pitch), math.radians(yaw)))
    out = []
    # 各軸のカメラ座標での向き(_support と同じ)
    for X, Y, Z in ((-sy, sp * cy, cp * cy), (cy, sp * sy, cp * sy), (0.0, cp, -sp)):
        to = np.c_[F * X - m[:, 0] * Z, F * Y - m[:, 1] * Z]
        to /= np.hypot(*to.T)[:, None] + 1e-9
        left = np.abs(d[:, 0] * to[:, 1] - d[:, 1] * to[:, 0]) < 0.025
        for i in range(len(n)):                      # 長い線から順に、同じ線上の仲間を集める
            if not left[i]:
                continue
            e, side = to[i], np.array([-to[i, 1], to[i, 0]])
            same = left & (np.abs((m - m[i]) @ side) < 0.012)
            left &= ~same
            at = (m[same] - m[i]) @ e
            run = None
            for a, b in sorted(zip(at - n[same] / 2, at + n[same] / 2)) + [(9e9, 9e9)]:
                if run and a - run[1] < 0.08:        # 途切れが短ければつなぐ
                    run[1] = max(run[1], b)
                    continue
                if run and run[1] - run[0] > 0.08:
                    p = np.array([m[i] + e * t for t in run]) * W / 2 + [W / 2, H / 2]
                    out.append(tuple(p.ravel()))
                run = [a, b]
    return out


# --------------------------------------------------------------------------- #
#  画像経路（cv2 は遅延import。幾何コアのテストは cv2 無しで回るように）
# --------------------------------------------------------------------------- #
def detect_segments(gray, min_len):
    """グレースケール画像から線分 Nx4 を検出。LSD → HoughLinesP フォールバック
    (opencv-python 標準のみ。contrib の FastLineDetector は使わない)。"""
    import cv2
    try:
        lsd = cv2.createLineSegmentDetector()
        lines = lsd.detect(gray)[0]
        if lines is not None and len(lines):
            return lines.reshape(-1, 4)
    except Exception:
        pass
    edges = cv2.Canny(gray, 60, 180)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, 80,
                            minLineLength=int(min_len), maxLineGap=10)
    return lines.reshape(-1, 4) if lines is not None else np.empty((0, 4))


def _segments(img):
    """画像(グレースケール or BGR の numpy)→ (線分, 幅, 高さ)。"""
    import cv2
    arr = np.asarray(img)
    gray = arr if arr.ndim == 2 else cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    gray = cv2.createCLAHE(2.0, (8, 8)).apply(gray)
    H, W = gray.shape[:2]
    return detect_segments(gray, min_len=max(25, 0.03 * max(W, H))), W, H


def estimate(img, hfov_override=None, pitch_override=None, yaw_override=None):
    """画像から角度を推定。手動オーバーライドが与えられた項目は固定し、残りを解く
    (推定は壊れうる部品→手動フォールバック)。"""
    segs, W, H = _segments(img)
    return estimate_from_segments(segs, W, H, hfov_override, pitch_override, yaw_override)


def save_debug_overlay(gray, path):
    """検出線を重ねたデバッグ画像を保存(推定の当たりを目視確認する用)。"""
    import cv2
    H, W = gray.shape[:2]
    vis = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    segs = detect_segments(gray, min_len=max(25, 0.03 * max(W, H)))
    for x1, y1, x2, y2 in segs:
        cv2.line(vis, (int(x1), int(y1)), (int(x2), int(y2)), (60, 220, 60), 2)
    write_image(path, vis)


# --------------------------------------------------------------------------- #
#  CLI
# --------------------------------------------------------------------------- #
def main():
    import argparse
    import cv2
    p = argparse.ArgumentParser(
        description="参照写真からカメラ角度(hfov/pitch/yaw)を推定し、"
                    "任意で線足場を組んで背景生成まで通す(モードA)。")
    p.add_argument("--image", required=True, help="部屋の参照写真(人物が大きく写らないもの)")
    # 手動オーバーライド(推定は壊れうる部品。いつでも手で上書き可)
    p.add_argument("--hfov", type=float, default=None, help="画角を手動指定/フォールバック")
    p.add_argument("--pitch", type=float, default=None, help="pitchを手動指定")
    p.add_argument("--yaw", type=float, default=None, help="yawを手動指定")
    p.add_argument("--debug-out", default="estimate_debug.png", help="検出線の重畳画像")
    # 生成(--generate 時のみ)。足場の寸法は1枚から復元不能なので既定＋手動。
    p.add_argument("--generate", action="store_true", help="推定角度で足場を組み生成まで実行")
    p.add_argument("--prompt", default=None, help="生成プロンプト(--generate時に必須)")
    p.add_argument("--strength", type=float, default=0.7)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--room_w", type=float, default=LEVEL_ROOM[0], help="部屋の幅(m)")
    p.add_argument("--room_h", type=float, default=LEVEL_ROOM[1], help="部屋の高さ(m)")
    p.add_argument("--room_d", type=float, default=LEVEL_ROOM[2], help="部屋の奥行き(m)")
    p.add_argument("--cam_height", type=float, default=LEVEL_ROOM[3], help="カメラの高さ(m)")
    p.add_argument("--line_w", type=int, default=4)
    p.add_argument("--guide-out", default="guide.png", help="生成した線足場の保存先")
    p.add_argument("--out", default="result.png")
    p.add_argument("--out-width", type=int, default=1920,
                   help="出力幅(px)。高さは写真の縦横比に合わせる。"
                        "写真より大きくはしない(既定 1920 = Meet 向け)")
    a = p.parse_args()

    import os
    img = read_image(a.image)
    if img is None:
        raise SystemExit(f"✗ 画像を読めません: {a.image}")

    r = estimate(img, hfov_override=a.hfov, pitch_override=a.pitch, yaw_override=a.yaw)
    H, W = img.shape[:2]

    print("\n角度推定")
    print(f"  画像            {W}x{H}   線: {r['n_lines']}   説明できた線: {r['support']:.0%}")
    print(f"  確度            {r['confidence']}")
    if r["hfov"] is not None:
        print(f"  hfov            {r['hfov']:.1f} 度   (focal {r['focal']:.0f}px)"
              if r["focal"] else f"  hfov            {r['hfov']:.1f} 度 (手動)")
    else:
        print("  hfov            --（復元不能）")
    print(f"  pitch           {r['pitch']:+.1f} 度   yaw {r['yaw']:+.1f} 度   roll {r['roll']:+.1f} 度")
    if r["note"]:
        print(f"  note            {r['note']}")
    for w in r["warnings"]:
        print(f"  [warn] {w}")
    if not r["plausible"]:
        print("  → 推定が不確かです。原因は「部屋の床/壁より天井や人物の線を拾った」など。"
              "床/壁が写った部屋写真を使うか、--hfov/--pitch/--yaw で手動指定してください。")
    try:
        save_debug_overlay(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), a.debug_out)
        print(f"  デバッグ重畳    {a.debug_out}")
    except Exception as e:
        print(f"  [warn] デバッグ重畳の保存に失敗: {e}")

    hfov = r["hfov"]
    if hfov is None:
        print("\n進めるには hfov が要ります。webカメラの画角で再実行してください。例: --hfov 75")
        if not a.generate:
            return
        raise SystemExit("✗ hfov 無しでは生成しません。--hfov <度> を足してください。")

    print(f"\n使用角度: --hfov {hfov:.1f} --pitch {r['pitch']:.1f} --yaw {r['yaw']:.1f}")
    if not a.generate:
        print("→ 生成まで通すには --generate --prompt \"...\" を付けてください。")
        return

    if not a.prompt:
        raise SystemExit("✗ --generate には --prompt が必要です。")

    # ガード1: 推定が不確かで、かつ手動指定もないなら、崩れた生成に走らせない。
    manual_given = any(v is not None for v in (a.hfov, a.pitch, a.yaw))
    if not r["plausible"] and not manual_given:
        raise SystemExit(
            "✗ 推定が不確かなので生成を中止しました(上の警告参照)。\n"
            "  対処: 床/壁が写った部屋写真で再実行するか、手動で角度を与えてください。\n"
            f"  例: --hfov {hfov:.0f} --pitch 8 --yaw 0")

    # モードA: 参照写真は送らない。ここで新しい合成足場を組み、それだけを送る。
    import room_lines, generate
    # 生成は見上げ/見下ろしを水平に戻す癖がある。そこで足場は水平(pitch=0)で広めに組み、
    # pitch は生成後に射影変換で付ける。
    try:
        gw, gh, ghfov = room_lines.level_plan(W, H, hfov, r["pitch"])
    except ValueError as e:
        raise SystemExit(f"✗ {e}")
    guide = room_lines.make_room_lines(gw, gh, ghfov, 0.0, r["yaw"],
                                       a.room_w, a.room_h, a.room_d,
                                       a.cam_height, a.line_w)
    guide.save(a.guide_out)
    print(f"線足場を保存: {a.guide_out}  ({gw}x{gh}, hfov {ghfov:.1f}, 水平)")
    # ガード2(最終セーフティネット): 足場がほぼ空/画面外なら API を呼ばない。
    if guide_is_degenerate(guide):
        raise SystemExit(
            "✗ 組んだ線足場がほぼ空/画面外です(角度が極端)。API 呼び出しを中止しました。\n"
            "  --hfov/--pitch/--yaw で手動指定するか、部屋(床/壁)が写った写真を使ってください。")
    if not os.environ.get(generate.KEY_ENV):
        raise SystemExit(f"✗ {generate.KEY_HELP}\n"
                         "  (足場は保存済みなので目視できます)")
    print("Stability Control:Structure(Comfy 経由)で生成中 …")
    content, info = generate.generate_with_retry(
        a.guide_out, a.prompt, strength=a.strength, seed=a.seed)
    if info["status"] != "ok":
        raise SystemExit(f"✗ 生成に失敗しました: {info.get('error') or '安全フィルタに拒否されました(プロンプトを変えてください)'}")
    # 生成した水平の絵は *_level に残し、a.out には pitch を付けた絵を保存する。
    from PIL import Image
    raw = os.path.splitext(a.out)[0] + "_level.png"
    with open(raw, "wb") as f:
        f.write(content)
    # 変換と同時に出力サイズへ落とす(変換→縮小の二度手間で甘くしない)。
    ow = max(1, min(W, a.out_width))
    out_size = [ow, round(H * ow / W)]
    room_lines.tilt_from_level(Image.open(raw), *out_size, hfov, r["pitch"]).save(a.out)
    print(f"  生成した水平の絵: {raw}   出力 {ow}x{out_size[1]}")
    # 出来た絵を測り直し、狙った角度に見えるかを採点する(ローカル処理)。
    target = (hfov, r["pitch"], r["yaw"])
    made = read_image(a.out)
    segs, mw, mh = _segments(made)
    mirrored = is_mirrored(segs, mw, mh, *target)
    if mirrored:   # 足場の部屋は左右対称なので、絵を左右反転すれば狙いの向きになる
        for path in (a.out, raw):
            write_image(path, cv2.flip(read_image(path), 1))
        segs, mw, mh = _segments(cv2.flip(made, 1))
        print("  部屋の向きが左右逆だったので、絵を左右反転しました")
    match = match_from_segments(segs, mw, mh, *target)
    print(f"  角度の一致度    {match:.2f}" + ("" if match >= MATCH_OK else
          "  ← 低め。角度がずれて見えるかもしれません"))
    # 再現用メタ(キーと参照写真の中身は入れない。参照はファイル名のみ)。
    import json
    meta = {"reference": os.path.basename(a.image), "hfov": hfov,
            "pitch": r["pitch"], "yaw": r["yaw"], "confidence": r["confidence"],
            "room": [a.room_w, a.room_h, a.room_d], "cam_height": a.cam_height,
            "line_w": a.line_w,
            "guide_size": [gw, gh], "guide_hfov": ghfov,
            "guide": a.guide_out, "out_size": out_size,
            "guide_kind": "lines", "provider": "comfy", "model": "stability", "control": "structure",
            "prompt": a.prompt, "negative": generate.DEFAULT_NEG,
            "strength": a.strength, "match": round(match, 3), "mirrored": mirrored, **info}
    with open(a.out + ".meta.json", "w", encoding="utf-8") as mf:
        json.dump(meta, mf, ensure_ascii=False, indent=2)
    print(f"✓ 背景を保存: {a.out}")


if __name__ == "__main__":
    main()
