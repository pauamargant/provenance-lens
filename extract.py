"""Document text extraction: .txt/.md passthrough, .tex cleaning, PDF, .docx.

PDF and TeX output join lines within a paragraph into one line and separate
paragraphs with a blank line: the detector treats every line break as a
sentence boundary, so wrapped lines must not survive.
"""
import io
import re
import statistics

SUPPORTED = {".txt", ".md", ".tex", ".pdf", ".docx"}


class ExtractError(ValueError):
    pass


def join_paragraph_lines(text):
    """Join wrapped lines inside paragraphs; blank line separates paragraphs.
    Rejoins words hyphenated across a line break."""
    out, para = [], []

    def flush():
        if para:
            joined = " ".join(para)
            joined = re.sub(r"(\w)-\s+(\w)", r"\1\2", joined)
            joined = re.sub(r"[ \t]+", " ", joined).strip()
            if joined:
                out.append(joined)
            para.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
        else:
            para.append(line)
    flush()
    return "\n\n".join(out)


# ---------------------------------------------------------------- LaTeX

_DROP_CMDS = [
    "cite", "citep", "citet", "ref", "eqref", "autoref", "cref", "Cref",
    "label", "bibliography", "bibliographystyle", "includegraphics",
    "url", "href", "input", "include", "usepackage", "documentclass",
    "newcommand", "renewcommand", "def", "setlength", "addtolength",
    "vspace", "hspace", "centering", "caption", "footnote", "thanks",
    "title", "author", "date", "maketitle", "tableofcontents",
]
_FORMAT_CMDS = [
    "emph", "textbf", "textit", "texttt", "textsc", "text", "mathrm",
    "mathbf", "mathit", "underline", "textsf", "textnormal", "row",
    "section", "subsection", "subsubsection", "chapter", "paragraph",
    "subparagraph", "title", "caption",
]
_DROP_ENVS = {"figure", "figure*", "table", "table*", "tabular", "tabular*",
              "equation", "equation*", "align", "align*", "gather", "gather*",
              "multline", "eqnarray", "thebibliography", "tikzpicture",
              "verbatim", "lstlisting", "minipage", "array"}
_SECTION_LEVEL = {"chapter": 1, "section": 1, "subsection": 2,
                  "subsubsection": 3, "paragraph": 4, "subparagraph": 4}


def _strip_comments(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] == "%":
            out.append("%"); i += 2; continue
        if c == "%":
            while i < len(s) and s[i] != "\n":
                i += 1
            continue
        out.append(c); i += 1
    return "".join(out)


def _read_braced(s, i):
    """s[i] == '{' -> (content, index_after_closing)."""
    assert s[i] == "{"
    depth, j, start = 0, i, i + 1
    while j < len(s):
        if s[j] == "\\":
            j += 2; continue
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[start:j], j + 1
        j += 1
    return s[start:], len(s)


def _skip_opt_args(s, i):
    while True:
        while i < len(s) and s[i] in " \t":
            i += 1
        if i < len(s) and s[i] == "[":
            depth, j = 0, i
            while j < len(s):
                if s[j] == "\\":
                    j += 2; continue
                if s[j] == "[":
                    depth += 1
                elif s[j] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            i = j + 1
        else:
            return i


def _clean_tex_segment(s, in_list=False):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            m = re.match(r"\\([a-zA-Z@]+|.)", s[i:])
            if not m:
                break
            name = m.group(1)
            i += len(m.group(0))
            if name in _SECTION_LEVEL:
                i = _skip_opt_args(s, i)
                title = ""
                if i < len(s) and s[i] == "{":
                    title, i = _read_braced(s, i)
                title = _clean_tex_segment(title).strip()
                if title:
                    level = min(_SECTION_LEVEL[name] + 1, 6)
                    out.append(f"\n\n{'#' * level} {title}\n\n")
                continue
            if name in ("begin", "end"):
                i = _skip_opt_args(s, i)
                env = ""
                if i < len(s) and s[i] == "{":
                    env, i = _read_braced(s, i)
                env = env.strip()
                if name == "begin" and env in _DROP_ENVS:
                    endm = re.search(r"\\end\{" + re.escape(env) + r"\}", s[i:])
                    i = i + endm.end() if endm else len(s)
                elif name == "begin" and env in ("itemize", "enumerate", "description"):
                    out.append("\n")
                elif name == "end" and env in ("itemize", "enumerate", "description"):
                    out.append("\n")
                # other environments: unwrap (keep content)
                continue
            if name == "item":
                i = _skip_opt_args(s, i)
                out.append("\n- ")
                continue
            if name in _DROP_CMDS:
                i = _skip_opt_args(s, i)
                if i < len(s) and s[i] == "{":
                    _, i = _read_braced(s, i)
                continue
            if name in _FORMAT_CMDS:
                i = _skip_opt_args(s, i)
                if i < len(s) and s[i] == "{":
                    inner, i = _read_braced(s, i)
                    out.append(_clean_tex_segment(inner))
                continue
            if len(name) == 1 and not name.isalpha():
                out.append({"%": "%", "&": "&", "$": "$", "#": "#", "_": "_",
                            "{": "{", "}": "}", "\\": " "}.get(name, " "))
                continue
            # unknown command: drop name + optional args, keep braced text
            i = _skip_opt_args(s, i)
            if i < len(s) and s[i] == "{":
                inner, i = _read_braced(s, i)
                out.append(_clean_tex_segment(inner))
            continue
        if c == "$":
            # inline math: drop the formula
            j = s.find("$", i + 1)
            if j == -1:
                break
            i = j + 1
            continue
        if c in "{}":
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def extract_tex(raw):
    s = _strip_comments(raw)
    m = re.search(r"\\begin\{document\}", s)
    if m:
        s = s[m.end():]
        e = re.search(r"\\end\{document\}", s)
        if e:
            s = s[:e.start()]
    # display math
    s = re.sub(r"\\\[(.*?)\\\]", " ", s, flags=re.S)
    s = re.sub(r"\$\$(.*?)\$\$", " ", s, flags=re.S)
    # drop environments up-front too (also handled inline, belt and braces
    # for nested content the scanner might misread)
    for env in sorted(_DROP_ENVS):
        s = re.sub(r"\\begin\{" + re.escape(env) + r"\}.*?\\end\{" +
                   re.escape(env) + r"\}", " ", s, flags=re.S)
    cleaned = _clean_tex_segment(s)
    cleaned = (cleaned
               .replace("``", '"').replace("''", '"').replace("`", "'")
               .replace("---", " \u2014 ").replace("--", " \u2013 ")
               .replace("~", " ").replace("\\ldots", "\u2026"))
    # normalise paragraph structure, then restore heading lines intact
    parts, buf = [], []
    for line in cleaned.splitlines():
        if line.lstrip().startswith("#"):
            if buf:
                parts.append(join_paragraph_lines("\n".join(buf))); buf = []
            parts.append(line.strip())
        elif line.strip() == "":
            buf.append("")
        else:
            buf.append(line)
    if buf:
        parts.append(join_paragraph_lines("\n".join(buf)))
    text = "\n\n".join(p for p in parts if p.strip())
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


# ---------------------------------------------------------------- PDF

def _pdf_lines(page):
    """Lines as dicts {x0,y0,x1,y1,text,size} in block order."""
    lines = []
    d = page.get_text("dict")
    for block in d.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            text = "".join(sp.get("text", "") for sp in spans)
            if not text.strip():
                continue
            size = max((sp.get("size", 0) for sp in spans), default=0)
            x0, y0, x1, y1 = line["bbox"]
            lines.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                          "text": text.strip(), "size": size,
                          "wmode": line.get("wmode", 0)})
    return lines


def _is_two_column(lines, width):
    mid = width / 2
    gutter_lo, gutter_hi = width * 0.44, width * 0.56
    crossing = [ln for ln in lines if ln["x0"] < gutter_lo and ln["x1"] > gutter_hi
                and (ln["x1"] - ln["x0"]) < width * 0.85]
    left = [ln for ln in lines if ln["x1"] <= mid + 6]
    right = [ln for ln in lines if ln["x0"] >= mid - 6]
    if len(left) < 4 or len(right) < 4:
        return False
    # most lines must sit clearly on one side and not cross the gutter
    if len(crossing) > max(2, 0.15 * len(lines)):
        return False
    return True


def _order_lines(lines, width):
    if not _is_two_column(lines, width):
        return sorted(lines, key=lambda ln: (round(ln["y0"] / 6), ln["x0"]))
    mid = width / 2
    spanning = [ln for ln in lines if (ln["x1"] - ln["x0"]) > width * 0.65]
    cols = [ln for ln in lines if ln not in spanning]
    left = sorted([ln for ln in cols if (ln["x0"] + ln["x1"]) / 2 < mid],
                  key=lambda ln: ln["y0"])
    right = sorted([ln for ln in cols if (ln["x0"] + ln["x1"]) / 2 >= mid],
                   key=lambda ln: ln["y0"])
    spanning.sort(key=lambda ln: ln["y0"])
    out = []
    # spanning lines (title / headers) go where their y puts them relative
    # to the first column line; any later spanning line goes between columns
    top_spans = [ln for ln in spanning if left and ln["y0"] < left[0]["y0"] + 4]
    mid_spans = [ln for ln in spanning if ln not in top_spans]
    out.extend(top_spans)
    out.extend(left)
    out.extend(mid_spans)
    out.extend(right)
    return out


_CAPTION_RE = re.compile(r"^(fig\.?|figure|table|tab\.)\s*\d+", re.I)
_REF_HEADING_RE = re.compile(r"^(\d+\.?\s*)?(references|bibliography)\s*\.?$", re.I)
_MATHY_RE = re.compile(r"^[\d\s+\-=\(\)\[\]\{\}\.,:;*/<>&%$#^_~|\\]*$")


def _drop_line(text, y0, height):
    t = text.strip()
    if not t:
        return True
    if re.fullmatch(r"\d{1,4}", t):  # page number
        return True
    if re.fullmatch(r"(-?\s*\d+\s*-?)", t) and (y0 < height * 0.08 or y0 > height * 0.92):
        return True
    if _CAPTION_RE.match(t):
        return True
    # equation-ish: almost no letters, mostly symbols/digits
    letters = sum(c.isalpha() for c in t)
    symbols = sum(not c.isalnum() and not c.isspace() for c in t)
    if letters <= 2 and len(t) >= 3 and _MATHY_RE.match(t):
        return True
    if letters < 3 and symbols >= 3 and len(t.split()) <= 6:
        return True
    return False


def _is_table_line(text):
    t = text.strip()
    if len(t.split()) >= 4:
        digits = sum(c.isdigit() for c in t)
        letters = sum(c.isalpha() for c in t)
        if digits > letters and digits >= 6:
            return True
    return False


def extract_pdf(data):
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ExtractError(f"Could not read this PDF ({exc}).") from exc
    if doc.needs_pass:
        raise ExtractError("This PDF is password-protected, so its text cannot be extracted.")

    all_lines = []  # (page_no, ordered lines)
    sizes = []
    for page in doc:
        lines = _pdf_lines(page)
        for ln in lines:
            if ln["size"]:
                sizes.append(ln["size"])
        all_lines.append((page.number, page.rect.height, page.rect.width,
                          _order_lines(lines, page.rect.width)))
    doc.close()

    raw_text_chars = sum(len(ln["text"]) for _, _, _, lns in all_lines for ln in lns)
    if raw_text_chars < 20:
        raise ExtractError(
            "No extractable text was found in this PDF. It may be scanned images "
            "without a text layer; try pasting text from another version.")

    median_size = statistics.median(sizes) if sizes else 0
    paragraphs = []
    buf = []
    in_refs = False

    def flush():
        if buf:
            joined = join_paragraph_lines("\n".join(buf))
            if joined:
                paragraphs.append(joined)
            buf.clear()

    for _page_no, height, _width, lines in all_lines:
        prev_y1 = None
        prev_col = None
        for ln in lines:
            # flush when reading crosses from the left column to the right
            centre = (ln["x0"] + ln["x1"]) / 2
            col = None
            if (ln["x1"] - ln["x0"]) < _width * 0.65:
                col = 0 if centre < _width / 2 else 1
            if col is not None and prev_col is not None and col != prev_col:
                flush()
                prev_y1 = None
            if col is not None:
                prev_col = col
            t = ln["text"].strip()
            if _REF_HEADING_RE.match(t):
                in_refs = True
                flush()
                break
            if in_refs:
                continue
            if _drop_line(t, ln["y0"], height) or _is_table_line(t):
                continue
            # heading heuristics: noticeably larger type, short line
            is_heading = (median_size and ln["size"] >= median_size * 1.18
                          and len(t) <= 140 and not t.endswith("."))
            gap = (ln["y0"] - prev_y1) if prev_y1 is not None else 0
            if is_heading:
                flush()
                paragraphs.append("## " + t)
                prev_y1 = ln["y1"]
                continue
            if prev_y1 is not None and gap > max(10.0, ln["size"] * 0.9):
                flush()
            buf.append(t)
            prev_y1 = ln["y1"]
        flush()  # page break: paragraphs do not run across pages
    text = "\n\n".join(paragraphs)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text.strip()) < 20:
        raise ExtractError(
            "No usable prose text was extracted from this PDF (tables, captions "
            "and references were dropped, or the text layer is empty).")
    return text


# ---------------------------------------------------------------- DOCX

def extract_docx(data):
    import docx
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ExtractError(f"Could not read this Word document ({exc}).") from exc
    parts = []
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t and not para.style.name.startswith("Heading"):
            continue
        style = para.style.name or ""
        if style.startswith("Heading") and t:
            m = re.search(r"(\d+)", style)
            level = min(int(m.group(1)) + 1, 6) if m else 2
            parts.append("#" * level + " " + t)
        elif style.startswith("List") and t:
            parts.append("- " + t)
        elif t:
            parts.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            line = " | ".join(c for c in cells if c)
            if line:
                parts.append(line)
    body = "\n\n".join(re.sub(r"[ \t]+", " ", p).strip() for p in parts if p.strip())
    # keep list items on their own lines inside a block
    return re.sub(r"\n{3,}", "\n\n", body).strip()


# ---------------------------------------------------------------- dispatch

def extract_document(filename, data):
    lower = (filename or "").lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    if ext not in SUPPORTED:
        raise ExtractError(
            f"Unsupported file type '{ext or '(none)'}'. Supported: .txt, .md, .tex, .pdf, .docx.")
    if len(data) > 25 * 1024 * 1024:
        raise ExtractError("This file is larger than 25 MB; please split it or paste the text.")
    if ext in (".txt", ".md"):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ExtractError("This text file is not UTF-8 text. Save it as UTF-8 and try again.")
        return text
    if ext == ".tex":
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ExtractError("This .tex file is not UTF-8 text.")
        text = extract_tex(raw)
        if not text.strip():
            raise ExtractError("No body text was found in this .tex file.")
        return text
    if ext == ".pdf":
        return extract_pdf(data)
    return extract_docx(data)
