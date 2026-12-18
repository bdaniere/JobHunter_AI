import logging
import sys


def create_logger() -> logging.Logger:
    """Create a CLI logger that separates normal output from errors."""

    logger = logging.Logger("jobhunter.cli", level=logging.INFO)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.addFilter(lambda record: record.levelno < logging.ERROR)
    logger.addHandler(stdout_handler)
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.ERROR)
    logger.addHandler(stderr_handler)
    return logger
