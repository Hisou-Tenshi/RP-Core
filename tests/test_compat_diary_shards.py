# SPDX-License-Identifier: AGPL-3.0-only
"""公开兼容运行时的日记月分片回归。

私密 Tenshi 仓的 tests/test_tenshi_notes_plaintext.py 覆盖完整运行时；这里在
干净子进程里单独加载 rp_core 打包的 compat_runtime，确认镜像没有漏掉常量或
读写逻辑，且旧月份仍能通过合并后的列表被检索/注入。
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPAT_SRC = REPO_ROOT / "src" / "rp_core" / "compat_runtime" / "src"

_WRITE_DIARY = textwrap.dedent(
    """
    import json
    from pathlib import Path

    try:
        import tenshi_reply as tr
    except ImportError as exc:
        print(f"optional dependency missing: {exc}")
        raise SystemExit(77)

    entries = [
        {"id": "2026-12-02", "text": "十二月二"},
        {"id": "2026-12-01", "text": "十二月一"},
        {"id": "2026-11-01", "text": "十一月的开头"},
        {"id": "2026-10-31", "text": "十月的最后一天"},
        {"id": "2026-10-30", "text": "十月的末尾"},
    ]
    err = tr._save_tenshi_note_entries(entries)
    assert err is None, err
    loaded, err = tr._load_tenshi_note_entries()
    assert err is None, err
    assert [item["id"] for item in loaded] == [item["id"] for item in entries]
    # 按日期范围检索记忆时走的就是这个合并列表；旧月份必须还能同步注入。
    injected = tr._format_notes_for_date_prefixes(loaded, {"2026-10-31"})
    assert "十月的最后一天" in injected, injected
    print(len(loaded))
    """
)


def test_compat_runtime_splits_diary_by_month_and_keeps_old_months_readable(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "character.json").write_text(
        json.dumps({"id": "tenshi", "name": "测试", "instructions": "测试"}), encoding="utf-8"
    )
    (tmp_path / "Tenshi.json").write_text("[]", encoding="utf-8")
    (tmp_path / "data/knowledge_base.json").write_text("{}", encoding="utf-8")
    (tmp_path / "data/tenshi_log.json").write_text("[]", encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "RP_RUNTIME_ROOT": str(tmp_path),
            "RP_CHARACTER_PATH": str(tmp_path / "character.json"),
            "RP_EXTERNAL_PERSISTENCE": "1",
            "RP_SHADOW": "1",
            "RP_UNIT_TESTS": "1",
            "ADMIN_ID": "1",
            "PYTHONPATH": str(COMPAT_SRC),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", _WRITE_DIARY],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode == 77:
        import pytest

        pytest.skip(result.stdout.strip() or "compat runtime optional dependency missing")
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

    root_entries = json.loads((tmp_path / "Tenshi.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in root_entries] == ["2026-12-02", "2026-12-01"]

    archive = tmp_path / "data/archive"
    for month, expected_ids in (
        ("2026-10", ["2026-10-31", "2026-10-30"]),
        ("2026-11", ["2026-11-01"]),
    ):
        json_path = archive / f"tenshi_diary-{month}.json"
        assert [
            item["id"] for item in json.loads(json_path.read_text(encoding="utf-8"))
        ] == expected_ids
        with gzip.open(str(json_path) + ".gz", "rt", encoding="utf-8") as handle:
            assert [item["id"] for item in json.load(handle)] == expected_ids
