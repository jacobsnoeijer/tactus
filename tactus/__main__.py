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


def _run(argv=None):
    """The command line of a run: parse `argv`, read its config, run the command.

    The command line is tactus's and the application's, which `get_args_parser` finds by
    asking the application this process runs as -- so a run and its command line are the
    same one answer twice.

    Args:
        argv (list, optional): The arguments, `sys.argv[1:]` left out.

    """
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


def _entry_point():
    """Build the entry point of a run: tactus's command line, as a function named `main`.

    Returns:
        Callable: A function named `main`, which is how `log_elapsed_time` recognises the
            entry point of a run -- everything else it decorates announces itself by its
            own name -- and which is therefore also what says the name of the application
            that claimed the process.
    """

    def main(argv=None):
        """Program's main routine."""
        return _run(argv)

    return main


#: tactus's own command line, as `pyproject.toml` names it.
main = log_elapsed_time()(_entry_point())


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

    Work of its own to put on that command line goes in one more file, which is the
    application's, not tactus's:

        # my_app/argparse_wrapper.py
        from tactus.argparse_wrapper import get_common_parser


        def add_commands(parser, commands):
            # Configure the parsers of my_app's commands.
            parser_sum = commands.add_parser("sum", parents=[get_common_parser()])
            parser_sum.set_defaults(run_command=sum_command)

    `tactus.argparse_wrapper` names the file and the function it looks for, and calls it
    with the parser tactus has finished and its `commands` action -- so the file does what
    a parser of its own used to do, and nothing else: most of the time one line,
    `commands.add_parser(...)`, plus `parents=[get_common_parser()]` to accept the
    arguments every tactus command takes and `set_defaults(run_command=...)` to say what
    runs. It is also where an application changes a default of a command tactus wrote, or
    adds a sub-command below one of tactus's (`subparsers_of`). A command function is
    called as `run_command(args=args, config=config)`, with the config already read and
    validated against the application's schema; one that loads its own config instead says
    so with `set_defaults(standalone_command=True)` and is called as
    `run_command(args=args)`. See `docs/markdown_docs/applications.md`.

    Args:
        package (str): Import name of the application's package.
        package_directory (Path, optional): Where it is, if the caller knows.

    Returns:
        Callable: `main(argv=None)`, tactus's entry point announced as `package`, with
            tactus's commands and the application's on its command line.
    """
    use_application(package, package_directory)
    # Not `main` itself: that one carries tactus's banner, and a run says one name, once.
    # The application's commands are not passed here: the parser asks for them, and finds
    # them in the application's own `argparse_wrapper.py`.
    return log_elapsed_time()(_entry_point())


if __name__ == "__main__":
    main()
