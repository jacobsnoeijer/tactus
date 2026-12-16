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
  it answers that by importing the package it names: `set_application_from_environment`.
  The variable makes the claim, so it does not matter whether the package registered
  itself as an application or only as a source of files;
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

#: Every package this process has taken files from, by import name. Filled by
#: `tactus.config_parser._register` as `use_package` and `use_application` run.
_registered: dict[str, PackagePaths] = {}


def register_package_paths(paths: PackagePaths) -> None:
    """Remember that this process took the files of the package `paths` describes.

    `tactus.config_parser._register` calls it for every package that registers, an
    application or a plug-in. It is what lets `set_application_from_environment` claim a
    package under the paths it actually registered -- which may have been derived from a
    directory its own package knew about -- rather than under a guess made here.

    Args:
        paths (PackagePaths): The paths of the package, as it registered them.
    """
    _registered[_as_import_name(paths.PACKAGE_NAME)] = paths


def registered_package(name: str) -> Optional[PackagePaths]:
    """Look up a package this process took files from, by name.

    Args:
        name (str): The package, by import name or by the name of its command.

    Returns:
        Optional[PackagePaths]: The paths it registered, or None if it never did.
    """
    return _registered.get(_as_import_name(name))


def _as_import_name(name: str) -> str:
    """Spell `name` the way a package is imported, which is how it is stored.

    A distribution is often named with dashes where its module is named with underscores,
    and the two are used interchangeably by callers and by config; underscores are what
    the comparison is made on, both when storing and when looking up.

    Args:
        name (str): A package name, in either spelling.

    Returns:
        str: The same name with dashes replaced by underscores.
    """
    return name.replace("-", "_")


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
    submitted them. Nothing is read out of the variable except a package name, and the
    name is acted on by importing the package: its files join the run and the run becomes
    its. So the claim is the variable's, not the package's -- a package that says of
    itself only where its files are, registering with `use_package` rather than
    `use_application`, is still the application of a job that was told its name.

    A container calls this where its run starts, before the config is read: an
    application's place on tactus's search paths is only a list, so what matters is that
    the import happens before anything of the application is looked for -- its schema
    files, the config its command line would have defaulted to, the tasks a config names.
    A job is told its config anyway, but a run of `python -m tactus` with the variable
    set is not, and reads the application's default rather than tactus's.

    A name that no package answers to, or one that imports without registering any files,
    stops the job rather than running it as tactus: the tasks of the run are in the
    package that is missing, so continuing would only move the failure to somewhere less
    obvious.

    Returns:
        PackagePaths: The application of this process, which is tactus's own when nothing
            is named or when tactus is.

    Raises:
        ModuleNotFoundError: If no package on this interpreter answers to the name.
        RuntimeError: If the package does not register files with tactus at all, which is
            what a caller that is neither an application nor a plug-in does.
    """
    name = os.environ.get(ENVVAR)
    # An import name has no dashes, so the replace is a no-op unless a caller described
    # its package by the name of the command rather than the name of the module.
    if name and _as_import_name(name) != _as_import_name(application().PACKAGE_NAME):
        module_name = _as_import_name(name)
        try:
            importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            raise ModuleNotFoundError(
                f"{ENVVAR}={name}, but no package of that name is installed here"
            ) from error
        paths = registered_package(module_name)
        if paths is None:
            raise RuntimeError(
                f"{ENVVAR}={name}, but importing {module_name} registered no files with "
                "tactus: a package that is run as an application has to call "
                "tactus.config_parser.use_package or use_application from itself"
            )
        set_application(paths)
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
