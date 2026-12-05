"""测试公共夹具：统一测试库路径，避免各模块各自 CORKFLOAT_DB 互相覆盖。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
# 仅在外部未指定时设置，保证单模块与全量运行使用同一个库。
os.environ.setdefault("CORKFLOAT_DB", _tmp.name)
TEST_DB_PATH = Path(os.environ["CORKFLOAT_DB"])
