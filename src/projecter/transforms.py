"""Markdown projections which never mutate a source note."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Callable, Iterator, Mapping

from .frontmatter import edit_note_metadata
from .models import NoteDocument
from .notes import parse_note


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*(?:\r?\n)?$")
INLINE_CODE = re.compile(r"(`+)(?!`)([\s\S]*?)(?<!`)\1(?!`)")
MATH = re.compile(r"(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$|(?<!\\)\$(?!\$)[^\r\n$]+?(?<!\\)\$")


def filter_body(body: str, settings: Mapping[str, Any]) -> str:
    if settings.get("remove_comments", True):
        body = _remove_comments(body)
    if settings.get("remove_todos", False):
        body = _remove_todos(body)
    sections = [re.compile(pattern) for pattern in settings["remove_sections"]]
    lines = [re.compile(pattern) for pattern in settings["remove_lines"]]
    result: list[str] = []
    fence: tuple[str, int] | None = None
    skipping: int | None = None
    for line in body.splitlines(keepends=True):
        marker = FENCE.match(line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = (token[0], len(token))
            elif token[0] == fence[0] and len(token) >= fence[1] and not line[marker.end():].strip():
                fence = None
            if skipping is None:
                result.append(line)
            continue
        if fence is not None or line.startswith(("    ", "\t")):
            if skipping is None:
                result.append(line)
            continue
        heading = HEADING.match(line)
        if skipping is not None:
            if heading is None or len(heading[1]) > skipping:
                continue
            skipping = None
        if heading and any(pattern.search(INLINE_CODE.sub("\ufffc", heading[2])) for pattern in sections):
            skipping = len(heading[1])
            continue
        # A line containing code is kept: filtering must not erase code examples.
        if "`" not in line and any(pattern.search(line) for pattern in lines):
            continue
        result.append(line)
    return "".join(result)


@dataclass(frozen=True)
class _BodyLine:
    raw: str
    quote_depth: int
    indent: int
    text: str
    code: bool
    item_content_indent: int | None = None


def _body_lines(text: str) -> Iterator[_BodyLine]:
    """Track list indentation so nested items are not mistaken for code."""
    lists: dict[int, list[tuple[int, int]]] = {}
    fence: tuple[int, str, int] | None = None
    previous_depth = 0
    for raw in text.splitlines(keepends=True):
        prefix = re.match(r"^([ \t]*)((?:>[ \t]?)*)(.*)", raw)
        leading, quotes, remainder = prefix.groups()
        depth = quotes.count(">")
        padding = re.match(r"^[ \t]*", remainder)[0]
        indent = len((leading + padding).expandtabs(4))
        content = remainder[len(padding):].rstrip("\r\n")
        if depth < previous_depth:
            lists = {key: value for key, value in lists.items() if key <= depth}
            if fence is not None and fence[0] > depth:
                fence = None
        previous_depth = depth
        marker = re.match(r"(`{3,}|~{3,})", content)
        if fence is not None:
            if (depth == fence[0] and marker and marker[1][0] == fence[1]
                    and len(marker[1]) >= fence[2] and not content[marker.end():].strip()):
                fence = None
            yield _BodyLine(raw, depth, indent, content, True)
            continue
        stack = lists.setdefault(depth, [])
        if content:
            while stack and indent < stack[-1][1]:
                stack.pop()
        code = bool(content) and indent >= (stack[-1][1] + 4 if stack else 4)
        if marker and not code:
            fence = (depth, marker[1][0], len(marker[1]))
            yield _BodyLine(raw, depth, indent, content, True)
            continue
        item = None if code else re.match(r"(?:[-+*]|\d+[.)])([ \t]+)", content)
        item_indent = indent + len(item[0].expandtabs(4)) if item else None
        if item_indent is not None:
            stack.append((indent, item_indent))
        yield _BodyLine(raw, depth, indent, content, code, item_indent)


def _mask_code(text: str) -> str:
    """Hide code delimiters and content while preserving document offsets."""
    masked: list[str] = []
    prose: list[str] = []

    def flush() -> None:
        if prose:
            masked.append(INLINE_CODE.sub(lambda match: "\x00" * len(match[0]), "".join(prose)))
            prose.clear()

    for line in _body_lines(text):
        if line.code:
            flush()
            masked.append("\x00" * len(line.raw))
        else:
            prose.append(line.raw)
    flush()
    return "".join(masked)


def _remove_comments(text: str) -> str:
    # Code inside a comment is removed with that comment; delimiters wholly
    # inside code stay literal.
    result: list[str] = []
    cursor = 0
    for match in re.finditer(r"%%[\s\S]*?%%", _mask_code(text)):
        result.append(text[cursor:match.start()])
        cursor = match.end()
    result.append(text[cursor:])
    return "".join(result)


def _remove_todos(text: str) -> str:
    result: list[str] = []
    skipping: tuple[int, int] | None = None
    masked = _mask_code(text)
    cursor = 0
    for line in _body_lines(text):
        line_start = cursor
        cursor += len(line.raw)
        if skipping is not None:
            depth, content_indent = skipping
            if not line.text:
                result.append(line.raw)
                continue
            if line.quote_depth >= depth and line.indent >= content_indent:
                continue
            skipping = None
        task = re.match(r"-\s+\[[^\r\n]\](?:[ \t]+|$)", line.text)
        marker_start = line_start + len(line.raw.rstrip("\r\n")) - len(line.text)
        if (not line.code and line.item_content_indent is not None and task
                and "\x00" not in masked[marker_start:marker_start + task.end()]):
            skipping = (line.quote_depth, line.item_content_indent)
            continue
        result.append(line.raw)
    return "".join(result)


def prose_only(text: str, transform: Callable[[str], str], *, protect_math: bool = False) -> str:
    """Apply a transformation outside fenced and inline code spans."""
    result: list[str] = []
    buffer: list[str] = []
    fence: tuple[str, int] | None = None
    block_math = False

    def transform_prose(prose: str) -> str:
        if not protect_math:
            return transform(prose)
        parts: list[str] = []
        cursor = 0
        for match in MATH.finditer(prose):
            parts.extend((transform(prose[cursor:match.start()]), match[0]))
            cursor = match.end()
        parts.append(transform(prose[cursor:]))
        return "".join(parts)

    def flush() -> None:
        if buffer:
            prose = "".join(buffer)
            # Backtick runs must have matching delimiter lengths.
            cursor = 0
            for match in INLINE_CODE.finditer(prose):
                result.append(transform_prose(prose[cursor:match.start()]))
                result.append(match[0])
                cursor = match.end()
            result.append(transform_prose(prose[cursor:]))
            buffer.clear()

    for line in text.splitlines(keepends=True):
        marker = FENCE.match(line)
        if fence is not None:
            result.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not line[marker.end():].strip():
                fence = None
        elif marker and not block_math:
            flush()
            fence = (marker[1][0], len(marker[1]))
            result.append(line)
        elif line.startswith(("    ", "\t")) and not block_math:
            flush()
            result.append(line)
        else:
            buffer.append(line)
            non_code = INLINE_CODE.sub("", line)
            # Adjacent inline formulas ($A$$B$) contain a double-dollar run
            # without opening a display block.
            non_code = MATH.sub("", non_code)
            if len(re.findall(r"(?<!\\)\$\$", non_code)) % 2:
                block_math = not block_math
    flush()
    return "".join(result)


def project(note: NoteDocument, target: Path, settings: Mapping[str, Any]) -> tuple[str, str, str]:
    """Return BOM, frontmatter and filtered body for one target."""
    options = settings["frontmatter"]
    variables = {"source_stem": note.path.stem, "source_name": note.path.name,
                 "output_stem": target.stem, "output_name": target.name, "scope": note.scope}

    def expand(value: Any) -> Any:
        if isinstance(value, str):
            for name, replacement in variables.items():
                value = value.replace("{" + name + "}", replacement)
        elif isinstance(value, list):
            return [expand(item) for item in value]
        elif isinstance(value, dict):
            return {key: expand(item) for key, item in value.items()}
        return value

    keep = options["keep"]
    excluded = [key for key in note.metadata if key not in keep] if "*" not in keep else []
    # An empty allowlist also discards YAML comments and anchors. Start from the
    # body directly so removing an anchor cannot invalidate a remaining alias.
    content = note.content
    if not keep and note.raw_frontmatter is not None:
        content = ("\ufeff" if note.content.startswith("\ufeff") else "") + note.body
    cleaned = parse_note(edit_note_metadata(content, note_id=note.note_id,
                         remove=[*excluded, *options["remove"]],
                         values={key: expand(value) for key, value in options["set"].items()}), note_id=note.note_id)
    bom = "\ufeff" if cleaned.content.startswith("\ufeff") else ""
    frontmatter = cleaned.raw_frontmatter or ""
    if bom and frontmatter.startswith(bom):
        frontmatter = frontmatter[1:]
    body = cleaned.body
    if bom and cleaned.raw_frontmatter is None:
        body = body[1:]
    return bom, frontmatter, filter_body(body, settings["content"])


def math_content(text: str, options: Mapping[str, bool]) -> str:
    # Keep document offsets while hiding code delimiters from math pairing.
    # A formula may contain protected code; only its prose runs are converted.
    code_mask = prose_only(text, lambda prose: "\x00" * len(prose))
    scan = "".join(character if mask == "\x00" or character in "\r\n" else " "
                   for character, mask in zip(text, code_mask))

    def convert(content: str, quote_depth: int) -> str:
        protected = set()
        if options["escape_markdown"]:
            protected.update("\\_*[]()!<>&#`~-=+")
            if quote_depth:
                # Markdown quote markers are structural, not part of the TeX.
                content = re.sub(r"(?m)^ {0,3}(?:>[ \t]?){" + str(quote_depth) + "}", "", content)
            content = content.replace("\r\n", "\n").replace("\r", "\n")
            protected.add("\n")
        if options["escape_template_symbols"]:
            protected.update("{}")
        # Marked leaves character references in HTML, Nunjucks sees no template
        # delimiters, and the browser restores the exact original TeX characters
        # before MathJax reads them. Never add TeX escapes or change its grouping.
        return "".join(f"&#{ord(character)};" if character in protected else character for character in content)

    result: list[str] = []
    cursor = 0
    for match in MATH.finditer(scan):
        result.append(text[cursor:match.start()])
        delimiter = "$$" if match[0].startswith("$$") else "$"
        result.append(delimiter)
        line_start = text.rfind("\n", 0, match.start()) + 1
        quote_prefix = re.match(r"^ {0,3}(?:>[ \t]?)+", text[line_start:match.start()])
        quote_depth = quote_prefix[0].count(">") if quote_prefix else 0
        position = match.start() + len(delimiter)
        closing = match.end() - len(delimiter)
        while position < closing:
            is_code = code_mask[position] != "\x00"
            end = position + 1
            while end < closing and (code_mask[end] != "\x00") == is_code:
                end += 1
            part = text[position:end]
            result.append(part if is_code else convert(part, quote_depth))
            position = end
        result.append(delimiter)
        cursor = match.end()
    result.append(text[cursor:])
    return "".join(result)


@dataclass(frozen=True)
class Reference:
    raw: str
    destination: str
    label: str
    image: bool
    wiki: bool
    title: str = ""


def rewrite_references(text: str, rewrite: Callable[[Reference], str]) -> str:
    """Visit wiki links and balanced inline Markdown links outside code."""
    def transform(prose: str) -> str:
        output: list[str] = []
        cursor = 0
        start_pattern = re.compile(r"!?\[\[|!?\[(?!\[)")
        while match := start_pattern.search(prose, cursor):
            start = match.start()
            if start and prose[start - 1] == "\\":
                output.append(prose[cursor:match.end()])
                cursor = match.end()
                continue
            image = match[0].startswith("!")
            wiki = match[0].endswith("[[")
            if wiki:
                end = prose.find("]]", match.end())
                if end < 0:
                    break
                destination, separator, alias = prose[match.end():end].partition("|")
                end += 2
                ref = Reference(prose[start:end], destination.strip(), alias if separator else destination, image, True)
            else:
                label_end = match.end()
                label_depth = 1
                while label_end < len(prose) and label_depth:
                    if prose[label_end] == "\\":
                        label_end += 2
                        continue
                    if prose[label_end] == "[":
                        label_depth += 1
                    elif prose[label_end] == "]":
                        label_depth -= 1
                    if label_depth:
                        label_end += 1
                if label_depth or prose[label_end:label_end + 2] != "](" or "\n" in prose[match.end():label_end]:
                    output.append(prose[cursor:match.end()])
                    cursor = match.end()
                    continue
                pos = label_end + 2
                depth = 1
                while pos < len(prose) and depth:
                    if prose[pos] == "\\":
                        pos += 2
                        continue
                    if prose[pos] == "(":
                        depth += 1
                    elif prose[pos] == ")":
                        depth -= 1
                    pos += 1
                if depth:
                    break
                inside = prose[label_end + 2:pos - 1].strip()
                titled = re.match(r'^(.*?)(\s+"[^"\r\n]*")$', inside)
                title = titled[2] if titled else ""
                destination = titled[1] if titled else inside
                if destination.startswith("<") and destination.endswith(">"):
                    destination = destination[1:-1]
                end = pos
                ref = Reference(prose[start:end], destination, prose[match.end():label_end], image, False, title)
            output.append(prose[cursor:start])
            output.append(rewrite(ref))
            cursor = end
        output.append(prose[cursor:])
        return "".join(output)
    return prose_only(text, transform, protect_math=True)
