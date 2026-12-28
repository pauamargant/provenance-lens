import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["MESMER_GUI_FAKE_MODEL"] = "1"

from extract import extract_pdf, extract_tex, join_paragraph_lines
import segments as seg


# ---------- Uncertain rule ----------
def test_uncertain_rule():
    assert seg.category_for("human", [0.9, 0.05, 0.05]) == "human"
    assert seg.category_for("human", [0.49, 0.3, 0.21]) == "uncertain"
    assert seg.category_for("human", [0.12, 0.8, 0.08]) == "uncertain"  # cautious human label
    assert seg.category_for("ai", [0.05, 0.9, 0.05]) == "ai"
    assert seg.category_for("ai_edited", [0.05, 0.2, 0.75]) == "ai_edited"
    assert seg.overall_category("human", {"human": 0.4, "ai": 0.35, "ai_edited": 0.25}) == "uncertain"
    assert seg.overall_category("ai", {"human": 0.1, "ai": 0.8, "ai_edited": 0.1}) == "ai"


# ---------- segment building ----------
def test_segments_join_exactly_and_exclude_headings():
    text = "## Intro heading\nFirst sentence here is human.\n\nSecond AI sentence follows now! Trailing gap.  "
    sentences = [
        {"start": 0, "end": 15, "text": text[0:15], "label": "human", "p": [0.9, 0.05, 0.05]},
        {"start": 16, "end": 47, "text": text[16:47], "label": "human", "p": [0.95, 0.03, 0.02]},
        {"start": 49, "end": 79, "text": text[49:79], "label": "ai", "p": [0.05, 0.9, 0.05]},
        {"start": 80, "end": 93, "text": text[80:93], "label": "human", "p": [0.3, 0.4, 0.3]},
    ]
    segments, enriched, share, sections = seg.build_segments(text, sentences)
    assert "".join(s["text"] for s in segments) == text
    assert sections and sections[0]["title"] == "Intro heading"
    # heading words (2) excluded from share totals
    assert sum(v["words"] for v in share.values()) == 5 + 5 + 2
    assert enriched[0]["category"] == "human"  # wholly inside heading: no scored words
    assert enriched[0]["words"] == 0
    assert enriched[3]["category"] == "uncertain"
    assert abs(sections[0]["flagged_fraction"] - 5 / 12) < 0.001


def test_segments_unicode_offsets():
    text = "Emoji 😀 and “café” maths ∑x ≤ 5 stay aligned. Second sentence here."
    mid = text.index(".") + 1
    sentences = [
        {"start": 0, "end": mid, "text": text[:mid], "label": "ai", "p": [0.05, 0.9, 0.05]},
        {"start": mid + 1, "end": len(text) - 1, "text": text[mid + 1:-1], "label": "human", "p": [0.9, 0.05, 0.05]},
    ]
    segments, enriched, share, _ = seg.build_segments(text, sentences)
    assert "".join(s["text"] for s in segments) == text
    assert segments[0]["text"] == text[:mid]


# ---------- LaTeX ----------
TEX = r"""
\documentclass{article}
\usepackage{amsmath}
\title{Ignored}
\begin{document}
\section{Introduction}
This is \emph{important} text with a citation \cite{smith2020} and a ref \ref{sec:x}.
% a comment to strip
Display follows:
\begin{equation} E = mc^2 \label{eq:e} \end{equation}
\begin{figure} \caption{My caption} \includegraphics{a.png} \end{figure}
\begin{itemize}
\item First item text
\item Second \textbf{bold} item
\end{itemize}
\[ x = \sum_i x_i \]
See \citep{a,b} for details, and \label{sec:x} done.
\begin{thebibliography}{9}
\bibitem{s} Smith, references should vanish.
\end{thebibliography}
\end{document}
"""

def test_tex_cleaning():
    out = extract_tex(TEX)
    assert "## Introduction" in out
    assert "important" in out and "bold" in out
    assert "First item text" in out and "Second" in out
    for gone in ["Ignored", "smith2020", "My caption", "mc^2", "sum_i",
                 "references should vanish", "a comment", "\\cite", "\\ref",
                 "documentclass"]:
        assert gone not in out, gone
    # paragraphs joined onto single lines
    assert all(len(ln) < 400 for ln in out.splitlines())


def test_join_paragraph_lines_dehyphenates():
    out = join_paragraph_lines("This is a long para-\ngraph wrapped over\ntwo lines.\n\nNew para here.")
    assert out == "This is a long paragraph wrapped over two lines.\n\nNew para here."


# ---------- PDF ----------
def _make_two_column_pdf():
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((200, 50), "A Two Column Title", fontsize=16)
    left = ["Left column first sentence wraps", "across lines with a hy-", "phenated word joining.",
            "Left column second sentence is here.", "", "Left continues after a gap in the column."]
    for i, ln in enumerate(left):
        page.insert_text((40, 90 + i * 16), ln, fontsize=11)
    right = ["Right column starts after left.", "Right column second sentence here.", "1"]
    for i, ln in enumerate(right):
        page.insert_text((330, 90 + i * 16), ln, fontsize=11)
    # references block at bottom of right column
    page.insert_text((330, 200), "References", fontsize=11)
    page.insert_text((330, 216), "Should not appear in output at all.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def test_pdf_two_column_and_joining():
    out = extract_pdf(_make_two_column_pdf())
    assert "A Two Column Title" in out
    # left column read fully before right column
    assert out.index("Left column second sentence") < out.index("Right column starts")
    assert "Left continues after a gap in the column.\n\nRight column starts" in out
    # hyphen across lines rejoined, lines joined into paragraphs
    assert "hyphenated" in out
    assert "across lines with a hyphenated word joining" in out
    # references dropped, standalone page number dropped
    assert "Should not appear" not in out
    assert "\n1\n" not in "\n" + out + "\n"
    # paragraphs separated by blank lines, no single wrapped line fragments
    assert "\n\n" in out


def test_pdf_no_text(tmp_path):
    import pymupdf
    doc = pymupdf.open(); doc.new_page(); data = doc.tobytes(); doc.close()
    try:
        extract_pdf(data)
        raise AssertionError("expected ExtractError")
    except Exception as exc:
        assert "No extractable text" in str(exc)


# ---------- API (fake model) ----------
def test_api_behaviour():
    os.environ["MESMER_GUI_FAKE_MODEL"] = "1"
    from fastapi.testclient import TestClient
    import app as appmod
    client = TestClient(appmod.app)
    # host / origin guards
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    r = TestClient(appmod.app).post("/api/analyze", json={"text": "x " * 60},
                                    headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    # too short / empty
    r = client.post("/api/analyze", json={"text": "Only a few words here."})
    assert r.json()["status"] == "too_short"
    r = client.post("/api/analyze", json={"text": "   "})
    assert r.status_code == 400
    # unsupported upload
    r = client.post("/api/extract", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400 and "Unsupported" in r.json()["detail"]
    # ok path with fake model, segments join exactly
    text = ("This is a perfectly ordinary sentence about gardens and weather. "
            "Another ordinary sentence follows it here. " * 4)
    r = client.post("/api/analyze", json={"text": text})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert "".join(s["text"] for s in body["segments"]) == text
    # v1 API for LLM/programmatic clients
    r = client.get("/api/v1/health"); assert r.status_code == 200 and "ready" in r.json()
    r = client.get("/api/v1/openapi.json"); assert r.status_code == 200 and "/api/v1/detect" in r.json()["paths"]
    r = client.post("/api/v1/detect", json={"text": text})
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["verdict"] == "human"
    assert r.json()["sentences"][0]["probs"]["human"] > 0.5
    r = client.post("/api/v1/detect", json={"texts": [text, "too short"]})
    assert r.json()["results"][0]["status"] == "ok" and r.json()["results"][1]["status"] == "too_short"
    assert r.json()["results"][1]["reliable"] is False
    assert client.post("/api/v1/detect", json={}).status_code == 400
    assert client.post("/api/v1/detect", json={"text": text, "texts": [text]}).status_code == 400
    # script text is data, never markup: served page builds DOM via textContent;
    # the API returns it as a plain JSON string
    script_text = "<script>alert(1)</script> " + ("word " * 60)
    r = client.post("/api/analyze", json={"text": script_text})
    assert r.status_code == 200
    assert "<script>alert(1)</script>" in r.json()["segments"][0]["text"]
