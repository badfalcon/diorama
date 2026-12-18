"""Diorama のインストーラー installer/build/Diorama-setup.exe を作る。

要るもの(作る PC だけ): Windows 版の Python(python.org のもの。tkinter を写すため)、
pip install pynsist、NSIS(winget install NSIS.NSIS)。
    python installer/build.py
"""
import configparser
import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = sys.base_prefix
cfg = configparser.ConfigParser()
cfg.read(os.path.join(HERE, "installer.cfg"), encoding="utf-8")
want = cfg["Python"]["version"]
if platform.python_version() != want:
    sys.exit(f"Python {want} で動かしてください(tkinter を同じ版から写すため)。いまは {platform.python_version()} です。")
skip = shutil.ignore_patterns("__pycache__", "test*", "idle_test", "*.lib", "*.sh", "nmake",
                              "tzdata", "demos")     # 時刻帯の表と tk の見本は使わない

# embeddable 版の Python には tkinter(起動画面・保存先の選択)が無いので、この Python から写す。
# pynsist_pkgs/ は pkgs/ に、tcl/ は Python/tcl に入る(tkinter が sys.base_prefix/tcl を探す)
pkgs = os.path.join(HERE, "pynsist_pkgs")
tcl = os.path.join(HERE, "tcl")
for d in (pkgs, tcl, os.path.join(HERE, "build")):
    shutil.rmtree(d, ignore_errors=True)
shutil.copytree(os.path.join(BASE, "Lib", "tkinter"), os.path.join(pkgs, "tkinter"), ignore=skip)
for f in ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll"):   # zlib1 は tcl が使う
    shutil.copy2(os.path.join(BASE, "DLLs", f), pkgs)
shutil.copytree(os.path.join(BASE, "tcl"), tcl, ignore=skip)

sys.exit(subprocess.run([sys.executable, "-X", "utf8", "-m", "nsist", os.path.join(HERE, "installer.cfg")]).returncode)
