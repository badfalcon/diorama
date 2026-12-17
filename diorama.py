"""いちばん簡単な入口: カメラで部屋を 1 枚撮る → Meet 用背景の候補を数枚。

  python diorama.py                      # その場でカメラから撮って作る
  python diorama.py --n 0                # 撮影と推定だけ(生成しない・無料)
  python diorama.py --image camera.jpg   # 撮影せず、手持ちの写真を使う
  python diorama.py --prompt "modern living room, sofa, evening light, photographic"

候補は backgrounds/ に保存されるので、気に入った 1 枚を Meet の背景に設定する。
中身は core/estimate_angle.py --generate を
枚数ぶん呼ぶだけ(生成は 1 枚ごとに課金。一時的な失敗だけ 2 回まで再試行する)。
最後に、角度がよく合っている順に並べて表示する。
ここに無い引数(--hfov / --pitch / --yaw / --room_w など)は estimate_angle.py へそのまま渡す。
"""
import argparse
import json
import os
import subprocess
import sys
import time

CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core")
sys.path.insert(0, CORE)

# 既定コンソール(cp932)が ✓ / ✗ を出せずに落ちるのを防ぐ(他のスクリプトと同じ)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_PROMPT = ("cozy scandinavian home office interior, wooden floor, plants, desk, "
                  "soft daylight, photographic, wide angle")


CAMERA_HELP = ("Meet など他のアプリがカメラを使っていれば閉じてください。"
               "カメラが複数あるときは番号を変えてください。")


def open_camera(index):
    """カメラを開いて返す。対応していない解像度なら、カメラが近いものを選ぶ。"""
    import cv2
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))   # 高解像度に必要
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 2560)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1440)
    return cap


def save_photo(frame, path):
    """撮った絵を点検して保存する。使えなければ ValueError。"""
    import estimate_angle
    if frame is None:
        raise ValueError("カメラから撮れませんでした。" + CAMERA_HELP)
    if frame.mean() < 8:
        raise ValueError("撮った絵が真っ暗です。カメラのシャッター(カバー)と部屋の明かりを確かめてください。")
    try:
        estimate_angle.write_image(path, frame)
    except OSError:
        raise ValueError(f"写真を保存できません: {path}")


def capture(path, index=0, wait=5):
    """カメラ index の絵を wait 秒後に 1 枚撮って path に保存する(PC の外には出さない)。"""
    cap = open_camera(index)
    try:
        print(f"{wait} 秒後に撮影します。カメラに写らない位置へ移動してください …", flush=True)
        frame, end = None, time.monotonic() + wait
        while cap.isOpened():          # 待つ間も読み続けて、明るさの自動調整を落ち着かせる
            ok, frame = cap.read()
            if not ok or time.monotonic() >= end:
                break
    finally:
        cap.release()
    try:
        save_photo(frame, path)
    except ValueError as e:
        sys.exit(f"✗ {e}\n  カメラの番号は --camera 1 のように、手持ちの写真は --image で指定できます。")
    h, w = frame.shape[:2]
    print(f"✓ 撮影しました: {path}  ({w}x{h})")
    if abs(w / h - 16 / 9) > 0.02:
        print("  [warn] 16:9 ではありません。Meet と画角が違うかもしれません。")


def estimate_cmd(image, outdir, extra=()):
    """写真 1 枚の角度を推定するコマンド。extra は estimate_angle.py へ渡す引数。"""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":     # 画面版から呼ぶとき
        exe = os.path.join(os.path.dirname(exe), "python.exe")
    script = os.path.join(CORE, "estimate_angle.py")
    return [exe, script, "--image", image,
            "--debug-out", os.path.join(outdir, "estimate_debug.png"), *extra]


def generate_cmd(image, prompt, out, extra=()):
    """候補 1 枚を out に作るコマンド(課金)。"""
    outdir = os.path.dirname(out)
    return estimate_cmd(image, outdir, [
        "--generate", "--prompt", prompt, "--out", out,
        "--guide-out", os.path.join(outdir, "guide.png"), *extra])


def match_of(out):
    """生成時に記録した角度の一致度。"""
    with open(out + ".meta.json", encoding="utf-8") as f:
        return json.load(f)["match"]


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--prompt", default=DEFAULT_PROMPT, help="部屋の雰囲気(英語が無難)")
    p.add_argument("--image", help="撮影せずに使う、手持ちの部屋の写真(省略するとカメラで撮る)")
    p.add_argument("--camera", type=int, default=0, help="撮影に使うカメラの番号(0 から)")
    p.add_argument("--n", type=int, default=3,
                   help="候補の枚数 0〜10(1 枚ごとに課金。0 は推定だけで生成しない)")
    p.add_argument("--outdir", default="backgrounds", help="候補の保存先フォルダ")
    a, extra = p.parse_known_args()

    if not 0 <= a.n <= 10:
        sys.exit("✗ --n は 0〜10 で指定してください。")

    if a.image and not os.path.isfile(a.image):
        sys.exit(f"✗ 写真が見つかりません: {a.image}\n"
                 "  --image を省略すると、その場でカメラから撮ります。")

    os.makedirs(a.outdir, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if not a.image:
        a.image = os.path.join(a.outdir, f"{stamp}_camera.jpg")
        capture(a.image, a.camera)

    if a.n == 0:
        sys.exit(subprocess.run(estimate_cmd(a.image, a.outdir, extra)).returncode)
    outs = []
    for i in range(1, a.n + 1):
        out = os.path.join(a.outdir, f"{stamp}_{i}.png")
        print(f"\n=== 候補 {i}/{a.n} ===", flush=True)
        rc = subprocess.run(generate_cmd(a.image, a.prompt, out, extra)).returncode
        if rc:
            print(f"✗ 候補 {i} で止まりました(上のメッセージを見てください)。")
            break
        outs.append((match_of(out), out))

    if not outs:
        sys.exit(1)
    print("\n✓ 候補ができました(角度が合っている順。数字は一致度で 1.00 が最良)。\n"
          "  気に入った 1 枚を Meet の背景に設定してください:")
    for match, out in sorted(outs, reverse=True):
        print(f"  {match:.2f}  {out}")
    if hasattr(os, "startfile"):
        os.startfile(os.path.abspath(a.outdir))   # Windows: フォルダを開く
    if len(outs) < a.n:
        sys.exit(1)


if __name__ == "__main__":
    main()
