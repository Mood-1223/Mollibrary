"""SCHEDULE_PATH 环境覆盖的离线回归。

webui.server 在 import 时即实例化 SCHEDULER（读 SCHEDULE_PATH）；E2E 宿主依赖
BBM_WEBUI_SCHEDULE_PATH 在导入前指向临时根，否则首个 SCHEDULER 会按仓库默认
webui/schedule.json 建立状态。用 importlib.reload 验证覆盖与默认两个分支，
finally 中恢复模块原状，绝不写入真实路径。
"""

from __future__ import annotations

import importlib
from pathlib import Path

from webui import server

DEFAULT_SCHEDULE_PATH = Path(server.__file__).resolve().parent / "schedule.json"


def test_schedule_path_env_override_and_default(tmp_path, monkeypatch):
    override = tmp_path / "schedule.json"
    monkeypatch.setenv("BBM_WEBUI_SCHEDULE_PATH", str(override))
    try:
        importlib.reload(server)
        assert server.SCHEDULE_PATH == override
        # 导入期 SCHEDULER 必须已绑定覆盖路径：落盘写进临时根，而非仓库默认。
        server.SCHEDULER.start_hm = "01:23"
        server.SCHEDULER.save()
        assert override.is_file()
    finally:
        monkeypatch.undo()
        importlib.reload(server)
    assert server.SCHEDULE_PATH == DEFAULT_SCHEDULE_PATH
