from threading import Lock
from typing import Any

_engine: Any = None
_lock = Lock()


def read_lines(image: Any) -> list[str]:
    global _engine
    with _lock:
        if _engine is None:
            from rapidocr import RapidOCR
            _engine = RapidOCR(params={
                "Global.log_level": "error", "Global.text_score": 0.5,
                "Det.limit_type": "max", "Det.limit_side_len": 960,
            })
        result = _engine(image)
        return [line.strip() for line in (result.txts or ()) if line.strip()]


def release() -> None:
    global _engine
    with _lock:
        _engine = None
