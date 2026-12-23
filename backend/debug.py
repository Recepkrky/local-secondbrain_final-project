"""Opt-in structured tracing. Never send debug records over desktop stdout."""
import logging
import json
from datetime import datetime, timezone

DEBUG = False
logger = logging.getLogger("core.debug")
logger.propagate = False


def trace(event, **fields):
    if DEBUG:
        if not logger.handlers:
            logger.setLevel(logging.DEBUG)
            logger.addHandler(logging.StreamHandler())
        logger.debug(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(), event=event,
                                     **fields), default=str, ensure_ascii=False))


def require_debug():
    if not DEBUG:
        raise RuntimeError("Run through python -m backend.evaluation to enable debug mode")
