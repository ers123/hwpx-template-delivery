"""Find titles left alone at the bottom of a page in a render, and give them a page break in CONTENT.json.

    fix-pages.py CONTENT.json RENDER.pdf [--write]

A block marked "keep_with_next": true (pour.py marks section titles, headings, captions, labels and sub-titles)
must not be the last body line of a page: the figure, table or text it introduces would start on the next page.
The render is read with PyMuPDF; the running header/footer bands and the footnote area are not body. Each block is
found in document order (so the same title used twice is told apart). With --write the blocks found get
"page_break": true and CONTENT.json is rewritten; compose again and render again until nothing is found
(pour.py --render does this loop). Prints {"orphans": [{"block", "page", "text"}], "written": bool}.
"""
import argparse
import json
import re
import sys

import pymupdf

norm = lambda s: re.sub(r"[\s*]+", "", s or "")


def page_lines(pdf):
    out = []
    for page in pdf:
        h = page.rect.height
        lines = []
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") == 1:
                lines.append((b["bbox"][1], "<img>"))
                continue
            for ln in b.get("lines", []):
                t = "".join(sp["text"] for sp in ln["spans"]).strip()
                if t:
                    lines.append((ln["bbox"][1], t))
        for info in page.get_image_info():
            lines.append((info["bbox"][1], "<img>"))
        out.append((h, sorted(set(lines))))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("content")
    ap.add_argument("pdf")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    content = json.load(open(a.content, encoding="utf-8"))
    blocks = content["blocks"]
    fn_texts = [norm(t)[:10] for t in (content.get("footnotes") or {}).values()]
    cands = [(k, b) for k, b in enumerate(blocks) if b.get("keep_with_next") and b.get("text")]
    pages = page_lines(pymupdf.open(a.pdf))
    # place every candidate on a page, in document order
    where, p0 = {}, 0
    for k, b in cands:
        key = norm(b["text"])[:16]
        for p in range(p0, len(pages)):
            if any(norm(t).startswith(key) for _, t in pages[p][1]):
                where[k] = p
                p0 = p
                break
    orphans = []
    for p, (h, lines) in enumerate(pages):
        body = []
        for y, t in lines:
            if y < 0.085 * h or y > 0.94 * h:                # running header / footer bands
                continue
            if re.match(r"^\d+\)", t) and any(f and f in norm(t) for f in fn_texts):
                break                                        # the footnote area starts
            body.append(t)
        if not body:
            continue
        last = norm(body[-1])
        for k, b in cands:
            if where.get(k) == p and len(last) >= 4 and (last.startswith(norm(b["text"])[:16]) or norm(b["text"]).startswith(last[:16])):
                if not b.get("page_break"):
                    orphans.append({"block": k, "page": p + 1, "text": b["text"][:40]})
                break
    # a page left with only a few carried-over lines (the end of a note, say) before a block that starts a new page:
    # that block follows them instead, so the page is not left almost empty
    lone = []
    cand_starts = {k: norm(b["text"])[:16] for k, b in cands}
    for p, (h, lines) in enumerate(pages[:-1]):
        body = [t for y, t in lines if 0.085 * h <= y <= 0.94 * h and t != "<img>"]
        body = [t for t in body if not (re.match(r"^\d+\)", t) and any(f and f in norm(t) for f in fn_texts))]
        if not body or len(body) > 4 or any(norm(t).startswith(key) for t in body for key in cand_starts.values()):
            continue
        nxt = min((k for k, pg in where.items() if pg == p + 1), default=None)
        if nxt is None:
            continue
        b = blocks[nxt]
        if (b.get("page_break") or (b.get("starts_page") and b.get("page_break") is not False)) and not b.get("pb_orphan")                 and not any(o["block"] == nxt for o in orphans):
            lone.append({"block": nxt, "page": p + 1, "text": (b.get("text") or "")[:40], "fix": "follows the short page"})
    # the note under a figure or table pushed alone to the top of the next page: the block it belongs to moves with it
    note_starts = {k: norm(b["text"])[:12] for k, b in enumerate(blocks) if b.get("note") and b.get("text")}
    for p, (h, lines) in enumerate(pages[1:], start=1):
        body = [t for y, t in lines if 0.085 * h <= y <= 0.94 * h and t != "<img>"]
        if not body:
            continue
        heads = []
        for k, key in note_starts.items():                 # the same note text can stand under many objects:
            if not norm(body[0]).startswith(key) or k == 0 or blocks[k - 1].get("note"):
                continue                                   # the one meant is under the last object of the page before
            hd = next((j for j in range(k - 1, -1, -1) if blocks[j].get("keep_with_next")), None)
            if hd is not None and where.get(hd) == p - 1:
                heads.append(hd)
        head = max(heads) if heads else None
        prev_body = [t for y, t in pages[p - 1][1] if 0.085 * pages[p - 1][0] <= y <= 0.94 * pages[p - 1][0] and t != "<img>"]
        at_top = head is not None and prev_body and norm(prev_body[0]).startswith(norm(blocks[head]["text"])[:12])
        if head is not None and not at_top and not blocks[head].get("page_break") and not any(o["block"] == head for o in orphans + lone):
            orphans.append({"block": head, "page": p + 1, "text": (blocks[head].get("text") or "")[:40], "fix": "note left alone"})
    if a.write and (orphans or lone):
        for o in lone:
            blocks[o["block"]]["page_break"] = False
        for o in orphans:
            blocks[o["block"]]["page_break"] = True
            blocks[o["block"]]["pb_orphan"] = True            # never taken back by the lone-note rule (no flip-flop)
        json.dump(content, open(a.content, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"orphans": orphans + lone, "written": bool(a.write and (orphans or lone))}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    main()
