"""T6 —— 文档拆分后的死链检查（scripts/check_doc_links.py 必须全绿）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_doc_links                            # noqa: E402


def test_repo_markdown_has_no_dead_links():
    problems = check_doc_links.check_paths(ROOT)
    assert problems == [], "\n".join(
        f"{p['file']}:{p['line']} [{p['text']}]({p['target']}) —— {p['reason']}"
        for p in problems
    )


def test_known_bad_anchor_is_detected(tmp_path):
    """自检：缺失锚点/缺失文件确实会被报出来（避免检查器空转）。"""
    (tmp_path / "a.md").write_text("# 标题\n\n[好](#标题) [坏](#不存在)\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("[缺文件](missing.md)\n", encoding="utf-8")

    problems = check_doc_links.check_paths(tmp_path)
    targets = {(p["target"], p["reason"].split(":")[0]) for p in problems}
    assert any(t == "#不存在" for t, _ in targets)
    assert any(t == "missing.md" for t, _ in targets)
