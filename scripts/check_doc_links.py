"""文档死链检查 —— 校验仓库内 Markdown 的相对链接与页内锚点。

检查对象：
  · 相对文件/目录链接：目标路径必须存在；
  · 指向 Markdown 的锚点（`file.md#anchor` / `#anchor`）：目标文档里必须有对应标题锚点
    （按 GitHub 风格 slug：转小写、去掉标点、空格转 `-`，重复标题追加 `-1`）；
  · 跳过外部链接（`http(s):` / `mailto:` / `data:` 等）、`//` 协议相对链接与代码块内的示例。

用法：
  python scripts/check_doc_links.py                 # 扫描仓库内全部 Markdown
  python scripts/check_doc_links.py README.md docs  # 只检查指定文件/目录
  python scripts/check_doc_links.py --list-anchors docs/spec/protocol.md
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

# 默认不扫描的目录（生成物 / 历史归档 / 缓存）
_SKIP_DIRS = {"out", "__pycache__", ".git", ".pytest_cache", ".workbuddy", ".venv", "node_modules"}

_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def github_slug(text: str) -> str:
    """标题文本 → GitHub 风格锚点：转小写、保留字母数字/中文/下划线/连字符、空格转 `-`。"""
    lowered = text.strip().lower()
    kept = "".join(ch for ch in lowered if ch.isalnum() or ch in ("_", "-", " ") or ord(ch) > 127)
    # 非 alnum/非 ASCII 符号（如中文标点、（）`,/）去掉；保留 \w 语义（中文 isalnum 为 True）
    cleaned = "".join(ch for ch in kept if ch.isalnum() or ch in ("_", "-", " "))
    return cleaned.replace(" ", "-")


def extract_headings(text: str) -> List[Tuple[int, str]]:
    """Markdown 文本 → [(level, heading_text)]，忽略围栏代码块里的 # 行。"""
    headings: List[Tuple[int, str]] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if m:
            title = _INLINE_CODE_RE.sub(lambda mm: mm.group(0).strip("`"), m.group(2)).strip()
            headings.append((len(m.group(1)), title))
    return headings


def doc_anchors(text: str) -> Set[str]:
    """文档内可用锚点集合：标题 slug（重复加 -1/-2）+ 显式 HTML id/name。"""
    anchors: Set[str] = set()
    seen: Dict[str, int] = {}
    for _, title in extract_headings(text):
        base = github_slug(title)
        count = seen.get(base, 0)
        slug = base if count == 0 else f"{base}-{count}"
        seen[base] = count + 1
        anchors.add(slug)
    anchors.update(re.findall(r'<a[^>]+(?:id|name)=["\']([^"\']+)["\']', text))
    return anchors


def _strip_code(text: str) -> str:
    """把围栏代码块与行内代码替换成空内容（保留换行，以免行号偏移）。"""
    out: List[str] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            out.append("")
            continue
        if in_fence:
            out.append("")
            continue
        out.append(_INLINE_CODE_RE.sub("", line))
    return "\n".join(out)


def iter_markdown(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*.md")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        yield path


def _resolve_target(root: Path, source: Path, target: str) -> Tuple[Optional[Path], str]:
    """链接目标 → (目标文件或目录, 锚点)。"""
    path_part, _, anchor = target.partition("#")
    path_part = unquote(path_part)
    anchor = unquote(anchor)
    if not path_part:
        return source, anchor
    candidate = (source.parent / path_part).resolve() if not path_part.startswith("/") else (root / path_part.lstrip("/")).resolve()
    return candidate, anchor


def check_file(root: Path, source: Path, anchor_cache: Dict[Path, Set[str]]) -> List[Dict[str, object]]:
    """检查单个 Markdown 文件 → 问题列表 [{file, line, target, reason}]。"""
    raw = source.read_text("utf-8")
    stripped = _strip_code(raw)
    problems: List[Dict[str, object]] = []

    for line_no, line in enumerate(stripped.splitlines(), start=1):
        for m in _LINK_RE.finditer(line):
            text, target = m.group(1).strip(), m.group(2).strip()
            if not target or target.startswith("#") and len(target) == 1:
                continue
            if target.startswith("//") or _SCHEME_RE.match(target):
                continue

            dest, anchor = _resolve_target(root, source, target)
            if dest is None:
                problems.append({"file": source, "line": line_no, "text": text,
                                 "target": target, "reason": "无法解析目标路径"})
                continue
            if not dest.exists():
                problems.append({"file": source, "line": line_no, "text": text,
                                 "target": target, "reason": f"目标不存在: {dest}"})
                continue
            if anchor and dest.suffix.lower() == ".md":
                if dest not in anchor_cache:
                    anchor_cache[dest] = doc_anchors(dest.read_text("utf-8"))
                if anchor not in anchor_cache[dest]:
                    problems.append({"file": source, "line": line_no, "text": text,
                                     "target": target,
                                     "reason": f"锚点不存在于 {dest.relative_to(root)}: #{anchor}"})
    return problems


def check_paths(root: Path, paths: Optional[List[Path]] = None) -> List[Dict[str, object]]:
    """检查指定文件/目录（缺省扫描整个仓库的 Markdown）→ 问题列表。"""
    files: List[Path] = []
    if paths:
        for p in paths:
            p = p if p.is_absolute() else root / p
            if p.is_dir():
                files.extend(sorted(q for q in p.rglob("*.md")
                                    if not any(part in _SKIP_DIRS for part in q.relative_to(root).parts)))
            elif p.suffix.lower() == ".md" and p.exists():
                files.append(p)
    else:
        files = list(iter_markdown(root))
    cache: Dict[Path, Set[str]] = {}
    problems: List[Dict[str, object]] = []
    for f in files:
        problems.extend(check_file(root, f, cache))
    return problems


def _rel(root: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="检查仓库 Markdown 的相对链接与锚点（死链检查）。",
        epilog="示例: python scripts/check_doc_links.py 或 python scripts/check_doc_links.py README.md docs",
    )
    parser.add_argument("paths", nargs="*", help="要检查的文件或目录（缺省扫描仓库内全部 Markdown）")
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录（默认脚本所在仓库）")
    parser.add_argument("--list-anchors", metavar="FILE", help="只打印某个 Markdown 的可用锚点，不做检查")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if args.list_anchors:
        target = Path(args.list_anchors)
        target = target if target.is_absolute() else root / target
        for heading in doc_anchors(target.read_text("utf-8")):
            print(heading)
        return 0

    paths = [Path(p) for p in args.paths] if args.paths else None
    problems = check_paths(root, paths)
    if not problems:
        checked = len(paths) if paths else len(list(iter_markdown(root)))
        print(f"OK：未发现死链（扫描 {checked} 个条目）")
        return 0
    print(f"发现 {len(problems)} 条死链：")
    for item in problems:
        print(f"  {_rel(root, Path(str(item['file'])))}:{item['line']} "
              f"[{item['text']}]({item['target']}) —— {item['reason']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
