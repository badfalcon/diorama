"""Diorama の画面版。デスクトップのアイコンから起動する(アイコンは --shortcut で作る)。

この PC の中だけで動く小さな Web サーバー(標準ライブラリのみ)を立て、gui/ui.html を
Chrome / Edge の専用ウィンドウで開く。ウィンドウを閉じるとサーバーも終わる。
生成そのものは diorama.py / core/estimate_angle.py を呼ぶだけで、ここには画面の裏方しかない。

写真は PC の外に出ない(生成サービスへ送るのは合成した線画と文章だけ)。サーバーは
127.0.0.1 だけで待ち受け、起動ごとに変わる合言葉つきの URL 以外は受け付けない
(開いている別のサイトから勝手に生成=課金されるのを防ぐ)。
"""
import argparse
import glob
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.5"                  # installer.cfg と同じにする(tests/test_installer.py が確かめる)
VERSION_SHOWN = VERSION + ("(開発版)" if os.path.exists(os.path.join(HERE, ".git")) else "")
# HERE も足す: インストール版の Python(embeddable)は、スクリプトの場所を探さない
sys.path[:0] = [HERE, os.path.join(HERE, "gui"), os.path.join(HERE, "core")]

import winui
from winui import bring_front, claim, recycle, tell

if __name__ == "__main__" and len(sys.argv) == 1:       # 重い読み込みの前に、まず起動画面を出す
    subprocess.Popen([sys.executable, winui.__file__])

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import cutout
import diorama
import estimate_angle
import generate
import room_lines

# なるべく同じ番地を使う(ブラウザがカメラの許可を番地ごとに覚えるため)。Windows は数千個
# 単位で番地を確保することがあるので、離れた候補を順に試し、最後は空きを任せる(0)。
PORTS = (28613, 18613, 38613, 8613, 0)
HOME = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "Diorama")      # 設定・アイコン・専用ブラウザの置き場所
SETTINGS = os.path.join(HOME, "settings.json")
USD_PER_IMAGE = 0.05     # 1 枚あたりのおよその料金。README の値に合わせる
DEMO_WAIT = 7            # お試しで 1 枚を待つ秒数(模型が積み上がるのを見せる)
MAX_BODY = 40_000_000
NAME = re.compile(r"[\w-]+\.(png|jpg)")     # 保存先フォルダの中のファイルだけを扱う

KEY_URL = "https://platform.comfy.org/profile/api-keys"
CREDIT_URL = "https://platform.comfy.org/settings/billing"
SAMPLE = os.path.join(HERE, "gui", "sample")                   # お試し用の絵(この道具のために描いたもの)

# 文章は「部屋の種類」と「光」の組み合わせで作る。部屋は線画の箱(幅 3.6m)に合う小さめのものだけ
MOODS = [
    {"id": "day", "label": "昼の光", "prompt": "cozy {place} interior, {things}, soft daylight, photographic, wide angle"},
    {"id": "night", "label": "夜の灯り",
     "prompt": "cozy {place} interior at night, lit by a white ceiling light, {walls}, {things}, "
               "even indoor lighting, photographic, wide angle"},
    {"id": "white", "label": "白い照明",
     "prompt": "{place} interior, lit by a neutral white LED ceiling light, no windows, {walls}, {things}, "
               "even indoor lighting, neutral white balance, photographic, wide angle"},
]
KINDS = [
    {"id": "office", "label": "仕事部屋", "place": "scandinavian home office",
     "walls": "bookshelves and framed pictures on the walls", "things": "wooden floor, plants, desk"},
    {"id": "study", "label": "書斎", "place": "small classic study room",
     "walls": "dark wooden bookshelves and framed pictures on the walls",
     "things": "wooden floor, dark wooden bookshelves, leather armchair, desk"},
    {"id": "washitsu", "label": "和室", "place": "small modern japanese tatami room",
     "walls": "shoji screens and a hanging scroll on the walls",
     "things": "tatami floor, shoji screens, low wooden table, floor cushions"},
    {"id": "cafe", "label": "カフェ", "place": "small cafe style room",
     "walls": "wooden shelves with cups and framed pictures on the walls",
     "things": "wooden floor, small round table, chairs, plants"},
    {"id": "meeting", "label": "会議室", "place": "small modern meeting room",
     "walls": "acoustic panels and a framed picture on the walls",
     "things": "carpet floor, meeting table, office chairs, plant"},
    {"id": "simple", "label": "すっきり", "place": "small minimalist white room",
     "walls": "one framed picture on the wall", "things": "wooden floor, low sideboard, one plant"},
]
# お試しで「オリジナル」の流れを見せるための見本(文章の AI は呼ばない)
DEMO_WORDS = ("small cafe style room interior, wooden shelves with cups on the walls, wooden floor, small round table, "
              "many green plants, soft daylight, photographic, wide angle",
              "(お試しの見本)小さなカフェ風の部屋。壁にカップの並ぶ木の棚、木の床に丸いテーブル、あちこちに観葉植物。やわらかい昼の光。")
ADJUST = "白い点線が床・壁・天井の境目と平行になり、黄色い線が増えるように動かしてください。"


def save_key(key, where="Environment"):
    """API キーを Windows のユーザー環境変数に登録する(次の起動やコマンド版でも使える)。"""
    import ctypes
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, where) as k:
        winreg.SetValueEx(k, generate.KEY_ENV, 0, winreg.REG_SZ, key)
    # 環境変数が変わったことを、動いているエクスプローラーなどに知らせる
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 1000, None)


def load_key(where="Environment"):
    """登録済みの API キーを返す(無ければ空)。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, where) as k:
            return winreg.QueryValueEx(k, generate.KEY_ENV)[0]
    except OSError:
        return ""


def forget_key(where="Environment"):
    """登録した API キーを消す。"""
    import winreg
    os.environ.pop(generate.KEY_ENV, None)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, where, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, generate.KEY_ENV)
    except OSError:
        pass                            # もともと無い


def read_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_settings_lock = threading.Lock()


def write_settings(**changes):
    with _settings_lock:
        new = {**read_settings(), **changes}        # 開くと空になるので、先に読む
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(new, f, ensure_ascii=False)


USUAL_HFOV = 75.0        # 写真から決まらないときの、写る広さ(ノート PC や Web カメラに多い値)


# 部屋の大きさ(cm): 床からレンズ・床から天井・レンズから奥の壁・左右の壁の間。足場の引数、標準、入れてよい範囲
SIZE = {"camera": ("cam_height", estimate_angle.LEVEL_ROOM[3], 30, 200), "ceiling": ("room_h", estimate_angle.LEVEL_ROOM[1], 180, 500),
        "depth": ("room_d", estimate_angle.LEVEL_ROOM[2], 100, 1000), "wide": ("room_w", estimate_angle.LEVEL_ROOM[0], 100, 1000)}
USUAL = {k: round(v[1] * 100) for k, v in SIZE.items()}
SIZE_HELP = "カメラは 30〜200 cm、天井は 180〜500 cm(カメラより 50 cm 以上高く)、奥行きと幅は 100〜1000 cm で入れてください。"


def room_size():
    return {**USUAL, **read_settings().get("size", {})}


def check_size(a):
    try:
        size = {k: float(a.get(k, USUAL[k])) for k in SIZE}
    except (TypeError, ValueError):
        raise ValueError(SIZE_HELP)
    if not all(low <= size[k] <= high for k, (_, _, low, high) in SIZE.items()) or size["ceiling"] < size["camera"] + 50:
        raise ValueError(SIZE_HELP)
    return size


def pulled(view, size, corner):
    """引っぱった奥の角が指の下に来るように、奥行きと幅を決め直した大きさ。指す先に床や天井が無ければ元のまま。"""
    side, up = room_lines.CORNERS[corner["name"]]
    hit = room_lines.spot(view, (corner["x"] * view[0], corner["y"] * view[1]), (size["camera"] - up * size["ceiling"]) / 100)
    if not hit:
        return size
    new = {"depth": hit[1] * 100, "wide": hit[0] * (200 if side else -200)}
    return {**size, **{k: round(min(max(v, SIZE[k][2]), SIZE[k][3])) for k, v in new.items()}}


def pictures():
    """ピクチャフォルダ(OneDrive などへ移していれば、その場所)。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return os.path.expandvars(winreg.QueryValueEx(k, "My Pictures")[0])
    except OSError:
        return os.path.join(os.path.expanduser("~"), "Pictures")


def places():
    """名前をつけて保存した場所(写真・角度・大きさ)。保存した順。"""
    return read_settings().get("places", [])


def place_photo(name):
    """場所の写真の置き場所。背景の保存先を変えたり片付けたりしても残るように、設定の隣に置く。"""
    if not NAME.fullmatch(name or ""):
        raise ValueError("ファイル名が正しくありません。")
    return os.path.join(os.path.dirname(SETTINGS), "places", name)


def drop_place(name):
    """一覧から外す。写真は、戻せるように閉じるまで残す(empty_trash が片付ける)。"""
    write_settings(places=[p for p in places() if p["name"] != name])


def unused_place_photos():
    used = {p["photo"] for p in places()}
    return [p for p in glob.glob(os.path.join(os.path.dirname(SETTINGS), "places", "*.*")) if os.path.basename(p) not in used]


def month_count():
    """今月つくった枚数。"""
    return read_settings().get("made", {}).get(time.strftime("%Y-%m"), 0)


def pick_folder(start):
    """Windows のフォルダ選択を出し、選んだ場所を返す(やめたら空)。"""
    code = ("import sys, tkinter, tkinter.filedialog as d; r = tkinter.Tk(); r.withdraw(); "
            "r.attributes('-topmost', True); r.focus_force(); "
            "print(d.askdirectory(parent=r, initialdir=sys.argv[1], title='背景の保存先'))")
    threading.Thread(target=bring_front, args=("背景の保存先", "#32770", 10), daemon=True).start()
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", code, start], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, encoding="utf-8",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return p.stdout.strip()


# 生成を待つ間、空の部屋に積み上がっていく模型: (左, 右, 下, 上, 手前, 奥) m と、伸びる向き
BLOCKS = [
    ((-1.70, -0.75, 0.0, 2.25, 3.80, 4.20), "up"), ((-1.62, -1.25, 2.25, 2.55, 3.85, 4.15), "up"),
    ((-0.45, 0.10, 1.55, 2.25, 4.15, 4.20), "pop"), ((0.25, 0.62, 1.75, 2.25, 4.15, 4.20), "pop"),
    ((0.85, 1.75, 1.90, 1.95, 3.90, 4.20), "pop"), ((0.95, 1.12, 1.95, 2.30, 3.95, 4.15), "up"),
    ((1.16, 1.28, 1.95, 2.22, 3.95, 4.15), "up"), ((1.45, 1.66, 1.95, 2.16, 3.95, 4.15), "up"),
    ((-0.20, 1.20, 0.0, 0.72, 3.40, 4.10), "up"), ((0.30, 0.90, 0.80, 1.20, 3.90, 3.95), "up"),
    ((1.30, 1.70, 0.0, 0.45, 3.40, 3.80), "up"),
    ((0.04, 0.06, 2.45, 3.00, 2.60, 2.62), "down"), ((-0.17, 0.27, 2.22, 2.45, 2.40, 2.82), "down"),
]


def decode(data):
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if img is None:
        raise ValueError("画像として読めませんでした。JPEG か PNG を選んでください。")
    return img


class Studio:
    """撮った写真・角度・生成の進み具合を持つ。HTTP とは切り離してある。

    保存先(outdir、既定はピクチャの Diorama)には完成した背景だけを置く。部屋の写真・記録(*.meta.json)・
    変換前の絵などの作業用のファイルは work に置く(ピクチャは OneDrive などに上がることが多く、部屋の写真を出さないため)。"""

    def __init__(self, outdir=None, demo=False, work=None):
        self.demo = demo         # お試し: 生成サービスを呼ばず、用意した絵を候補として出す
        self.log = ""            # 最後の生成の記録(困ったときに保存する)
        self.outdir = os.path.abspath(outdir or os.path.join(pictures(), "Diorama"))
        self.work = os.path.abspath(work or os.path.join(HOME, "work"))
        os.makedirs(self.outdir, exist_ok=True)
        os.makedirs(self.work, exist_ok=True)
        self.lock = threading.Lock()
        self.worker = None
        self.cancel = False
        self.seen = {}           # 最後の写真から見つけた線 {写真の名前: (線分, 幅, 高さ)}
        self.job = {"busy": False, "done": 0, "total": 0, "error": "", "batch": ""}

    def path(self, name):
        if not NAME.fullmatch(name or ""):
            raise ValueError("ファイル名が正しくありません。")
        for folder in (self.outdir, self.work):
            p = os.path.join(folder, name)
            if os.path.isfile(p):
                return p
        raise ValueError("ファイルが見つかりません。")

    def move_to(self, folder):
        """これからの保存先を変える。"""
        folder = os.path.abspath(folder)
        if self.job["busy"] or self.demo:
            raise ValueError("つくっている間とお試し中は、保存先を変えられません。")
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, ".diorama"), "w"):
                pass                    # 書き込めることを確かめる
            os.remove(os.path.join(folder, ".diorama"))
            write_settings(outdir=folder)
        except OSError:
            raise ValueError(f"この場所には保存できません: {folder}")
        self.outdir = folder

    def add_photo(self, data):
        """写真を保存し、角度を推定して返す。"""
        img = decode(data)
        name = time.strftime("%Y%m%d_%H%M%S") + "_camera.jpg"
        diorama.save_photo(img, os.path.join(self.work, name))
        return self.measure(name)        # 保存で圧縮した後の絵で測る(続きから開いたときと同じ値にする)

    def found(self, name):
        """写真から見つけた線(線分, 幅, 高さ)。最後の 1 枚だけ覚えておく。"""
        lines = self.seen.get(name)
        if not lines:
            img = estimate_angle.read_image(self.path(name))
            if img is None:
                raise ValueError("写真を読めませんでした。")
            lines = estimate_angle._segments(img)
            self.seen = {name: lines}
        return lines

    def measure(self, name):
        """保存済みの写真から角度を推定して返す。"""
        found_lines = self.found(name)
        r = estimate_angle.estimate_from_segments(*found_lines)
        notes = []
        if r["hfov"] is None:            # 写る広さが決まらない写真は、よくある広さと仮定して残りを解く
            r = estimate_angle.estimate_from_segments(*found_lines, hfov=USUAL_HFOV)
            notes.append("写る広さが写真から決まらないので、よくある 75° にしました。")
        found = r["support"] >= estimate_angle.MIN_SUPPORT
        if r["warnings"]:
            notes.append("カメラが傾いているか、部屋以外の線を拾っているかもしれません。")
        ok = found and r["plausible"]
        return {"photo": name, "width": found_lines[1], "height": found_lines[2], "ok": ok, "notes": notes + ([] if ok else [ADJUST]),
                "hfov": round(r["hfov"], 1),
                "pitch": round(r["pitch"], 1), "yaw": round(r["yaw"], 1)}

    def save_place(self, name, photo, hfov, pitch, yaw, size):
        """いまの写真・角度・大きさを、名前をつけて覚える。同じ名前は上書き。"""
        name = " ".join(str(name).split())[:20]
        if not name:
            raise ValueError("場所の名前を入れてください。")
        size = check_size(size)
        copy = place_photo(photo)
        if not os.path.isfile(copy):
            os.makedirs(os.path.dirname(copy), exist_ok=True)
            shutil.copy2(self.path(photo), copy)
        new = {"name": name, "photo": photo, "hfov": float(hfov), "pitch": float(pitch), "yaw": float(yaw),
               **size}
        old = places()
        # 画面のボタンの並びが変わらないように、上書きは同じ位置、新しい場所は最後に置く
        write_settings(places=[new if p["name"] == name else p for p in old] if any(p["name"] == name for p in old) else old + [new])

    def open_place(self, name):
        """覚えた場所に切り替え、確かめ済みの角度を返す(測り直さない)。"""
        p = next((p for p in places() if p["name"] == name), None)
        if not p:
            raise ValueError("その場所は見つかりません。")
        if not os.path.isfile(os.path.join(self.work, p["photo"])):
            shutil.copy2(place_photo(p["photo"]), self.work)
        _, w, h = self.found(p["photo"])
        write_settings(size=check_size(p))
        return {"photo": p["photo"], "width": w, "height": h, "ok": True, "notes": [], **{k: p[k] for k in ("hfov", "pitch", "yaw")}}

    def room(self, photo, width, height, hfov, pitch, yaw, size=None, corner=None):
        """部屋の線と面(足場と同じ計算)と、写真の中でこの角度に合う実際の線を返す
        (幅・高さを 1 とした座標)。corner は引っぱっている奥の角 {name, x, y}。"""
        size = size or room_size()
        if corner:
            size = pulled((width, height, hfov, pitch, yaw), size, corner)
        camera = size["camera"] / 100
        args = (width, height, hfov, pitch, yaw, size["wide"] / 100, size["ceiling"] / 100, size["depth"] / 100, camera)
        # 模型の家具は、部屋の大きさに合わせて伸び縮みさせる(左右・上下・奥行き)
        fit = [size[k] / USUAL[k] for k in ("wide", "wide", "ceiling", "ceiling", "depth", "depth")]
        boxes = [[v * k for v, k in zip(b, fit)] for b, _ in BLOCKS]
        def unit(pts):
            return [[x / width, y / height] for x, y in pts]
        real = (estimate_angle.matching_lines(*self.seen[photo], hfov, pitch, yaw)
                if photo in self.seen else [])
        return {"size": size, "corners": {k: unit([p])[0] for k, p in room_lines.room_corners(*args).items()},
                "real": [unit((q[:2], q[2:])) for q in real],
                "lines": [unit(s) for s in room_lines.room_segments(*args)],
                "faces": {k: unit(v) for k, v in room_lines.room_faces(*args).items()},
                # 並びは描く順(奥から手前)、step は積み上がる順
                "blocks": [{"step": i, "grow": BLOCKS[i][1], "faces": {k: unit(v) for k, v in room_lines.block_faces(
                    args[:5], camera, *boxes[i]).items()}} for i in room_lines.draw_order(boxes, camera)]}

    def items(self):
        """これまでの候補。新しい回が先、同じ回の中では角度が合っている順。"""
        out = []
        for meta in glob.glob(os.path.join(self.work, "*.png.meta.json")):
            name = os.path.basename(meta)[:-len(".meta.json")]
            try:
                if not os.path.isfile(os.path.join(self.outdir, name)):
                    continue            # 別の保存先の背景か、つくっている途中
                with open(meta, encoding="utf-8") as f:
                    m = json.load(f)
                try:
                    self.path(m["reference"])
                    photo = m["reference"]
                except ValueError:
                    photo = None        # 元の写真が手元に無ければ、見比べだけできない
                out.append({"name": name, "prompt": m.get("prompt", ""), "idea": m.get("idea"), "fav": bool(m.get("fav")),
                            "tuned": "tuned" in m, "batch": name.rsplit("_", 1)[0], "photo": photo,
                            **{k: m[k] for k in ("match", "hfov", "pitch", "yaw")}})
            except (ValueError, KeyError, OSError):
                continue                # 途中で消えた・採点の記録が無いものは出さない
        out.sort(key=lambda i: (i["batch"], i["match"]), reverse=True)
        return out

    def state(self):
        return {**self.job, "items": self.items(), "hasKey": bool(os.environ.get(generate.KEY_ENV)),
                "outdir": self.outdir, "demo": self.demo, "month": month_count(), "size": room_size(), "places": places(), "last": self.last_photo()}

    def last_photo(self):
        return max((os.path.basename(p) for p in glob.glob(os.path.join(self.work, "*_camera.jpg"))), default=None)

    # ---- 片付け・お気に入り・仕上げ
    def _meta(self, name):
        self.path(name)
        with open(os.path.join(self.work, name + ".meta.json"), encoding="utf-8") as f:
            return json.load(f)

    def _save_meta(self, name, meta):
        with open(os.path.join(self.work, name + ".meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

    def favorite(self, name, on):
        self._save_meta(name, {**self._meta(name), "fav": bool(on)})

    def _files(self, name):
        """1 枚の背景に付くファイル(置き場所, 名前)。"""
        return [(self.outdir, name), (self.work, name + ".meta.json"), (self.work, name[:-4] + "_level.png")]

    @property
    def bin(self):
        return os.path.join(self.work, ".trash")

    def trash(self, name):
        """消す。すぐなら戻せるように脇へ置き、次の起動か終了のときに Windows のごみ箱へ移す。"""
        self.path(name)
        os.makedirs(self.bin, exist_ok=True)
        for folder, f in self._files(name):      # 保存先が別のドライブでも動かせるように shutil.move
            if os.path.isfile(os.path.join(folder, f)):
                shutil.move(os.path.join(folder, f), os.path.join(self.bin, f))

    def restore(self, name):
        if not NAME.fullmatch(name or "") or not os.path.isfile(os.path.join(self.bin, name)):
            raise ValueError("もう戻せません。Windows のごみ箱を確かめてください。")
        for folder, f in self._files(name):
            if os.path.isfile(os.path.join(self.bin, f)):
                shutil.move(os.path.join(self.bin, f), os.path.join(folder, f))

    def for_meet(self, name):
        """選んだ 1 枚だけが入ったフォルダを用意して、場所を返す。
        ファイルの場所だと、ファイル選択の上の欄に貼ったとき、画像が既定のアプリで開いてしまう。"""
        src, folder = self.path(name), os.path.join(self.outdir, "Meet用")
        os.makedirs(folder, exist_ok=True)
        shutil.copy2(src, folder)
        for f in os.listdir(folder):         # 前に選んだ絵の写しを片付ける(元の絵は残っている)
            if f != name and NAME.fullmatch(f):
                os.remove(os.path.join(folder, f))
        return folder

    def empty_trash(self):
        try:
            recycle(glob.glob(os.path.join(self.bin, "*")) + unused_place_photos())
        except OSError:
            pass                        # 次の機会にまた試す

    def waste(self, keep=None):
        """もう使わない作業用の画像: 変換前の絵と、どの背景からも参照されていない写真。"""
        used = {i["photo"] for i in self.items()} | {keep}
        return [p for p in glob.glob(os.path.join(self.work, "*_level.png"))
                + glob.glob(os.path.join(self.work, "*_camera.jpg")) if os.path.basename(p) not in used]

    def save_tuned(self, name, data, how):
        """明るさなどを整えた絵を、元の絵とは別の候補として保存する。"""
        from PIL import Image
        meta, size = self._meta(name), Image.open(self.path(name)).size
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception:
            raise ValueError("仕上げた絵を受け取れませんでした。")
        if img.format != "PNG" or img.size != size:
            raise ValueError("仕上げた絵を受け取れませんでした。")
        new = f"{name[:-4].split('t')[0]}t{time.strftime('%H%M%S')}.png"
        with open(os.path.join(self.outdir, new), "wb") as f:
            f.write(data)
        self._save_meta(new, {**meta, "fav": False, "tuned": how})
        return new

    def report(self):
        """原因を調べるための記録。キーと写真は入れない。"""
        import platform
        import cv2
        import numpy
        text = "\n".join([
            f"Diorama {VERSION_SHOWN} の記録(API キーと写真は含みません)", time.strftime("%Y-%m-%d %H:%M:%S"),
            f"Windows {platform.version()} / Python {platform.python_version()} / OpenCV {cv2.__version__} / numpy {numpy.__version__}",
            f"保存先: {self.outdir}", f"API キー: {'あり' if os.environ.get(generate.KEY_ENV) else 'なし'}",
            f"背景: {len(self.items())} 枚 / 今月つくった枚数: {month_count()}", f"状態: {self.job}", "", "最後の生成の記録:", self.log or "(なし)"])
        key = os.environ.get(generate.KEY_ENV)
        for secret, shown in ((key, "(キー)"), (os.path.expanduser("~"), "~")):
            if secret:
                text = text.replace(secret, shown).replace(secret.replace("\\", "\\\\"), shown)
        path = os.path.join(self.work, "diorama-report.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def use_key(self, key):
        """入力された API キーを使い、次の起動のために登録する。"""
        os.environ[generate.KEY_ENV] = key
        try:
            save_key(key)
        except OSError:
            pass                        # 登録できない PC でも、この起動の間は使える

    def describe(self, request, current, key="", model=""):
        """部屋の希望(日本語でよい)を、生成に使う英語の文章と、確かめるための日本語にする(課金。送るのは文章だけ)。"""
        request, current = " ".join(str(request or "").split()), " ".join(str(current or "").split())
        if not request:
            raise ValueError("どんな部屋にしたいか、ひとこと書いてください。")
        if len(request) > 500:
            raise ValueError("500 文字までにしてください。")
        if self.demo:
            return (*DEMO_WORDS, "")
        if key.strip():
            self.use_key(key.strip())
        if not os.environ.get(generate.KEY_ENV):
            raise ValueError("Comfy の API キーがまだありません。「設定」から入れてください。")
        if not any(model in models for models in generate.TEXT_MODELS.values()):
            raise ValueError("考える AI を選び直してください。")
        try:
            return generate.describe(request, current[:500], model)
        except generate.StabilityError as e:
            raise ValueError(str(e)) from None

    def start(self, photo, prompt, n, angles, key="", idea=None):
        """候補を n 枚つくり始める(課金)。angles は画面で確かめた角度(生成側で測り直させない)。
        idea は「オリジナル」の依頼文など。送らず、あとで見られるように背景の記録にだけ残す。"""
        path, prompt = self.path(photo), " ".join((prompt or "").split())
        if not prompt:
            raise ValueError("部屋の雰囲気を文章で入れてください。")
        if n not in (1, 2, 3):
            raise ValueError("枚数は 1〜3 です。")
        idea = {k: str(idea.get(k) or "")[:500] for k in ("wish", "ja", "mood", "by")} if idea else None
        extra = [f"--{k}={float(angles[k])}" for k in ("hfov", "pitch", "yaw")]
        extra += [f"--{SIZE[k][0]}={v / 100}" for k, v in room_size().items()]
        if key.strip():
            self.use_key(key.strip())
        if not self.demo and not os.environ.get(generate.KEY_ENV):
            raise ValueError("Comfy の API キーを入れてください。")
        with self.lock:
            if self.job["busy"]:
                raise ValueError("いま別の候補をつくっています。")
            self.cancel = False
            self.job = {"busy": True, "done": 0, "total": n, "error": "",
                        "batch": time.strftime("%Y%m%d_%H%M%S")}
            self.worker = threading.Thread(target=self._run, args=(path, prompt, n, extra, idea))
            self.worker.start()

    def _run(self, path, prompt, n, extra, idea):
        error = ""
        try:
            for i in range(1, n + 1):
                if self.cancel:
                    break
                name = f"{self.job['batch']}_{i}.png"
                out = os.path.join(self.work, name)      # 作業場所でつくり、できた背景だけを保存先へ移す
                error = (self._pretend if self.demo else self._generate)(path, prompt, out, extra)
                if error:
                    break
                if idea:
                    self._save_meta(name, {**self._meta(name), "idea": idea})
                shutil.move(out, os.path.join(self.outdir, name))
                self.job["done"] = i
        except Exception as e:
            error = str(e)
        self.job.update(busy=False, error=error)

    def _generate(self, path, prompt, out, extra):
        """1 枚つくる(課金)。失敗したら画面に出す文を返す。"""
        p = subprocess.run(diorama.generate_cmd(path, prompt, out, extra),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", errors="replace", cwd=os.getcwd(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.log = log = (p.stdout or "").strip()
        if not p.returncode:
            month = time.strftime("%Y-%m")
            write_settings(made={month: month_count() + 1})
            return ""
        error = log[log.rfind("✗") + 1:].strip() if "✗" in log else log[-400:]
        if "--pitch" in error or "--hfov" in error:          # コマンド向けの案内は、画面の言葉に直す
            error = "角度が極端で、つくれませんでした。「線を合わせ直す」から、線の傾きを直してください。"
        return error or "つくれませんでした。"

    def _pretend(self, path, prompt, out, extra):
        """お試し: 少し待って、用意した絵を候補として置く。"""
        time.sleep(DEMO_WAIT)
        i = int(out[:-4].rsplit("_", 1)[1]) - 1
        shutil.copy(os.path.join(SAMPLE, "abc"[i] + ".png"), out)
        self._save_meta(os.path.basename(out), {"reference": os.path.basename(path), "hfov": 76.0, "pitch": 11.0, "yaw": 9.0,
                                                "match": (.93, .98, .72)[i], "prompt": prompt, "provider": "sample"})
        return ""

    def finish(self):
        """いまの 1 枚(もう課金されている)だけ待って終わる。"""
        self.cancel = True
        if self.worker:
            self.worker.join()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"     # 接続を使い回す(自分を重ねる間は毎秒十数回やりとりする)

    def log_message(self, *a):
        pass

    def _send(self, body, kind="application/json", status=200, cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", cache),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                     # ページが外と通信できないようにする(写真を外に出さない保証)
                     ("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
                                                 "frame-ancestors 'none'")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _route(self):
        """合言葉と宛先が正しいときだけ、合言葉より後ろの道筋を返す。"""
        url = urlsplit(self.path)
        prefix = f"/{self.server.token}/"
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or not url.path.startswith(prefix):
            self._send({"error": "見つかりません。"}, status=404)
            return None, None
        return url.path[len(prefix):], parse_qs(url.query)

    def do_GET(self):
        path, query = self._route()
        if path is None:
            return
        studio = self.server.studio
        if path == "":
            with open(os.path.join(HERE, "gui", "ui.html"), encoding="utf-8") as f:
                page = f.read()
            config = json.dumps({"version": VERSION_SHOWN, "moods": MOODS, "kinds": KINDS, "price": USD_PER_IMAGE, "matchOk": estimate_angle.MATCH_OK,
                                 "brains": generate.TEXT_MODELS,
                                 "limits": {k: v[2:] for k, v in SIZE.items()}},
                                ensure_ascii=False).replace("<", "\\u003c")
            return self._send(page.replace("/*CONFIG*/null", config).encode(), "text/html; charset=utf-8")
        if path == "state":
            return self._send(studio.state())
        if path.startswith("img/"):
            try:
                return self._image(studio.path(path[4:]), query)
            except (ValueError, OSError) as e:
                return self._send({"error": str(e)}, status=404)
        self._send({"error": "見つかりません。"}, status=404)

    def _image(self, path, query):
        if "w" in query:
            from PIL import Image
            img, buf = Image.open(path).convert("RGB"), io.BytesIO()
            img.thumbnail((480, 480))
            img.save(buf, "JPEG", quality=88)
            return self._send(buf.getvalue(), "image/jpeg", cache="private, max-age=86400")
        with open(path, "rb") as f:
            self._send(f.read(), "image/png" if path.endswith(".png") else "image/jpeg",
                       cache="private, max-age=86400")

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if size <= MAX_BODY else b""   # 断るときも読み切ってから返す
        path, query = self._route()
        if path is None:
            return
        studio = self.server.studio
        try:
            if size > MAX_BODY:
                self.close_connection = True
                raise ValueError("画像が大きすぎます。")
            if path == "photo":
                return self._send(studio.add_photo(body))
            if path == "mask":              # カメラの 1 コマから人の形だけを返す。保存しない
                return self._send(cutout.mask(decode(body)).tobytes(), "application/octet-stream")
            if path == "tuned":
                how = {k: float(query[k][0]) for k in ("bright", "warm", "blur")}
                name = studio.save_tuned(query["name"][0], body, how)
                return self._send({**studio.state(), "name": name})
            a = json.loads(body or b"{}")
            if path == "reopen":
                return self._send(studio.measure(a.get("photo")))
            if path.startswith("place/") and studio.demo:
                raise ValueError("お試し中は、場所を使えません。")
            if path == "place/open":
                return self._send(studio.open_place(a.get("name")))
            if path == "words":
                return self._send(dict(zip(("prompt", "ja", "by"), studio.describe(a.get("request"), a.get("current"), a.get("key") or "", a.get("model")))))
            if path == "balance":           # 取れないときとお試しは null。画面は残高を出さないだけ
                return self._send({"usd": None if studio.demo else generate.balance()})
            if path == "meet":
                return self._send({"folder": studio.for_meet(a.get("name"))})
            if path == "waste":
                files = studio.waste(a.get("keep"))
                if a.get("clean"):
                    recycle(files)
                    files = []
                return self._send({"count": len(files), "mb": round(sum(map(os.path.getsize, files)) / 1e6, 1)})
            if path == "window":
                write_settings(window=[int(a[k]) for k in ("w", "h", "x", "y")])
                return self._send({})
            if path == "demo":
                return self._send(self.server.demo(bool(a.get("on"))))
            if path == "room":
                size = check_size(a) if "camera" in a else None      # 決める前の試し見
                return self._send(studio.room(a.get("photo"), *(float(a[k]) for k in ("width", "height", "hfov", "pitch", "yaw")), size, a.get("corner")))
            if path == "generate":
                studio.start(a.get("photo"), a.get("prompt"), a.get("n"), a.get("angles"), a.get("key") or "", a.get("idea"))
            elif path == "stop":
                studio.cancel = True
            elif path == "reveal":
                reveal(studio.outdir, studio.path(a["name"]) if a.get("name") else None)
            elif path == "report":
                report = studio.report()
                reveal(os.path.dirname(report), report)
            elif path == "keypage":
                webbrowser.open(KEY_URL)
            elif path == "creditpage":
                webbrowser.open(CREDIT_URL)
            elif path == "favorite":
                studio.favorite(a.get("name"), a.get("on"))
            elif path == "trash":
                studio.trash(a.get("name"))
            elif path == "restore":
                studio.restore(a.get("name"))
            elif path == "folder":
                folder = pick_folder(studio.outdir)
                if folder:
                    studio.move_to(folder)
            elif path == "place/save":
                studio.save_place(*(a[k] for k in ("name", "photo", "hfov", "pitch", "yaw")), a)
            elif path == "place/drop":
                drop_place(a.get("name"))
            elif path == "size":
                write_settings(size=check_size(a))
            elif path == "key":
                if (a.get("key") or "").strip():
                    studio.use_key(a["key"].strip())
                else:
                    forget_key()
            else:
                return self._send({"error": "見つかりません。"}, status=404)
            self._send(studio.state())
        except (ValueError, KeyError, TypeError) as e:
            self._send({"error": str(e)}, status=400)
        except OSError as e:
            self._send({"error": f"ファイルを扱えませんでした。{e.strerror or e}"}, status=400)


def reveal(folder, path=None):
    """エクスプローラーで開く(path があれば選んだ状態で)。後ろで開くことがあるので、手前に出す。"""
    subprocess.Popen(f'explorer /select,"{path}"' if path else ["explorer", folder])
    threading.Thread(target=bring_front, daemon=True,
                     args=((folder, os.path.basename(folder)), "CabinetWClass", 8)).start()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # Windows では True だと同じ番地を二重に開けてしまう

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):      # 画面を閉じて切れただけなら騒がない
            super().handle_error(request, client_address)

    def demo(self, on):
        """お試しに入る・出る。利用者の背景とは別の置き場所で動かし、混ざらないようにする。"""
        if self.studio.job["busy"]:
            raise ValueError("つくり終わってから切り替えてください。")
        if on:
            folder = os.path.join(HOME, "sample")
            shutil.rmtree(folder, ignore_errors=True)
            self.studio = Studio(folder, demo=True, work=os.path.join(folder, "work"))
            with open(os.path.join(SAMPLE, "own.png"), "rb") as f:
                shot = self.studio.add_photo(f.read())
        else:
            self.studio, shot = self.real, None
        return {"state": self.studio.state(), "shot": shot}


def make_server(studio, ports=PORTS):
    for p in ports:
        try:
            server = Server(("127.0.0.1", p), Handler)
            break
        except OSError:
            if p == ports[-1]:
                raise
    server.real = server.studio = studio
    server.token = secrets.token_urlsafe(16)
    server.url = f"http://127.0.0.1:{server.server_port}/{server.token}/"
    return server


def open_window(url):
    """Chrome / Edge の専用ウィンドウを開き、閉じられるまで待つ。無ければ普通のブラウザで開く。"""
    roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for tail in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
        for root in roots:
            exe = os.path.join(root, tail)
            if root and os.path.isfile(exe):
                # 普段のブラウザと分けた置き場所にすると、閉じたことが分かる
                profile = os.path.join(HOME, "browser")
                w, h, *at = read_settings().get("window") or (1360, 880)
                return subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                                         "--no-default-browser-check", "--disable-background-mode", "--disable-sync",
                                         f"--window-size={w},{h}", *([f"--window-position={at[0]},{at[1]}"] if at else [])]).wait()
    webbrowser.open(url)
    threading.Event().wait()


def make_shortcut():
    """デスクトップに起動用のアイコンを作る(あれば作り直す)。"""
    icon = os.path.join(HERE, "gui", "diorama.ico")     # ui.html のアイコンと同じ図柄。インストーラーも使う
    script = ("$ErrorActionPreference='Stop';"
              "$p=Join-Path ([Environment]::GetFolderPath('Desktop')) 'Diorama.lnk';"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
              "$s.TargetPath=$env:D_EXE;$s.Arguments='app.py';$s.WorkingDirectory=$env:D_DIR;"
              "$s.IconLocation=$env:D_ICON;$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True,
                   env={**os.environ, "D_DIR": HERE, "D_ICON": icon,
                        "D_EXE": os.path.join(os.path.dirname(sys.executable), "pythonw.exe")})
    print("デスクトップに「Diorama」のアイコンを作りました。")


def main():
    p = argparse.ArgumentParser(description="Diorama の画面版")
    p.add_argument("--no-window", action="store_true", help="ウィンドウを開かず URL だけ表示する(開発用)")
    p.add_argument("--shortcut", action="store_true", help="デスクトップに起動用のアイコンを作って終わる")
    a = p.parse_args()
    if a.shortcut:
        return make_shortcut()
    if not a.no_window and not claim():
        if not bring_front(winui.TITLE):
            tell("前の Diorama が、つくりかけの 1 枚を仕上げています。少し待ってから、もう一度開いてください。")
        return
    os.chdir(HERE)
    if not os.environ.get(generate.KEY_ENV):
        os.environ[generate.KEY_ENV] = load_key()
    try:
        studio = Studio(read_settings().get("outdir"))
    except OSError:                                 # 外付けなど、保存先が今は無い
        studio = Studio()
    studio.empty_trash()
    server = make_server(studio)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        if a.no_window:
            print(server.url, flush=True)
            threading.Event().wait()
        open_window(server.url)
    except KeyboardInterrupt:
        pass
    server.studio.finish()
    server.real.empty_trash()
    server.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        if sys.stderr is None:                      # アイコンからの起動
            tell(f"Diorama を始められませんでした。\n{e}")
        raise
