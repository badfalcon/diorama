"""Windows の窓まわりの小道具(標準ライブラリのみ)。

そのまま実行すると起動画面を出す。app.py が重い読み込みを始める前に別プロセスで呼び、
Diorama の窓が見えたら自分で消える。
"""
import ctypes
import os
import sys
import time

TITLE = "Diorama | "                    # 窓の題名は必ずこれで始まる(ui.html)


def claim(name="Diorama-app"):
    """このアプリの 1 つ目なら True。終わるまで目印を持ち続ける(Windows が自動で片付ける)。"""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW(None, False, "Local\\" + name)
    return ctypes.get_last_error() != 183           # ERROR_ALREADY_EXISTS


def find_window(title, kind=None):
    """題名が title(複数可)で始まる、見えている窓(kind は窓の種類)。無ければ None。
    エクスプローラーの題名は、設定によりフォルダ名かフルパスになる。"""
    u, found = ctypes.WinDLL("user32"), []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def look(hwnd, _):
        h, text, cls = ctypes.c_void_p(hwnd), ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(100)
        u.GetWindowTextW(h, text, 300)
        u.GetClassNameW(h, cls, 100)
        if u.IsWindowVisible(h) and text.value.startswith(title) and kind in (None, cls.value):
            found.append(hwnd)
        return not found
    u.EnumWindows(look, None)
    return found[0] if found else None


def bring_front(title, kind=None, wait=0):
    """窓を手前に出す。無ければ wait 秒まで待つ。"""
    u, end = ctypes.WinDLL("user32"), time.monotonic() + wait
    u.GetForegroundWindow.restype = ctypes.c_void_p
    while not (hwnd := find_window(title, kind)):
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
    h = ctypes.c_void_p(hwnd)
    if u.IsIconic(h):
        u.ShowWindow(h, 9)                          # 最小化から戻す
    u.SetForegroundWindow(h)
    if u.GetForegroundWindow() != hwnd:
        # 手前にいないアプリからの切り替えは Windows が止める。Alt を押した直後だけは許される
        u.keybd_event(0x12, 0, 0, 0)
        u.SetForegroundWindow(h)
        u.keybd_event(0x12, 0, 2, 0)
    return True


def tell(text):
    """窓がまだ無いときの知らせ(アイコンから起動すると、print は誰にも見えない)。"""
    ctypes.windll.user32.MessageBoxW(None, text, "Diorama", 0x40)


def recycle(paths):
    """ファイルを Windows のごみ箱へ入れる(そこから戻せる)。"""
    class Op(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("func", ctypes.c_uint), ("src", ctypes.c_void_p),
                    ("dst", ctypes.c_void_p), ("flags", ctypes.c_ushort), ("aborted", ctypes.c_int),
                    ("maps", ctypes.c_void_p), ("title", ctypes.c_wchar_p)]
    if not paths:
        return
    src = ctypes.create_unicode_buffer("\0".join(os.path.abspath(p) for p in paths) + "\0")
    # 元に戻せる形で・確認なし・進み具合なし。ごみ箱の無い場所で完全に消えるときだけ Windows が尋ねる
    op = Op(None, 3, ctypes.addressof(src), None, 0x40 | 0x10 | 0x4 | 0x4000, 0, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or op.aborted:
        raise OSError("ごみ箱に入れられませんでした。")


def splash(limit=20):
    """起動画面: 模型の箱が奥から組み上がる。"""
    import tkinter as tk
    W, H = 460, 270
    r = tk.Tk()
    r.overrideredirect(True)
    r.attributes("-topmost", True)
    r.geometry(f"{W}x{H}+{(r.winfo_screenwidth() - W) // 2}+{(r.winfo_screenheight() - H) // 2}")
    c = tk.Canvas(r, width=W, height=H, bg="#12303d", highlightthickness=0)
    c.pack()
    x0, y0, x1, y1 = 150, 62, 310, 152               # 奥の面
    walls = [((0, 0), (W, 0), (x1, y0), (x0, y0), "#e3eff4"), ((0, H), (W, H), (x1, y1), (x0, y1), "#a9cbd9"),
             ((0, 0), (0, H), (x0, y1), (x0, y0), "#b3d0dd"), ((W, 0), (W, H), (x1, y1), (x1, y0), "#cde2eb")]
    ids = [c.create_polygon(0, 0, 0, 0, fill=w[4]) for w in walls]
    edges = [c.create_line(0, 0, 0, 0, fill="#ffce3a", width=4, capstyle="round") for _ in range(4)]
    c.create_rectangle(x0, y0, x1, y1, fill="#fff", outline="#ffce3a", width=4)
    c.create_text(W // 2, (y0 + y1) // 2, text="Diorama", fill="#12303d", font=("UD Digi Kyokasho NP-B", 24))
    c.create_text(W // 2, H - 44, text="模型を組み立てています …", fill="#12303d", font=("BIZ UDPGothic", 11))
    start, seen = time.monotonic(), []

    def step():
        now = time.monotonic()
        e = 1 - (1 - min(1, (now - start) / 0.7)) ** 3
        for (a, b, p, q, _), i, line in zip(walls, ids, edges):
            # 奥の縁から手前へ面が伸びる
            far = [(v[0] + (t[0] - v[0]) * e, v[1] + (t[1] - v[1]) * e) for v, t in ((q, a), (p, b))]
            c.coords(i, *far[0], *far[1], *p, *q)
        for line, (v, t) in zip(edges, (((x0, y0), (0, 0)), ((x1, y0), (W, 0)), ((x0, y1), (0, H)), ((x1, y1), (W, H)))):
            c.coords(line, *v, v[0] + (t[0] - v[0]) * e, v[1] + (t[1] - v[1]) * e)
        if not seen and find_window(TITLE):
            seen.append(now)
        if now - start > limit or seen and now - seen[0] > 0.5:
            return r.destroy()
        r.after(16 if e < 1 else 80, step)
    step()
    r.mainloop()


if __name__ == "__main__" and sys.platform == "win32":
    splash()
