"""Category rules, heading detection and highlighted-segment building.

Python character offsets are used throughout the server. The browser
renders segments in order and never slices the text by offset, so UTF-16
differences (emoji, astral maths symbols) cannot shift highlighting.
"""
import re

CATEGORIES = ("ai", "ai_edited", "human", "uncertain")
LABELS = ("human", "ai", "ai_edited")  # order of p arrays / probs dict


def category_for(label, p):
    """Four display categories. Uncertain = raw 'human' label, p_human < 0.5."""
    if label == "ai":
        return "ai"
    if label == "ai_edited":
        return "ai_edited"
    # label == "human" is cautious (flagged only at p_human <= ~0.13), so a
    # 'human' sentence can still have a low human probability.
    return "human" if p[0] >= 0.5 else "uncertain"


def overall_category(verdict, probs):
    """Same rule applied to the document verdict + its probabilities."""
    return category_for(verdict, [probs["human"], probs["ai"], probs["ai_edited"]])


_WORD = re.compile(r"\S+")
_MD_HEADING = re.compile(r"(?m)^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
_SETEXT_UNDER = re.compile(r"(?m)^[ \t]*(=+|-+)[ \t]*$")


def find_headings(text):
    """Return [{start, end, title, level}] for markdown / setext heading lines.

    start/end span the whole heading line (excluding the trailing newline).
    Setext underlines themselves are not part of the heading span title, but
    the underline line is included in a following gap segment untouched.
    """
    heads = []
    for m in _MD_HEADING.finditer(text):
        heads.append({"start": m.start(), "end": m.end(),
                      "title": m.group(2).strip(), "level": len(m.group(1))})
    occupied = [(h["start"], h["end"]) for h in heads]
    for m in _SETEXT_UNDER.finditer(text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        title_end = m.start() - 1 if m.start() > 0 and text[m.start() - 1] == "\n" else m.start()
        title_start = text.rfind("\n", 0, max(title_end - 1, 0)) + 1
        title = text[title_start:title_end].strip()
        if not title or len(title) > 120 or title.startswith("#"):
            continue
        if any(title_start >= a and title_end <= b for a, b in occupied):
            continue
        # underline must directly follow the title line
        if "\n" not in text[title_start:m.start()]:
            continue
        heads.append({"start": title_start, "end": title_end, "title": title,
                      "level": 1 if m.group(1).startswith("=") else 2})
    heads.sort(key=lambda h: h["start"])
    return heads


def _subpieces(start, end, heading_spans):
    """Split [start,end) into (a, b, is_heading) pieces minus heading spans."""
    pieces = []
    cur = start
    for hs, he in heading_spans:
        if he <= start or hs >= end:
            continue
        if cur < hs:
            pieces.append((cur, min(hs, end), False))
        pieces.append((max(cur, hs), min(he, end), True))
        cur = max(cur, he)
        if cur >= end:
            break
    if cur < end:
        pieces.append((cur, end, False))
    # junctions can yield empty pieces when a heading starts exactly at cur
    return [(a, b, h) for a, b, h in pieces if b > a]


def word_count(text):
    return len(_WORD.findall(text))


def build_segments(text, sentences, headings=None):
    """Build ordered segments covering [0, len(text)) exactly once.

    Returns (segments, enriched_sentences, share, sections).
    Segment kinds: 'gap' (between sentences), 'heading', 'sentence'.
    'sentence' segments carry sentence_index, label, category, p.
    share: {category: {words, fraction}} over non-heading sentence text.
    sections: [{title, level, start, seg_index_hint, words, flagged_words,
                flagged_fraction, share}] when headings exist, else [].
    Heading text is excluded from every total.
    """
    if headings is None:
        headings = find_headings(text)
    hspans = [(h["start"], h["end"]) for h in headings]
    head_by_span = {(h["start"], h["end"]): h for h in headings}

    enriched = []
    share_words = {c: 0 for c in CATEGORIES}
    segments = []
    cursor = 0

    def emit_gap(a, b):
        for x, y, is_head in _subpieces(a, b, hspans):
            if is_head:
                h = head_by_span.get((x, y)) or next(
                    (hh for hh in headings if hh["start"] <= x and hh["end"] >= y), None)
                segments.append({"start": x, "end": y, "text": text[x:y],
                                 "kind": "heading",
                                 "title": h["title"] if h else text[x:y].strip(),
                                 "level": h["level"] if h else 1})
            elif y > x:
                segments.append({"start": x, "end": y, "text": text[x:y], "kind": "gap"})

    for idx, s in enumerate(sentences):
        a, b = s["start"], s["end"]
        if a > cursor:
            emit_gap(cursor, a)
        p = list(s["p"])
        cat = category_for(s["label"], p)
        w = 0
        for x, y, is_head in _subpieces(a, b, hspans):
            if is_head:
                h = head_by_span.get((x, y)) or next(
                    (hh for hh in headings if hh["start"] <= x and hh["end"] >= y), None)
                segments.append({"start": x, "end": y, "text": text[x:y],
                                 "kind": "heading",
                                 "title": h["title"] if h else text[x:y].strip(),
                                 "level": h["level"] if h else 1})
            else:
                piece_words = word_count(text[x:y])
                w += piece_words
                share_words[cat] += piece_words
                segments.append({"start": x, "end": y, "text": text[x:y],
                                 "kind": "sentence", "sentence_index": idx,
                                 "label": s["label"], "category": cat, "p": p})
        enriched.append({**s, "index": idx, "p": p, "category": cat,
                         "words": w,
                         "flagged": cat in ("ai", "ai_edited")})
        cursor = max(cursor, b)
    if cursor < len(text):
        emit_gap(cursor, len(text))

    total = sum(share_words.values())
    share = {c: {"words": share_words[c],
                 "fraction": round(share_words[c] / total, 4) if total else 0.0}
             for c in CATEGORIES}

    sections = []
    if headings:
        bounds = [(h["start"], h["end"]) for h in headings]
        for i, h in enumerate(headings):
            sec_end = headings[i + 1]["start"] if i + 1 < len(headings) else len(text)
            words = flagged = 0
            sw = {c: 0 for c in CATEGORIES}
            for seg in segments:
                if seg["kind"] != "sentence":
                    continue
                if seg["end"] <= h["start"] or seg["start"] >= sec_end:
                    continue
                # sentence piece counts only if it lies after this heading
                if seg["start"] < h["end"]:
                    continue
                n = word_count(seg["text"])
                words += n
                sw[seg["category"]] += n
                if seg["category"] in ("ai", "ai_edited"):
                    flagged += n
            sections.append({
                "title": h["title"], "level": h["level"], "start": h["start"],
                "words": words, "flagged_words": flagged,
                "flagged_fraction": round(flagged / words, 4) if words else 0.0,
                "share": {c: round(sw[c] / words, 4) if words else 0.0 for c in CATEGORIES},
            })
    return segments, enriched, share, sections


def mismatch_note(overall_cat, share):
    """One-line explanation when verdict and sentence majority disagree."""
    overall_flagged = overall_cat in ("ai", "ai_edited")
    flagged_words = share["ai"]["words"] + share["ai_edited"]["words"]
    human_words = share["human"]["words"] + share["uncertain"]["words"]
    if flagged_words == human_words or not (flagged_words or human_words):
        return None
    sentences_flagged = flagged_words > human_words
    if overall_flagged == sentences_flagged:
        return None
    names = {"ai": "AI", "ai_edited": "AI-edited", "human": "Human", "uncertain": "Uncertain"}
    sent = "most of the text is in AI / AI-edited sentences" if sentences_flagged \
        else "most of the text is in Human / Uncertain sentences"
    return (f"The overall verdict is {names[overall_cat]}, but {sent}. "
            "The document verdict and the sentence labels come from separate "
            "parts of the model, so they can disagree.")
