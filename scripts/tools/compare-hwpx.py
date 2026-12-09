"""Compare every part of two HWPX packages (template vs output, or before vs after an editor round trip).

    compare-hwpx.py BEFORE.hwpx AFTER.hwpx [--edits edits.json] [--ignore 'Preview/*' ...]

All ZIP members are compared: XML parts (header, sections, master pages, content.hpf,
settings, META-INF) by canonical structure with the layout cache (linesegarray) removed,
everything else (BinData, Chart, Preview, mimetype) by SHA-256.
--edits declares intended text changes as [{"before": "...", "after": "..."}]; each string
must occur exactly once, inside a single text node (a string split across runs is not matched).
Exit 0: no undeclared difference. Exit 1: differences. Exit 2: input or edit-declaration error.
"""
import argparse
from collections import Counter
from fnmatch import fnmatch
import hashlib
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree as E

PARSER = E.XMLParser(resolve_entities=False, no_network=True)
XML_SUFFIXES = (".xml", ".hpf", ".rdf")


def local(node):
    return E.QName(node).localname if isinstance(node.tag, str) else ""


def signature(node):
    return (node.tag if isinstance(node.tag, str) else "", tuple(sorted(node.attrib.items())),
            node.text or "", node.tail or "", tuple(signature(child) for child in node))


def snapshot(path, replacements, ignore):
    with ZipFile(path) as package:
        if package.testzip():
            raise ValueError(f"Corrupt HWPX package: {path}")
        names = [n for n in package.namelist() if not any(fnmatch(n, pat) for pat in ignore)]
        if not any(n.startswith("Contents/section") for n in names):
            raise ValueError(f"HWPX has no section parts: {path}")
        counts = {old: 0 for old in replacements}
        xml, binary, content, tables = {}, {}, {}, {}
        for name in names:
            data = package.read(name)
            if not name.endswith(XML_SUFFIXES):
                if name.endswith(".txt"):
                    text = data.decode("utf-8", errors="replace")
                    for old, new in replacements.items():
                        text = text.replace(old, new)
                    data = text.encode("utf-8")
                binary[name] = hashlib.sha256(data).hexdigest()
                continue
            tree = E.fromstring(data, PARSER)
            # Layout caches are recalculated by editors. Compare the rendered PDF separately.
            for node in tree.xpath('.//*[local-name()="linesegarray"]'):
                node.getparent().remove(node)
            for node in tree.iter():
                for attr in ("text", "tail"):
                    value = getattr(node, attr)
                    if value:
                        for old, new in replacements.items():
                            counts[old] += value.count(old)
                            value = value.replace(old, new)
                        setattr(node, attr, value)
            xml[name] = signature(tree)
            if name.startswith("Contents/section"):
                content[name] = ["".join("".join(t.itertext()) for t in p.xpath('.//*[local-name()="t"]'))
                                 for p in tree if local(p) == "p"]
                tables[name] = [[(dict(cell.attrib),
                                  [(local(child), dict(child.attrib)) for child in cell
                                   if local(child) in ("cellAddr", "cellSpan", "cellSz", "cellMargin")])
                                 for cell in table.xpath('.//*[local-name()="tc"]')]
                                for table in tree.xpath('.//*[local-name()="tbl"]')]
        return xml, binary, counts, content, tables


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("--edits", type=Path, help="JSON array of before/after strings, each occurring exactly once")
    cli.add_argument("--ignore", nargs="*", default=[], metavar="GLOB",
                     help="member name patterns to leave out, e.g. 'Preview/*'")
    args = cli.parse_args()
    try:
        edits = json.loads(args.edits.read_text(encoding="utf-8")) if args.edits else []
        if any(not e["before"] or not e["after"] or e["before"] == e["after"] for e in edits):
            raise ValueError("Edits require distinct nonempty before/after strings")
        for key in ("before", "after"):
            if len({e[key] for e in edits}) != len(edits):
                raise ValueError(f"Duplicate '{key}' strings in the edit declaration")
        old_xml, old_bin, before_counts, old_text, old_tables = snapshot(
            args.before, {e["before"]: e["before"] for e in edits}, args.ignore)
        new_xml, new_bin, after_counts, new_text, new_tables = snapshot(
            args.after, {e["after"]: e["before"] for e in edits}, args.ignore)
        wrong = {k: v for k, v in {**{"before:" + k: v for k, v in before_counts.items()},
                                   **{"after:" + k: v for k, v in after_counts.items()}}.items() if v != 1}
        if wrong:
            raise ValueError("Each declared edit must match exactly once inside one text node; counts: "
                             + json.dumps(wrong, ensure_ascii=False))
    except (ValueError, KeyError, OSError, BadZipFile, E.XMLSyntaxError) as error:
        cli.exit(2, f"Comparison error: {error}\n")

    old_names, new_names = set(old_xml) | set(old_bin), set(new_xml) | set(new_bin)
    changed_xml = sorted(n for n in set(old_xml) & set(new_xml) if old_xml[n] != new_xml[n])
    changed_binary = sorted(n for n in set(old_bin) & set(new_bin) if old_bin[n] != new_bin[n])
    removed, added = sorted(old_names - new_names), sorted(new_names - old_names)

    def assets(d):
        return Counter(v for k, v in d.items() if k.startswith(("BinData/", "Chart/")))

    different = bool(changed_xml or changed_binary or removed or added)
    print(json.dumps({
        "matched": not different, "compared_parts": len(old_names | new_names),
        "changed_xml": changed_xml, "changed_binary": changed_binary,
        "removed_parts": removed, "added_parts": added, "verified_edits": len(edits),
        "content_matches": old_text == new_text,
        "table_geometry_matches": old_tables == new_tables,
        "asset_bytes_match": assets(old_bin) == assets(new_bin),
    }, ensure_ascii=False, indent=2))
    raise SystemExit(1 if different else 0)


if __name__ == "__main__":
    main()
