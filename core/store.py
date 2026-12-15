# -*- coding: utf-8 -*-
"""存档：原子写、留备份、按需迁移。

设计取舍：
- 单文件 JSON：一个世界一份 `state.json`，人可以直接看、直接改、直接贴给我排障。
- 原子写：先写同目录临时文件再 os.replace，断电不会留半截文件。
- 一轮备份：每次保存把上一版挪成 `state.json.bak`，写坏了还能退回。
- 事件append-only：`events-YYYYMM.jsonl` 只追加，用于事后复盘（不进 state）。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from .models import WorldState, now_iso

STATE_FILE = "state.json"
BACKUP_FILE = "state.json.bak"


def resolve_data_dir(base: str | Path) -> Path:
    """确保数据目录存在并返回它。base 由宿主传入（插件数据目录）。"""
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def state_path(data_dir: str | Path) -> Path:
    return resolve_data_dir(data_dir) / STATE_FILE


def load_state(data_dir: str | Path) -> Optional[WorldState]:
    """读档。文件不存在返回 None；文件损坏尝试用备份，仍失败则抛出并保留现场。"""
    path = state_path(data_dir)
    for candidate in (path, path.with_name(BACKUP_FILE)):
        if not candidate.exists():
            continue
        try:
            raw = candidate.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("存档顶层不是对象")
            return WorldState.from_dict(data)
        except Exception as exc:  # noqa: BLE001 - 读档失败要能退回备份
            if candidate is path and path.with_name(BACKUP_FILE).exists():
                continue
            raise ValueError(f"存档无法解析：{candidate}（{exc}）") from exc
    return None


def save_state(state: WorldState, data_dir: str | Path, backup: bool = True) -> Path:
    """原子写入。返回最终路径。"""
    d = resolve_data_dir(data_dir)
    target = d / STATE_FILE
    payload = json.dumps(state.to_dict(), ensure_ascii=False, indent=2, sort_keys=False)

    if backup and target.exists():
        try:
            shutil.copy2(target, d / BACKUP_FILE)
        except OSError:
            pass  # 备份失败不该阻止主流程

    fd, tmp_name = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=str(d))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        finally:
            raise
    return target


def append_event_log(data_dir: str | Path, events: list, at: Optional[datetime] = None) -> Path:
    """把事件追加到当月 jsonl。一行一条，方便 grep。"""
    d = resolve_data_dir(data_dir)
    at = at or datetime.now()
    path = d / f"events-{at:%Y%m}.jsonl"
    if not events:
        return path
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        for ev in events:
            row: Dict[str, Any] = ev if isinstance(ev, dict) else getattr(ev, "to_dict", lambda: {})()
            row.setdefault("logged_at", now_iso())
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def clear_state(data_dir: str | Path) -> None:
    """重开一局：把现有存档挪到 archive/ 而不是删掉（工作区规范：不永久删除）。"""
    d = resolve_data_dir(data_dir)
    target = d / STATE_FILE
    if not target.exists():
        return
    archive = d / "archive"
    archive.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.move(str(target), str(archive / f"state-{stamp}.json"))
    bak = d / BACKUP_FILE
    if bak.exists():
        shutil.move(str(bak), str(archive / f"state-{stamp}.json.bak"))


__all__ = [
    "STATE_FILE", "BACKUP_FILE", "resolve_data_dir", "state_path",
    "load_state", "save_state", "append_event_log", "clear_state",
]
