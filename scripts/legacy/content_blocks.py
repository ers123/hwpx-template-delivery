"""content.json helpers shared by check-content.py, check-render.py and extract-pdf-content.py
(format: references/content-schema.md, machine schema: references/content.schema.json)."""
import json
import re
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "references" / "content.schema.json"

NUMBER = re.compile(r"\d+(?:\.\d+)?")


def load(path):
    blocks = json.loads(open(path, encoding="utf-8").read())
    if isinstance(blocks, dict):
        blocks = blocks.get("blocks", [])
    if not isinstance(blocks, list) or not all(isinstance(b, dict) and "type" in b for b in blocks):
        raise ValueError("content.json must be a list of blocks, each with a 'type'")
    return blocks


def squeeze(s):
    return re.sub(r"\s+", "", s or "")


def source_strings(block):
    """Every string of a block that was transcribed from the source: [(kind, text)]."""
    t = block["type"]
    if t == "chapter_title":
        return [("chapter_title", block.get("text") or "")]
    if t in ("heading", "toc_item"):
        out = [(t, ((block.get("number") or "") + " " + (block.get("text") or "")).strip())]
        if t == "toc_item" and block.get("target_page") not in (None, ""):
            out.append(("toc_page", str(block["target_page"])))
        return out
    if t in ("bullet", "paragraph", "note"):
        out = [(t, block.get("text") or "")]
        if t == "bullet" and re.search(r"\d", block.get("marker") or ""):
            out.append(("marker", block["marker"]))          # numbered list markers ("1)") carry source digits
        return out
    if t == "table":
        out = [("caption", block.get("caption") or "")]
        out += [("cell", c or "") for row in block.get("rows", []) for c in row]
        out += [("unit", block.get("unit") or ""), ("note", block.get("note") or "")]
        return out
    if t == "chart":
        return [("caption", block.get("caption") or "")]
    return []


def render_strings(block):
    """Strings expected verbatim in the rendered output. Numbering markers are left out because
    the template decides how they look ("1." vs "Ⅰ.", "□" vs "1)")."""
    t = block["type"]
    if t == "chapter_title":
        return [("chapter_title", block.get("title") or block.get("text") or "")]
    if t in ("heading", "toc_item", "bullet", "paragraph", "note"):
        return [(t, block.get("text") or "")]
    if t == "table":
        return [("caption", block.get("caption") or "")] + \
               [("cell", c or "") for row in block.get("rows", []) for c in row]
    if t == "chart":
        return [("caption", block.get("caption") or "")]
    return []


def with_source_pages(blocks):
    """Yield (source_page or None, block) using page_break_hint markers."""
    page = None
    for b in blocks:
        if b["type"] == "page_break_hint":
            page = b.get("page", (page or 0) + 1)
            continue
        yield page, b


# ---------------------------------------------------------------- schema validation

def load_schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value, name):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def _check(value, schema, root, path, errors):
    """Validate VALUE against the JSON Schema subset used by content.schema.json (jsonschema is not required):
    $ref, type, enum, const, required, properties, items, minItems/maxItems, minLength, minimum/maximum,
    allOf, if/then. Unknown keywords are ignored."""
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        _check(value, node, root, path, errors)
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, n) for n in names):
            errors.append(f"{path}: expected {'|'.join(names)}, got {type(value).__name__}")
            return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected {schema['const']!r}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required field '{key}'")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                _check(value[key], sub, root, f"{path}.{key}", errors)
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: at most {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                _check(item, schema["items"], root, f"{path}[{i}]", errors)
    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        errors.append(f"{path}: empty string")
    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    for sub in schema.get("allOf", []):
        _check(value, sub, root, path, errors)
    if "if" in schema:
        probe = []
        _check(value, schema["if"], root, path, probe)
        if not probe and "then" in schema:
            _check(value, schema["then"], root, path, errors)


def validate_schema(blocks):
    """Schema errors as readable strings; [] when valid. Paths look like $[12].rows[3][1]."""
    schema = load_schema()
    errors = []
    _check(blocks, schema, schema, "$", errors)
    return errors


def table_structure_errors(block):
    """Things the JSON Schema cannot say: rectangular rows, merges inside the grid and not overlapping,
    cells covered by a merge are empty strings, header_rows within the table."""
    rows, errs = block.get("rows") or [], []
    if not rows:
        return errs
    width = len(rows[0])
    if any(len(r) != width for r in rows):
        errs.append("rows are not rectangular: widths " + str(sorted({len(r) for r in rows})))
        return errs
    if block.get("header_rows", 1) > len(rows):
        errs.append("header_rows exceeds the number of rows")
    for i in block.get("repeated_header_rows", []):
        if not 0 <= i < len(rows):
            errs.append(f"repeated_header_rows {i} outside the table")
    seen = {}
    for m in block.get("merges", []):
        if m["r"] + m["rowspan"] > len(rows) or m["c"] + m["colspan"] > width:
            errs.append(f"merge {m} leaves the {len(rows)}x{width} grid")
            continue
        for dr in range(m["rowspan"]):
            for dc in range(m["colspan"]):
                cell = (m["r"] + dr, m["c"] + dc)
                if cell in seen:
                    errs.append(f"merges overlap at row {cell[0]}, col {cell[1]}")
                seen[cell] = m
                if (dr or dc) and rows[cell[0]][cell[1]] != "":
                    errs.append(f"cell ({cell[0]},{cell[1]}) is hidden by a merge but holds text {rows[cell[0]][cell[1]]!r}")
    return errs


CAPTION_PREFIX = re.compile(
    r"^\s*(?P<open>[<〈\[(「]?)\s*(?P<kind>표|그림|도표|도|차트|Table|TABLE|Figure|FIGURE|Fig\.?|Chart)\s*"
    r"(?P<num>\d+(?:[.\-]\d+)*)\s*(?P<close>[>〉\])」]?)\s*(?P<punct>[.:：]?)")


def caption_prefix(caption):
    """'<표 52> 제목' -> ('<표 52>', 'table'); None when the string does not start like a numbered caption.
    The bracket-less form needs a closing '.'/':' ('표 3. 제목'); 'Table' kinds are tables, the rest figures."""
    m = CAPTION_PREFIX.match(caption or "")
    if not m or not (m["open"] or m["close"] or m["punct"]):
        return None
    kind = "table" if m["kind"] in ("표", "Table", "TABLE") else "figure"
    return (caption[:m.end()].strip(), kind)


def caption_title(caption):
    """Caption text without its number prefix, whitespace squeezed (used to pair a chart with its table)."""
    m = CAPTION_PREFIX.match(caption or "")
    return squeeze((caption or "")[m.end():] if m else caption)


def table_row_groups(block):
    """[(label, [row indexes])] for the body rows of a table. A group starts at a row whose first cell is a label
    and runs over the rows below it that a vertical merge or an empty first cell attaches to it
    (stacked 'count / (ratio)' rows, or one row per group when nothing is stacked)."""
    rows, merges = block.get("rows", []), block.get("merges", [])
    start = block.get("header_rows", 1)
    span = {m["r"]: m["rowspan"] for m in merges if m["c"] == 0}
    groups, r = [], start
    while r < len(rows):
        n = span.get(r, 1)
        while r + n < len(rows) and (rows[r + n][0] or "") == "" and r + n not in span:
            n += 1
        groups.append(((rows[r][0] or "").strip(), list(range(r, r + n))))
        r += n
    return groups
