"""カメラの映像から人だけを抜く(つくった背景に自分を重ねて、Meet での見え方を確かめるため)。

models/ の小さなモデル(MediaPipe Selfie Segmenter 横長版、250KB)を、OpenCV だけで動かす。
CPU で 1 枚 0.03 秒ほど。映像はこの PC の外に出さず、保存もしない。
"""
import os
import threading

import cv2
import numpy as np

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "selfie_segmenter_landscape.tflite")
_net, _lock = None, threading.Lock()


def mask(img):
    """人のところが 255、背景が 0 の絵(img と同じ大きさ)。縁は写真の境目に沿った半透明。"""
    global _net
    x = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), (256, 144), interpolation=cv2.INTER_AREA)
    with _lock:
        if _net is None:
            with open(MODEL, "rb") as f:            # 日本語のパスでも読めるように、中身で渡す
                _net = cv2.dnn.readNetFromTFLite(np.frombuffer(f.read(), np.uint8))
        _net.setInput(cv2.dnn.blobFromImage(x.astype(np.float32) / 255))
        p = _net.forward().reshape(144, 256)
    h, w = img.shape[:2]
    p = cv2.resize(p, (w, h), interpolation=cv2.INTER_LINEAR)
    p = _guided(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255, p, max(2, w // 100), 1e-3)
    return (np.clip((p - .35) / .4, 0, 1) * 255).astype(np.uint8)


def _guided(guide, p, r, eps):
    """粗い輪郭を、写真の実際の境目に合わせる(guided filter)。"""
    def mean(x):
        return cv2.blur(x, (2 * r + 1, 2 * r + 1))
    mg, mp = mean(guide), mean(p)
    a = (mean(guide * p) - mg * mp) / (mean(guide * guide) - mg * mg + eps)
    return mean(a) * guide + mean(mp - a * mg)
