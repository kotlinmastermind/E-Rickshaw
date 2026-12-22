"""Dedicated stdout logging for background worker lifecycle and cycle markers.

Uvicorn's default logging configuration does not enable INFO-level records for
application loggers. Worker operations need explicit INFO visibility so a live
API cannot be mistaken for successful background processing.
"""
import logging
import sys


WORKER_LOGGER_NAME = "vaisentra.workers"

class _CurrentStdout:
    """Resolve stdout at write time so test capture and process stream swaps work."""

    def write(self, message: str) -> int:
        return sys.stdout.write(message)

    def flush(self) -> None:
        sys.stdout.flush()


worker_logger = logging.getLogger(WORKER_LOGGER_NAME)
worker_logger.setLevel(logging.INFO)
worker_logger.propagate = False

if not any(getattr(handler, "_vaisentra_worker_handler", False) for handler in worker_logger.handlers):
    handler = logging.StreamHandler(_CurrentStdout())
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"
        )
    )
    handler._vaisentra_worker_handler = True
    worker_logger.addHandler(handler)
