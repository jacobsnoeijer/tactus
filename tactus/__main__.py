#!/usr/bin/env python3
"""Program's entry point."""

import contextlib
import datetime
import os
import sys

from .application import application
from .argparse_wrapper import get_args_parser
from .config_parser import (
    ConfigPaths,
    ParsedConfig,
    get_main_json_schema,
    use_application,
    use_schema_file,
)
from .host_actions import TactusHost
from .logs import NAMESPACE, LoggerHandlers, log_elapsed_time, logger

# Enable logger if the project is being used as an application
logger.enable(NAMESPACE)


@log_elapsed_time()
def main(argv=None):
    """Program's main routine."""
    if argv is None:
        argv = sys.argv[1:]

    args = get_args_parser().parse_args(argv)

    # Commands that manage their own config (e.g. "test") skip standard config loading
    if getattr(args, "standalone_command", False):
        args.run_command(args=args)
        return

    # Evaluate tactus host and config paths
    tactus_host = TactusHost().detect_tactus_host()
    with contextlib.suppress(AttributeError):
        if args.schema_file is not None:
            # Chosen on the command line: it leads the path the config is
            # validated against, and the same path the job will use.
            use_schema_file(args.schema_file)
    with contextlib.suppress(AttributeError):
        if args.config_data_dir is not None:
            for config_data_dir in args.config_data_dir[::-1]:
                ConfigPaths.CONFIG_DATA_SEARCHPATHS.insert(0, config_data_dir)
    config = ParsedConfig.from_file(
        args.config_file,
        json_schema=get_main_json_schema(),
        host=tactus_host,
    )

    with contextlib.suppress(KeyError):
        # Reset default loglevel if specified in the config
        logger.configure(
            handlers=LoggerHandlers(default_level=config["general.loglevel"])
        )

    # The record of where a run came from is about the application that was started, so
    # an application's case says its own name here, not the package it is built on
    app = application()
    config = config.copy(
        update={
            "genesis": {
                "command": app.PACKAGE_NAME + " " + " ".join(argv),
                "package": app.PACKAGE_NAME,
                "version": app.VERSION,
                "time": datetime.datetime.now().isoformat(timespec="seconds"),
                "user": os.environ.get("USER"),
            }
        }
    )
    args.run_command(args=args, config=config)


def main_for(package, package_directory=None):
    """Build the entry point of an application: tactus's command line, run as `package`.

    A package built on tactus needs one function for its console script to name, and
    this is it. It says the process runs as `package` -- its files are searched before
    tactus's, its name is the one the run is announced under -- and then hands the
    command line to tactus, so the commands, their arguments and their defaults are all
    tactus's:

        # my_app/__main__.py
        from tactus.__main__ import main_for

        main = main_for("my_app")

    Args:
        package (str): Import name of the application's package.
        package_directory (Path, optional): Where it is, if the caller knows.

    Returns:
        Callable: `main(argv=None)`, tactus's own entry point announced as `package`.
    """
    use_application(package, package_directory)
    # Not `main` itself: that one carries tactus's banner, and a run says one name, once.
    return log_elapsed_time()(main.__wrapped__)


if __name__ == "__main__":
    main()
