#!/usr/bin/env python3
"""diorama.py のカメラ撮影。実物のカメラは開かず、cv2.VideoCapture を差し替える。"""
import io, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import diorama


class _Cam:
    def __init__(self, frame):
        self.frame, self.released = frame, False

    def isOpened(self): return self.frame is not None
    def set(self, *a): return True
    def read(self): return self.frame is not None, self.frame
    def release(self): self.released = True


class TestCapture(unittest.TestCase):
    def _run(self, frame):
        cam = _Cam(frame)
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()), \
                mock.patch.object(cv2, "VideoCapture", return_value=cam):
            path = os.path.join(d, "shot.jpg")
            try:
                diorama.capture(path, wait=0)
                return cv2.imread(path), cam
            except SystemExit as e:
                self.assertFalse(os.path.exists(path))
                return str(e), cam

    def test_saves_a_frame_and_releases_camera(self):
        img, cam = self._run(np.full((90, 160, 3), 120, np.uint8))
        self.assertEqual(img.shape, (90, 160, 3))
        self.assertTrue(cam.released)

    def test_busy_camera_is_explained(self):
        msg, cam = self._run(None)
        self.assertIn("--camera", msg)
        self.assertTrue(cam.released)

    def test_closed_shutter_is_not_used(self):
        msg, _ = self._run(np.zeros((90, 160, 3), np.uint8))
        self.assertIn("真っ暗", msg)


class TestPhotoSource(unittest.TestCase):
    """既定はカメラで撮影。--image を渡したときはカメラを開かない。"""

    def _run(self, *args):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(diorama, "capture") as cap, \
                mock.patch.object(diorama.subprocess, "run") as run, \
                mock.patch.object(sys, "argv", ["diorama.py", "--n", "0", "--outdir", d, *args]):
            run.return_value.returncode = 0
            with self.assertRaises(SystemExit):
                diorama.main()
        cmd = run.call_args.args[0]
        return cap, cmd[cmd.index("--image") + 1]

    def test_default_takes_a_photo_and_uses_it(self):
        cap, used = self._run()
        self.assertEqual(cap.call_args.args, (used, 0))

    def test_given_image_is_used_without_camera(self):
        cap, used = self._run("--image", __file__)
        cap.assert_not_called()
        self.assertEqual(used, __file__)


if __name__ == "__main__":
    unittest.main()
