# -*- coding: utf-8 -*-
"""测试装夹：把插件根目录放进 sys.path，这样 core 包能脱离宿主独立导入。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
