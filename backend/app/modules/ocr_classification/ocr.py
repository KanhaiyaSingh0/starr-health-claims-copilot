"""Page text extraction with native PDF text and local RapidOCR fallback."""

from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

import pymupdf

_RAPIDOCR_INITIALIZATION_LOCK = Lock()
_SHARED_ENGINE_LOCK = Lock()
_SHARED_ENGINE: "RapidOCREngine | None" = None


@dataclass(frozen=True)
class PageText:
    page_number: int
    text: str
    method: str
    confidence: float


class OCRAdapter(Protocol):
    def recognize(self, image_bytes: bytes) -> tuple[str, float]:
        """Return recognized text and mean OCR confidence."""


class RapidOCREngine:
    """Lazy, process-local OCR using the RapidOCR ONNX Runtime model."""

    def __init__(self) -> None:
        self._engine: Any | None = None
        self._lock = Lock()

    def recognize(self, image_bytes: bytes) -> tuple[str, float]:
        if not image_bytes:
            raise ValueError("Cannot OCR an empty image")

        with self._lock:
            if self._engine is None:
                import cv2
                import rapidocr_onnxruntime.utils as rapidocr_utils
                from rapidocr_onnxruntime import RapidOCR

                with _RAPIDOCR_INITIALIZATION_LOCK:
                    cv2.setNumThreads(1)
                    # RapidOCR does not expose ORT session thread options.
                    original_session_options = rapidocr_utils.SessionOptions

                    def bounded_session_options() -> Any:
                        options = original_session_options()
                        options.intra_op_num_threads = 1
                        options.inter_op_num_threads = 1
                        return options

                    rapidocr_utils.SessionOptions = bounded_session_options
                    try:
                        self._engine = RapidOCR()
                    finally:
                        rapidocr_utils.SessionOptions = original_session_options
            result, _timings = self._engine(image_bytes)

        if not result:
            return "", 0.0

        lines = [str(item[1]).strip() for item in result if len(item) >= 3 and str(item[1]).strip()]
        scores = [float(item[2]) for item in result if len(item) >= 3 and str(item[1]).strip()]
        if not lines or not scores:
            return "", 0.0
        return "\n".join(lines), sum(scores) / len(scores)


def extract_document_pages(
    path: Path,
    ocr: OCRAdapter,
    render_scale: float = 2.0,
) -> list[PageText]:
    """Extract page-level text, distinguishing native PDF text from OCR."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        pages: list[PageText] = []
        with pymupdf.open(path) as document:
            for index, page in enumerate(document, start=1):
                native_text = page.get_text("text").strip()
                if native_text:
                    pages.append(
                        PageText(
                            page_number=index,
                            text=native_text,
                            method="native_pdf_text",
                            confidence=1.0,
                        )
                    )
                    continue

                image_bytes = page.get_pixmap(
                    matrix=pymupdf.Matrix(render_scale, render_scale),
                    alpha=False,
                ).tobytes("png")
                try:
                    recognized_text, confidence = ocr.recognize(image_bytes)
                finally:
                    del image_bytes
                pages.append(
                    PageText(
                        page_number=index,
                        text=recognized_text,
                        method="rapidocr_onnxruntime",
                        confidence=confidence,
                    )
                )
        return pages

    if suffix not in {".jpg", ".jpeg", ".png"}:
        raise ValueError(f"Unsupported document extension: {suffix or '<none>'}")

    text, confidence = ocr.recognize(path.read_bytes())
    return [
        PageText(
            page_number=1,
            text=text,
            method="rapidocr_onnxruntime",
            confidence=confidence,
        )
    ]


def get_rapid_ocr_engine() -> RapidOCREngine:
    """Lazily retain one model/session set for this application process."""
    global _SHARED_ENGINE
    with _SHARED_ENGINE_LOCK:
        if _SHARED_ENGINE is None:
            _SHARED_ENGINE = RapidOCREngine()
        return _SHARED_ENGINE
