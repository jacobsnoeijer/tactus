#!/usr/bin/env python3
"""Which package a tactus process runs as.

Tactus is a package other packages are built on, and a run is *one* of them: the command
line a user types, the name a log announces the run under, the config a run falls back on
and the project whose files are being edited are those of the application that was
started, not those of tactus. Nothing else in tactus needs to know that -- a plug-in
contributes schema files and tasks and has no opinion about it -- so it is one value,
resolved where it can not be:

- a process that imports an application package says so itself, by calling
  `tactus.config_parser.use_application` from it -- `python -m my_app <command>` and
  `python -m adder <command>` both start that way;
- a job on a compute node is a fresh process that runs a container tactus ships, so it
  is told by `TACTUS_APPLICATION`, which tactus exports next to `TACTUS_SCHEMAS_DIR`, and
  it answers that by importing the package: `set_application_from_environment`;
- a process that says neither runs as tactus, which is what a stand-alone tactus run
  and every unit test of tactus itself are.

Read the answer with `application()`. Because the answer can arrive after this module is
imported -- an application package is what pulls tactus in -- nothing here is a constant:
ask where a value is used, not at import.
"""

import importlib
import os
from importlib.metadata import version as _package_version
from pathlib import Path
from typing import Optional

from .package_paths import PackagePaths

#: What tactus calls itself. Not read from `application()`: this is the name of the
#: package these paths are in, whichever run this is.
TACTUS = "tactus"

#: What a job is told its application by. Set by tactus when it writes the job, next to
#: `TACTUS_SCHEMAS_DIR`, because a container is one file tactus ships and nothing in it
#: says which application submitted it.
ENVVAR = "TACTUS_APPLICATION"

#: What `application()` answers while no application has said what this process is.
_DEFAULT: Optional[PackagePaths] = None

#: The application of this process, set by `set_application`.
_active: Optional[PackagePaths] = None


def application() -> PackagePaths:
    """The package this process runs as.

    Returns:
        PackagePaths: The application named by `set_application`, or tactus's own paths
            in a process where nothing named one.
    """
    global _DEFAULT  # noqa: PLW0603
    if _active is not None:
        return _active
    if _DEFAULT is None:
        _DEFAULT = PackagePaths.of("tactus", Path(__file__).parent)
    return _DEFAULT


def set_application(paths: PackagePaths) -> None:
    """Say that this process runs as the package `paths` describes.

    Called by `tactus.config_parser.use_application`, which is where the package's files
    are put on tactus's search paths as well. An application says this about itself, at
    its own import; the only other way it happens is `set_application_from_environment`,
    for a process that started without the application's code in its command line.

    Args:
        paths (PackagePaths): The application, as the paths of its package.
    """
    global _active  # noqa: PLW0603
    _active = paths


def set_application_from_environment() -> PackagePaths:
    """Run this process as the application named by `TACTUS_APPLICATION`.

    A job needs this and a command line does not: `tactus run` is started by a user who
    has already imported the application they are running, whereas a job is a fresh
    interpreter running one of the containers tactus ships, which are the same whoever
    submitted them. Nothing is read out of the variable except a package name -- as it is
    imported -- and importing that package is how the application tells this process what
    it is, so a package that does not say so, saying only where its files are, leaves the
    job running as tactus, which is what it did before there was a choice.

    A container calls this where its run starts, before the config is read: an
    application's place on tactus's search paths is only a list, so what matters is that
    the import happens before anything of the application is looked for. The one thing
    that can not be moved this late is a default config path -- `tactus.config_parser`
    resolves it on import -- which is why an application sets `TACTUS_CONFIG_PATH` in its
    own package rather than here. A job never needs it: its config is named for it.

    Returns:
        PackagePaths: The application of this process, which is tactus's own when nothing
            is named or when tactus is.
    """
    name = os.environ.get(ENVVAR)
    # An import name has no dashes, so the replace is a no-op unless a caller described
    # its package by the name of the command rather than the name of the module.
    if name and name.replace("-", "_") != application().PACKAGE_NAME.replace("-", "_"):
        importlib.import_module(name.replace("-", "_"))
    return application()


def describe_run() -> str:
    """One phrase saying what this run is, for a log to start with.

    `my_app v1.2.0 (tactus v1.5.0)`, or `tactus v1.5.0` in a run that is tactus's own: the
    tactus version is only worth saying when a reader could wonder which one a job ran
    under, which is exactly the question a task's log on a compute node raises.

    Returns:
        str: The application of this process and its version, and tactus's underneath.
    """
    app = application()
    announced = f"{app.PACKAGE_NAME} v{app.VERSION}"
    if app.PACKAGE_NAME.replace("-", "_") == TACTUS:
        return announced
    return f"{announced} ({TACTUS} v{_package_version(TACTUS)})"
