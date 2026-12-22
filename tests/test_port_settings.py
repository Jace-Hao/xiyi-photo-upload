# -*- coding: utf-8 -*-
"""
tests/test_port_settings.py
===========================
调试端口设置功能的回归验证：
  1. 端口解析边界（纯数字、1~65535）；
  2. 界面【调试端口】弹窗保存后写入 config.json，并同步更新调试启动脚本；
  3. 自动启动洗衣管家时 --remote-debugging-port 跟随配置端口。

约束：只用标准库；配置与 bat 全部复制到 tempfile 临时目录，不碰真实文件；
无 tkinter 的 Python 环境自动跳过 UI 用例。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

try:
    import tkinter as tk
    from tkinter import ttk
    import main as _main
except Exception:
    tk = None
    ttk = None
    _main = None


@unittest.skipIf(_main is None, "当前 Python 缺少 tkinter，跳过端口设置动态验证")
class TestPortSettings(unittest.TestCase):
    def test_01_parse_port_valid(self):
        for text, expected in (("9223", 9223), ("1", 1), ("65535", 65535), (" 8080 ", 8080)):
            self.assertEqual(_main.App._parse_port(text), expected)

    def test_02_parse_port_invalid(self):
        for text in ("", "0", "65536", "-1", "abc", "9223.5", "80a"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                _main.App._parse_port(text)

    def test_03_dialog_saves_config_and_syncs_bat(self):
        with tempfile.TemporaryDirectory() as td:
            shutil.copy(os.path.join(_PROJECT_ROOT, "config.json"), td)
            shutil.copy(os.path.join(_PROJECT_ROOT, "启动洗衣管家-调试模式.bat"), td)
            orig_dir = _main.BASE_DIR
            _main.BASE_DIR = td
            app = None
            try:
                app = _main.App()
                self.assertEqual(app.btn_port.cget("text"), "调试端口 9223…")
                app.on_port_settings()
                wins = [w for w in app.winfo_children() if isinstance(w, tk.Toplevel)]
                self.assertEqual(len(wins), 1)
                win = wins[0]

                def walk(w):
                    for c in w.winfo_children():
                        yield c
                        yield from walk(c)

                widgets = list(walk(win))
                ent = next(c for c in widgets if isinstance(c, ttk.Entry))
                save = next(c for c in widgets
                            if isinstance(c, ttk.Button) and c.cget("text") == "保存")
                ent.delete(0, "end")
                ent.insert(0, "9444")
                save.invoke()

                with open(os.path.join(td, "config.json"), encoding="utf-8") as f:
                    self.assertEqual(json.load(f)["cdp"]["port"], 9444)
                with open(os.path.join(td, "启动洗衣管家-调试模式.bat"), encoding="utf-8") as f:
                    self.assertIn("--remote-debugging-port=9444", f.read())
                self.assertEqual(app.btn_port.cget("text"), "调试端口 9444…")
            finally:
                if app is not None:
                    app.after(20, app.destroy)
                    app.mainloop()
                _main.BASE_DIR = orig_dir

    def test_04_launch_app_debug_uses_given_port(self):
        app = _main.App.__new__(_main.App)
        with mock.patch.object(_main.subprocess, "Popen") as popen:
            app._launch_app_debug("xygjwinapp.exe", "D:\\app", 9444)
        popen.assert_called_once_with(
            ["xygjwinapp.exe", "--remote-debugging-port=9444"], cwd="D:\\app")


if __name__ == "__main__":
    unittest.main(verbosity=2)
