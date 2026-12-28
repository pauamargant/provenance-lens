"""Local web GUI for the Mesmer sentence detector.

Binds to 127.0.0.1 only, rejects unexpected Host/Origin, makes no external
calls. Inference runs one request at a time on a single dedicated thread,
which also loads the model. Submitted text is never written to disk or logs.
"""
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")

import queue
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, os.path.expanduser("~/mesmer"))

from extract import ExtractError, extract_document  # noqa: E402
import segments as segmod  # noqa: E402

MIN_WORDS = 50
MAX_TEXT_CHARS = 2_000_000

_worker = None  # InferenceWorker, set in create_app / lifespan


class InferenceWorker(threading.Thread):
    """Single dedicated thread: loads SentenceDetector, then serves a queue."""

    def __init__(self):
        super().__init__(daemon=True, name="mesmer-inference")
        self.jobs = queue.Queue()
        self.ready = False
        self.loading = True
        self.error = None
        self.busy = False
        self.started_at = time.time()

    def run(self):
        try:
            if os.environ.get("MESMER_GUI_FAKE_MODEL") == "1":
                det = _FakeDetector()
            else:
                from sentences import SentenceDetector
                det = SentenceDetector()
        except Exception as exc:  # never leak text; type/message only
            self.error = f"{type(exc).__name__}: {exc}"
            self.loading = False
            while True:
                fut = self.jobs.get()
                if fut is None:
                    return
                fut.set_exception(RuntimeError(self.error))
        self.detector = det
        self.ready = True
        self.loading = False
        while True:
            job = self.jobs.get()
            if job is None:
                return
            text, fut = job
            self.busy = True
            try:
                fut.set_result(det.analyze(text))
            except Exception as exc:
                fut.set_exception(exc)
            finally:
                self.busy = False


class _FakeDetector:
    """Deterministic stand-in used only under MESMER_GUI_FAKE_MODEL=1 (tests)."""
    def analyze(self, text):
        import segments as s
        spans = s.find_headings(text)  # not used for splitting; harmless
        sentences = []
        pos = 0
        for m in __import__("re").finditer(r"[^.!?]+[.!?]*\s*", text):
            chunk = m.group(0)
            if not chunk.strip():
                continue
            start = pos + (len(chunk) - len(chunk.lstrip()))
            end = start + len(chunk.strip())
            sentences.append({"start": start, "end": end, "text": text[start:end],
                              "label": "human", "p": [0.9, 0.05, 0.05]})
            pos = m.end()
        if not sentences and text.strip():
            sentences = [{"start": 0, "end": len(text.rstrip()), "text": text.rstrip(),
                          "label": "human", "p": [0.9, 0.05, 0.05]}]
        words = len(text.split())
        return {"verdict": "human", "probs": {"human": 0.9, "ai": 0.05, "ai_edited": 0.05},
                "words": words, "flagged_fraction": 0.0, "sentences": sentences}


_worker_singleton = None


def get_worker():
    global _worker_singleton
    if _worker_singleton is None:
        _worker_singleton = InferenceWorker()
        _worker_singleton.start()
    return _worker_singleton


def build_result(text, raw):
    headings = segmod.find_headings(text)
    segments_list, sentences, share, sections = segmod.build_segments(
        text, raw["sentences"], headings)
    overall = segmod.overall_category(raw["verdict"], raw["probs"])
    total_words = sum(v["words"] for v in share.values())
    return {
        "status": "ok",
        "verdict": raw["verdict"],
        "overall_category": overall,
        "probs": raw["probs"],
        "words": raw["words"],
        "share_words": total_words,
        "share": share,
        "flagged_fraction": raw.get("flagged_fraction", 0.0),
        "mismatch": segmod.mismatch_note(overall, share),
        "headings": headings,
        "sections": sections,
        "sentences": sentences,
        "segments": segments_list,
    }


_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver"}


def _host_ok(host):
    if not host:
        return False
    h = host.strip().lower()
    name = h.rsplit(":", 1)[0] if not h.startswith("[") else h.split("]")[0] + "]"
    return name in _ALLOWED_HOSTS or h in _ALLOWED_HOSTS


def _origin_ok(origin):
    if not origin:
        return True  # non-browser clients (tests, curl)
    from urllib.parse import urlparse
    parsed = urlparse(origin)
    return parsed.scheme in ("http",) and _host_ok(parsed.netloc)


app = FastAPI(title="Provenance Lens", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    if not _host_ok(request.headers.get("host", "")):
        return JSONResponse({"detail": "Unexpected Host header; this app only serves local requests."}, status_code=403)
    if request.method not in ("GET", "HEAD"):
        if not _origin_ok(request.headers.get("origin", "")):
            return JSONResponse({"detail": "Unexpected Origin header; request refused."}, status_code=403)
    return await call_next(request)


@app.get("/api/status")
def status():
    w = get_worker()
    return {"ready": w.ready, "loading": w.loading, "busy": w.busy, "error": w.error,
            "uptime_s": round(time.time() - w.started_at, 1)}


class AnalyzeRequest(BaseModel):
    text: str


def _score(text):
    """Run one analyze() on the inference thread; returns the raw result."""
    w = get_worker()
    if w.error:
        raise HTTPException(status_code=503, detail=f"The detector failed to start: {w.error}")
    if not w.ready:
        raise HTTPException(status_code=503, detail="The detector is still loading; try again in a moment.")
    fut = Future()
    w.jobs.put((text, fut))
    try:
        return fut.result()
    except Exception:
        raise HTTPException(status_code=500, detail="Analysis failed. The detector reported an internal error; no text was saved.")


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest):
    text = req.text
    if not text.strip():
        raise HTTPException(status_code=400, detail="Enter or paste some text first.")
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(status_code=413, detail="This text is too long for one check; please split it.")
    words = len(text.split())
    if words < MIN_WORDS:
        return {"status": "too_short", "words": words, "min_words": MIN_WORDS}
    return build_result(text, _score(text))


# ---------------------------------------------------------------------------
# v1 API for programmatic / LLM clients. Hand this to an LLM:
#   GET  http://127.0.0.1:8765/api/v1/openapi.json   (full spec)
#   POST http://127.0.0.1:8765/api/v1/detect         {"text": "..."}
#        or {"texts": ["...", "..."]} for a batch (max 20, scored in order)
# Responses per text: verdict + category + probs when >= 50 words, else
# {"status": "too_short", "reliable": false, ...} with no verdict.
def _detect_one(text):
    if not isinstance(text, str) or not text.strip():
        return {"status": "error", "reliable": False, "error": "empty text"}
    words = len(text.split())
    if words < MIN_WORDS:
        return {"status": "too_short", "reliable": False, "words": words,
                "min_words": MIN_WORDS,
                "error": f"too short to judge reliably (need >= {MIN_WORDS} words)"}
    if len(text) > MAX_TEXT_CHARS:
        return {"status": "error", "reliable": False, "words": words,
                "error": "text too long for one check; please split it"}
    result = build_result(text, _score(text))
    return {
        "status": "ok",
        "reliable": True,
        "verdict": result["verdict"],               # human | ai | ai_edited
        "category": result["overall_category"],     # + uncertain (p_human<0.5)
        "probs": result["probs"],                   # {human, ai, ai_edited}
        "words": result["words"],
        "flagged_fraction": result["flagged_fraction"],
        "share_of_text": result["share"],          # words share per category
        "mismatch_note": result["mismatch"],        # verdict vs sentences differ
        "sentences": [
            {"text": s["text"], "label": s["label"], "category": s["category"],
             "p": s["p"],
             "probs": {"human": s["p"][0], "ai": s["p"][1], "ai_edited": s["p"][2]}}
            for s in result["sentences"]
        ],
    }


class DetectRequest(BaseModel):
    text: str | None = None
    texts: list[str] | None = None


@app.get("/api/v1/health")
def v1_health():
    """Detector readiness for API clients."""
    w = get_worker()
    return {"ready": w.ready, "busy": w.busy, "error": w.error}


@app.get("/api/v1/openapi.json")
def v1_openapi():
    """OpenAPI spec for this v1 API (give this URL to an LLM client)."""
    return app.openapi()


@app.post("/api/v1/detect")
def v1_detect(req: DetectRequest):
    """Detect whether text reads as AI-written, AI-edited, or human.

    Body: {"text": "..."} for one text, or {"texts": ["...", ...]} (max 20)
    for a batch, scored sequentially in order. English only; unreliable
    below 50 words (those return status "too_short" with no verdict).
    'category' adds "uncertain" (raw human label, human probability < 0.5);
    sentence 'category' uses the same rule. 'share_of_text' is the share of
    words in sentences of each category, NOT a probability of AI authorship.
    """
    if (req.text is None) == (req.texts is None):
        raise HTTPException(status_code=400, detail="Send exactly one of 'text' or 'texts'.")
    if req.texts is not None:
        if not req.texts:
            raise HTTPException(status_code=400, detail="'texts' must not be empty.")
        if len(req.texts) > 20:
            raise HTTPException(status_code=400, detail="Batch limit is 20 texts per request.")
        return {"results": [_detect_one(t) for t in req.texts]}
    return _detect_one(req.text)


@app.post("/api/extract")
async def extract(file: UploadFile = File(...)):
    data = await file.read()
    try:
        text = extract_document(file.filename or "", data)
    except ExtractError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"text": text, "filename": file.filename, "words": len(text.split())}


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html", media_type="text/html; charset=utf-8")


@app.get("/favicon.ico")
def favicon():
    from fastapi.responses import Response
    return Response(status_code=204)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# uvicorn entry point: `uvicorn app:app` -- model loads lazily-but-immediately
# on first status poll via get_worker(), i.e. at startup in practice.
