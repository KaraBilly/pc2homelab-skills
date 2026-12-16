"""Minimal YAML support that works with or without PyYAML.

Agent runtimes differ: WorkBuddy bundles Python 3.13 without PyYAML, Claude
Code may have it. Canonical configs therefore live in YAML, and this module
uses PyYAML when present and a deliberately restricted parser otherwise. The
restricted parser only claims support for the YAML subset used by this skill:
block mappings, block sequences, flow sequences of scalars, comments, and
quoted/unquoted scalars. Anything outside that raises a clear error instead of
silently producing wrong data.

Dumping is implemented locally and does not depend on PyYAML.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

try:  # pragma: no cover - environment dependent
    import yaml as _pyyaml  # type: ignore
except ImportError:  # pragma: no cover
    _pyyaml = None


HAS_PYYAML = _pyyaml is not None


def load(path: str | Path) -> Any:
    """Load a YAML file.

    Uses PyYAML when installed. Otherwise the restricted parser handles the
    config catalogs (the only YAML this skill parses at runtime); Ansible
    playbooks are never loaded by the skill itself, they are executed by
    ansible-playbook, which ships its own full YAML parser.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if _pyyaml is not None:
        data = _pyyaml.safe_load(text)
        return {} if data is None else data
    return _parse(text, source=str(path))


def loads(text: str) -> Any:
    if _pyyaml is not None:
        data = _pyyaml.safe_load(text)
        return {} if data is None else data
    return _parse(text, source="<string>")


def dump(data: Any) -> str:
    lines: List[str] = []
    _dump(data, lines, indent=0)
    return "\n".join(lines) + "\n"


def _dump(data: Any, lines: List[str], indent: int) -> None:
    pad = " " * indent
    if isinstance(data, dict):
        if not data:
            lines.append(f"{pad}{{}}")
            return
        for key, value in data.items():
            if isinstance(value, (dict, list)) and value:
                lines.append(f"{pad}{key}:")
                _dump(value, lines, indent + 2)
            elif isinstance(value, (dict, list)):
                lines.append(f"{pad}{key}: {'{}' if isinstance(value, dict) else '[]'}")
            else:
                lines.append(f"{pad}{key}: {_scalar(value)}")
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item:
                first_key = next(iter(item))
                first_val = item[first_key]
                if isinstance(first_val, (dict, list)) and first_val:
                    lines.append(f"{pad}- {first_key}:")
                    _dump(first_val, lines, indent + 4)
                else:
                    lines.append(f"{pad}- {first_key}: {_scalar(first_val)}")
                rest = {k: v for k, v in item.items() if k != first_key}
                if rest:
                    _dump(rest, lines, indent + 2)
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                _dump(item, lines, indent + 2)
            else:
                lines.append(f"{pad}- {_scalar(item)}")
    else:
        lines.append(f"{pad}{_scalar(data)}")


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text == "":
        return '""'
    if re.search(r"[:#\[\]{}\n]|^\s|\s$", text) or text.lower() in (
        "true", "false", "null", "yes", "no", "on", "off",
    ):
        return json.dumps(text, ensure_ascii=False)
    # A string that looks like a number ("1.0", "0", "16.4") must stay a string
    # across dump -> load, or a content digest computed before and after a
    # round trip would differ. Quote it so the parser reads it back as text.
    if re.match(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$", text):
        return json.dumps(text, ensure_ascii=False)
    return text


# ---------------------------------------------------------------------------
# Restricted parser
# ---------------------------------------------------------------------------

class YamlSubsetError(ValueError):
    pass


def _parse(text: str, source: str) -> Any:
    raw_lines: List[Tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            raise YamlSubsetError(f"{source}:{number}: tabs are not allowed in YAML")
        stripped = _strip_comment(raw).rstrip()
        if not stripped.strip():
            continue
        if stripped.strip() in ("---", "..."):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        raw_lines.append((indent, stripped.lstrip(" ")))
    if not raw_lines:
        return {}
    value, index = _parse_block(raw_lines, 0, raw_lines[0][0], source)
    if index != len(raw_lines):
        raise YamlSubsetError(f"{source}: unexpected content at line {index + 1}")
    return value


def _strip_comment(line: str) -> str:
    in_single = in_double = False
    for i, char in enumerate(line):
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1] in (" ", "\t"):
                return line[:i]
    return line


def _parse_block(lines: List[Tuple[int, str]], index: int, indent: int,
                 source: str) -> Tuple[Any, int]:
    if index >= len(lines):
        return {}, index
    if lines[index][1].startswith("- ") or lines[index][1] == "-":
        return _parse_sequence(lines, index, indent, source)
    return _parse_mapping(lines, index, indent, source)


def _parse_mapping(lines: List[Tuple[int, str]], index: int, indent: int,
                   source: str) -> Tuple[Dict[str, Any], int]:
    result: Dict[str, Any] = {}
    while index < len(lines):
        current_indent, content = lines[index]
        if current_indent < indent:
            break
        if current_indent > indent:
            raise YamlSubsetError(
                f"{source}: line {index + 1}: unexpected indentation (expected {indent})"
            )
        if content.startswith("- "):
            break
        key, rest = _split_key(content, source, index)
        if rest == "":
            # Nested block: either deeper indent, or an empty value.
            if index + 1 < len(lines) and lines[index + 1][0] > indent:
                child_indent = lines[index + 1][0]
                child, index = _parse_block(lines, index + 1, child_indent, source)
                result[key] = child
            else:
                result[key] = None
                index += 1
        else:
            result[key] = _parse_scalar_value(rest, source, index)
            index += 1
    return result, index


def _parse_sequence(lines: List[Tuple[int, str]], index: int, indent: int,
                    source: str) -> Tuple[List[Any], int]:
    result: List[Any] = []
    while index < len(lines):
        current_indent, content = lines[index]
        if current_indent < indent:
            break
        if current_indent > indent:
            raise YamlSubsetError(
                f"{source}: line {index + 1}: unexpected indentation in list"
            )
        if not content.startswith("-"):
            break
        rest = content[1:].strip()
        if rest == "":
            if index + 1 < len(lines) and lines[index + 1][0] > indent:
                child, index = _parse_block(lines, index + 1, lines[index + 1][0], source)
                result.append(child)
            else:
                result.append(None)
                index += 1
            continue
        if _looks_like_mapping_entry(rest):
            # "- key: value" starts an inline mapping whose subsequent keys are
            # indented to the column after "- ".
            key, value_text = _split_key(rest, source, index)
            item: Dict[str, Any] = {}
            item_indent = indent + 2
            if value_text == "":
                if index + 1 < len(lines) and lines[index + 1][0] > item_indent - 1:
                    child, index = _parse_block(lines, index + 1, lines[index + 1][0], source)
                    item[key] = child
                else:
                    item[key] = None
                    index += 1
            else:
                item[key] = _parse_scalar_value(value_text, source, index)
                index += 1
            # Absorb following keys of the same inline mapping.
            while index < len(lines) and lines[index][0] == item_indent and \
                    not lines[index][1].startswith("-"):
                sub_key, sub_rest = _split_key(lines[index][1], source, index)
                if sub_rest == "":
                    if index + 1 < len(lines) and lines[index + 1][0] > item_indent:
                        child, index = _parse_block(lines, index + 1, lines[index + 1][0], source)
                        item[sub_key] = child
                    else:
                        item[sub_key] = None
                        index += 1
                else:
                    item[sub_key] = _parse_scalar_value(sub_rest, source, index)
                    index += 1
            result.append(item)
        else:
            result.append(_parse_scalar_value(rest, source, index))
            index += 1
    return result, index


def _looks_like_mapping_entry(text: str) -> bool:
    key, sep, _ = text.partition(":")
    if not sep:
        return False
    if key.startswith(("http://", "https://")):
        return False
    return bool(re.match(r"^[A-Za-z0-9_.\-/ ]+$", key.strip())) and (
        len(text) == len(key) + 1 or text[len(key)] == " " or text[len(key)] == ":"
    )


def _split_key(content: str, source: str, index: int) -> Tuple[str, str]:
    if content.startswith(("'", '"')):
        quote = content[0]
        end = content.find(quote, 1)
        if end == -1:
            raise YamlSubsetError(f"{source}: line {index + 1}: unterminated quoted key")
        key = content[1:end]
        rest = content[end + 1:]
        if not rest.startswith(":"):
            raise YamlSubsetError(f"{source}: line {index + 1}: expected ':' after key")
        return key, rest[1:].strip()
    match = re.match(r"^([^:]+):(.*)$", content)
    if not match:
        raise YamlSubsetError(f"{source}: line {index + 1}: expected 'key: value'")
    return match.group(1).strip(), match.group(2).strip()


def _parse_scalar_value(text: str, source: str, index: int) -> Any:
    text = text.strip()
    if text == "":
        return None
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar_value(part, source, index) for part in _split_flow(inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        if not inner:
            return {}
        result: Dict[str, Any] = {}
        for part in _split_flow(inner):
            key, sep, value = part.partition(":")
            if not sep:
                raise YamlSubsetError(f"{source}: line {index + 1}: bad flow mapping")
            result[key.strip().strip("'\"")] = _parse_scalar_value(value, source, index)
        return result
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        try:
            return json.loads(text)
        except ValueError as exc:
            raise YamlSubsetError(f"{source}: line {index + 1}: bad double-quoted string: {exc}")
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    lowered = text.lower()
    if lowered in ("null", "~"):
        return None
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    if re.match(r"^-?\d+$", text):
        return int(text)
    if re.match(r"^-?\d+\.\d+$", text):
        return float(text)
    return text


def _split_flow(text: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    in_single = in_double = False
    current = []
    for char in text:
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char in "[{" and not in_single and not in_double:
            depth += 1
        elif char in "]}" and not in_single and not in_double:
            depth -= 1
        if char == "," and depth == 0 and not in_single and not in_double:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if current:
        parts.append("".join(current).strip())
    return [part for part in parts if part != ""]
