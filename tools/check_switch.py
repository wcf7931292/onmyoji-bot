"""只读检查界面切换，所有设置写入临时目录。"""
import sys
import os
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gui

with TemporaryDirectory() as folder:
    gui.LOGDIR = Path(folder)
    app = gui.App()
    app.withdraw()
    app.update_idletasks()
    print(app.title(), app.client_box.winfo_reqwidth())
    assert app.client_box.winfo_reqwidth() > 50
    for i, label in enumerate(("桌面版", "MuMu 安卓", "桌面版", "MuMu 安卓")):
        app.client_var.set(label)
        app._switch_client()
        assert os.getenv("ONMYOJI_CLIENT") == gui.CLIENTS[label]
        assert app.title().endswith(label)
        expected = "7" if label == "桌面版" else "12"
        assert app.runs_var.get() == ("0" if i < 2 else expected)
        if i >= 2:
            assert app.dry_var.get() == (label == "MuMu 安卓")
        app.dry_var.set(label == "MuMu 安卓")
        app.runs_var.set(expected)
        app._set_running(True)
        assert str(app.client_box.cget("state")) == "disabled"
        app._set_running(False)
        assert str(app.client_box.cget("state")) == "readonly"
    app.destroy()
