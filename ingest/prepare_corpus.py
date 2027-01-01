"""
Build corpus/ from the FastAPI tutorial docs (MIT licence), pinned to one release.

Run from the repo root:  python ingest/prepare_corpus.py
"""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

TAG = "0.170.9"
REPO = "https://github.com/fastapi/fastapi.git"
OUT = Path(__file__).resolve().parent.parent / "corpus"
PREFIX = "tutorial"
MAX_CHARS = 5000  # keeps a chunk within the embedding model's input limit

INCLUDE = re.compile(r"^\{\*\s+(\S+)(.*?)\*\}\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*(?:\{\s*#[^}]*\})?\s*$")
HTML = re.compile(r"</?(?:abbr|dfn|span|font|div|img|a|u|b|strong|em)\b[^>]*>")


def include_code(docs_dir: Path, path: str, options: str) -> list[str]:
    """Replace a {* file ln[1:5,8] *} line with the real code."""
    source = (docs_dir.parent / path).resolve()  # paths are relative to docs/en
    code = source.read_text(encoding="utf-8").splitlines()
    wanted = re.search(r"ln\[([^\]]*)\]", options)
    if wanted:
        picked = []
        for part in wanted.group(1).split(","):
            start, _, end = part.partition(":")
            picked += code[int(start) - 1 : int(end or start)]
        code = picked
    ticks = "````" if any("```" in line for line in code) else "```"
    return [f"{ticks}python", *code, ticks]


def sections(text: str, docs_dir: Path) -> list[tuple[str, list[str]]]:
    """Return [(heading path, lines)], ignoring '#' lines inside code blocks."""
    out, path, body, fence = [], {}, [], None

    def flush():
        if "".join(body).strip():
            out.append((" > ".join(path[k] for k in sorted(path)), body.copy()))
        body.clear()

    for line in text.splitlines():
        marker = FENCE.match(line)
        if fence:
            body.append(line)
            if marker and line.strip().startswith(fence) and set(line.strip()) == {fence[0]}:
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            body.append(line)
            continue
        inc = INCLUDE.match(line)
        if inc:
            body += include_code(docs_dir, inc.group(1), inc.group(2))
            continue
        head = HEADING.match(line)
        if head:
            flush()
            level = len(head.group(1))
            path = {k: v for k, v in path.items() if k < level}
            path[level] = HTML.sub("", head.group(2))
            continue
        if line.startswith("///"):
            title = line.partition("|")[2].strip()
            body.append(title)
            continue
        body.append(HTML.sub("", line))
    flush()
    return out


def split_long(lines: list[str]) -> list[str]:
    """Split on blank lines outside code blocks once a part gets large."""
    parts, current, fence = [], [], None
    for line in lines:
        marker = FENCE.match(line)
        if marker and not fence:
            fence = marker.group(1)
        elif marker and line.strip().startswith(fence):
            fence = None
        current.append(line)
        if not fence and not line.strip() and len("\n".join(current)) > MAX_CHARS * 0.6:
            parts.append("\n".join(current).strip())
            current = []
    parts.append("\n".join(current).strip())
    return [p for p in parts if p]


def main():
    OUT.mkdir(exist_ok=True)
    foreign = [p.name for p in OUT.glob("*.md") if not p.name.startswith(PREFIX)]
    if foreign:
        raise SystemExit(f"Remove the old corpus first (git rm -r corpus): {foreign}")

    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1", "--branch", TAG, REPO, tmp], check=True)
        docs_dir = Path(tmp) / "docs" / "en" / "docs"
        for old in OUT.glob(f"{PREFIX}*.md"):
            old.unlink()
        files = sorted((docs_dir / "tutorial").rglob("*.md"))
        chunks, largest = 0, 0
        for src in files:
            result = []
            for heading, lines in sections(src.read_text(encoding="utf-8"), docs_dir):
                for n, part in enumerate(split_long(lines), 1):
                    suffix = f" (part {n})" if n > 1 else ""
                    result.append(f"## {heading}{suffix}\n\n{part}\n")
                    chunks, largest = chunks + 1, max(largest, len(part))
            name = "_".join(src.relative_to(docs_dir).parts)
            (OUT / name).write_text("\n".join(result), encoding="utf-8")
        shutil.copy(Path(tmp) / "LICENSE", OUT / "FASTAPI_LICENSE.txt")

    print(f"{len(files)} files, {chunks} chunks, largest {largest} characters, FastAPI {TAG}")


if __name__ == "__main__":
    main()