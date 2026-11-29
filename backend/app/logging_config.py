"""
Logging: timestamped lines to stdout and to a rotating file in backend/logs.
"""

import logging
import logging.handlers
import sys

from . import config

LOG_DIR = config.DATA_DIR / "logs"
_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"


def configure_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_jarvis_configured", False):
        return
    LOG_DIR.mkdir(exist_ok=True)
    root.setLevel(config.LOG_LEVEL)
    formatter = logging.Formatter(_FORMAT)
    from .security import RedactingFilter

    redact = RedactingFilter()  # API keys and the auth token never reach a log file or the console

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.addFilter(redact)
    root.addHandler(console)

    file_handler = logging.handlers.RotatingFileHandler(
        # Test runs log to their own file: on the PC their fake requests in jarvis.log looked like real ones.
        LOG_DIR / ("pytest.log" if "pytest" in sys.modules else "jarvis.log"), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redact)
    root.addHandler(file_handler)

    if config.LOG_LEVEL != "DEBUG":
        for noisy in ("uvicorn.access", "urllib3", "httpx", "comtypes", "PIL", "faster_whisper"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    root._jarvis_configured = True  # type: ignore[attr-defined]
