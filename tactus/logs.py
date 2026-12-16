#!/usr/bin/env python3
"""Logging-related classes, functions and definitions."""

import inspect
import logging as builtin_logging
import os
import pprint
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

import humanize
from loguru import logger

from .application import application
from .aux_types import QuasiConstant

#: The namespace of tactus's own modules. Not the application's name: a log record is
#: filtered by the module that wrote it, and the modules that write them are tactus's
#: whoever the run belongs to. An application that wants to see them enables this.
NAMESPACE = __name__.partition(".")[0]


class LogDefaults(QuasiConstant):
    """Defaults used for the logging system."""

    LEVEL = os.environ.get("TACTUS_LOGLEVEL", os.environ.get("LOGURU_LEVEL", "INFO"))
    DIRECTORY = Path().home() / ".logs" / NAMESPACE
    RETENTION_TIME = "1 week"
    SINKS = {
        "console": sys.stderr,
    }


@dataclass
class LogFormatter:
    """Helper class to setup logging without poluting the module's main scope."""

    datetime: str = "<green>{time:YYYY-MM-DD HH:mm:ss}</green>"
    level: str = "<level>{level: <8}</level>"
    code_location: str = (
        "<cyan>@{name}</cyan>:<cyan>{function}</cyan> "
        + "<cyan><{file.path}</cyan>:<cyan>{line}>:</cyan>"
    )
    message: str = "<level>{message}</level>"

    def format_string(self, loglevel: str):
        """Return the appropriate fmt string according to log level and fmt opts."""
        rtn = f"{self.datetime} | {self.level} | "

        loglevel = logger.level(loglevel.upper())
        if loglevel.no < 20:  # More detail than just "INFO"
            rtn = f"{self.code_location}\n{rtn}"

        rtn += f"{self.message}"
        return rtn


class LoggerHandlers(Sequence):
    """Helper class to configure logger handlers when using `loguru.logger.configure`."""

    def __init__(self, default_level: str = LogDefaults.LEVEL, **sinks):
        """Initialise instance with default loglevel and sinks."""
        self.default_level = default_level.upper()
        self.handlers = {}
        for name, sink in {**LogDefaults.SINKS, **sinks}.items():
            self.add(name=name, sink=sink)

    def add(self, name, sink, **configs):
        """Add handler to instance."""
        configs["level"] = configs.pop("level", self.default_level).upper()
        configs["format"] = configs.pop(
            "format", LogFormatter().format_string(configs["level"])
        )

        try:
            configs["sink"] = Path(sink)
            configs["retention"] = configs.get("retention", LogDefaults.RETENTION_TIME)
        except TypeError:
            configs["sink"] = sink

        self.handlers[name] = configs

    def __repr__(self):
        return pprint.pformat(self.handlers)

    # Implement abstract methods
    def __getitem__(self, item):
        return tuple(self.handlers.values())[item]

    def __len__(self):
        return len(self.handlers)


def log_elapsed_time(package_name=None, version=None, **kwargs):
    """Return a decorator that logs beginning, exit and elapsed time of function.

    Args:
        package_name (str, optional): What to call the run. Left out, as it normally
            is, this is the application the process runs as.
        version (str, optional): Which version of it to say, likewise.
        **kwargs: `name` to use a fixed phrase instead of the run's own.
    """

    def log_elapsed_time_decorator(function):
        """Wrap `function` and log beginning, exit and elapsed time."""

        def name_of_run():
            """Announce the run, at the moment it starts.

            Read here rather than when the decorator is applied, because an application
            package says what it is *after* it imported tactus: a name fixed at import
            would always be tactus's, and `my_app` would log itself as something else.
            """
            if "name" in kwargs:
                return kwargs["name"]
            if function.__name__ != "main":
                return function.__name__
            app = application()
            name = package_name or app.PACKAGE_NAME
            announced_version = version or app.VERSION
            command = " ".join([name, *sys.argv[1:]])
            return f'{name} v{announced_version} --> "{command}"'

        @wraps(function)
        def wrapper(*args, **kwargs):
            name = name_of_run()
            logger.opt(colors=True).info("<blue>Start {}</blue>", name)

            t_start = time.time()
            function_rtn = function(*args, **kwargs)
            elapsed = time.time() - t_start

            if elapsed < 60:
                logger.opt(colors=True).info(
                    "<blue>Leaving {}. Total runtime: {:.2f}s.</blue>", name, elapsed
                )
            else:
                logger.opt(colors=True).info(
                    "<blue>Leaving {}. Total runtime: {}s (~{}).</blue>",
                    name,
                    elapsed,
                    humanize.precisedelta(elapsed),
                )

            return function_rtn

        return wrapper

    return log_elapsed_time_decorator


class InterceptHandler(builtin_logging.Handler):
    """Add logging handler to augment python stdlib logging.

    Logs which would otherwise go to stdlib logging are redirected through
    loguru.
    """

    def emit(self, record: builtin_logging.LogRecord) -> None:
        """Emit a record.

        Parameters:
            record(builtin_logging.LogRecord): Output record
        """
        # Get corresponding Loguru level if it exists.
        level = "INFO"
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Find caller from where originated the logged message.
        frame = inspect.currentframe()
        depth = 0
        while frame and (
            depth == 0 or frame.f_code.co_filename == builtin_logging.__file__
        ):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


logger.configure(handlers=LoggerHandlers())
# Disable logger by defalt in case the project is used as a library. Leave it for the user
# to enable it if they so wish.
logger.disable(NAMESPACE)
