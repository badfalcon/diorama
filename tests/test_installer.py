"""インストール版で動くこと。

インストーラーが入れる Python(embeddable 版)は、起動したスクリプトの場所を sys.path に足さない。
-P で同じ状態にして、入口と、生成で別プロセスとして動かすスクリプトが部品を読めるかを見る。
"""
import os, re, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(script, then=""):
    code = f"import runpy, sys; runpy.run_path(sys.argv[1], run_name='check'); {then}"
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([sys.executable, "-P", "-c", code, os.path.join(ROOT, script)],
                              cwd=cwd, capture_output=True, text=True, encoding="utf-8")


class ScriptFolderNotOnPath(unittest.TestCase):
    def test_app(self):
        p = run("app.py")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_estimate_angle_generate(self):
        p = run(os.path.join("core", "estimate_angle.py"), "import room_lines, generate")
        self.assertEqual(p.returncode, 0, p.stderr)


CFG = os.path.join(ROOT, "installer", "installer.cfg")


@unittest.skipUnless(os.path.exists(CFG), "入れた先には installer.cfg が無い")
class Version(unittest.TestCase):
    def test_screen_and_installer_agree(self):
        with open(CFG, encoding="utf-8") as f, open(os.path.join(ROOT, "app.py"), encoding="utf-8") as g:
            shown = re.search(r'^VERSION = "(.+?)"', g.read(), re.M)[1]
            self.assertEqual(re.search(r"^version=(.+)$", f.read(), re.M)[1].strip(), shown)


if __name__ == "__main__":
    unittest.main()
