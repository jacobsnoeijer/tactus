#!/usr/bin/env python3
"""The files a package built on tactus brings, and where they are.

This module knows nothing about config files, schemas or search paths: it only says
where the files of a package are, from its name. `tactus.config_parser` builds on it --
and it is deliberately separate, so that a package can be *described* before tactus's
config defaults are read: those are resolved while `config_parser` is imported, and a
package that has to say something before that happens can import this module first.
"""

import importlib.util
import os
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class PackagePaths:
    """The files of a package built on tactus, and where tactus looks for them.

    Tactus's own config files, and those of any application or plug-in built on it,
    are laid out the same way: a `data` directory in the package, a `config_files`
    directory inside that, with the config the package ships beside a
    `config_file_schemas` directory, and an `include` directory for host files. Only
    the package differs, so the layout is written down once here instead of in every
    package that follows it.

    Give the result to `tactus.config_parser.use_package` to have these files put
    where a run needs them.
    """

    #: Name of the package, as a run announces it and as a command line spells it.
    PACKAGE_NAME: str
    #: Version of the installed distribution.
    VERSION: str
    #: The package itself.
    PACKAGE_DIRECTORY: Path
    #: Bundled data: namelists, lookup tables, host files.
    DATA_DIRECTORY: Path
    #: The config files of the package.
    CONFIG_DIRECTORY: Path
    #: Host files an effective config may `include`.
    PACKAGE_INCLUDE_DIR: Path
    #: Schema files describing this package's part of the config space.
    SCHEMAS_DIRECTORY: Path
    #: The config the package ships with, when it ships one.
    PACKAGE_CONFIG_PATH: Path
    #: The config to run when the command line does not name one: what
    #: `<PACKAGE_NAME>_CONFIG_PATH` points at if it exists, this package's own config
    #: otherwise. Tactus's own is named by `TACTUS_CONFIG_PATH`, as it has always been.
    CONFIG_PATH: Path

    @classmethod
    def of(cls, package: str, package_directory: Optional[Path] = None) -> "PackagePaths":
        """Describe the layout of a package by its name.

        Args:
            package (str): Import name of a package built on tactus.
            package_directory (Path, optional): Where it is, for a caller that already
                knows -- and so does not have to be findable on disk.

        Returns:
            PackagePaths: The paths of that package, resolved wherever they exist. A
                package need not ship all of them: a plug-in usually brings schema
                files and nothing else, and `use_package` registers what is there.

        Raises:
            importlib.metadata.PackageNotFoundError: If the package is not installed.
            AttributeError: If the package has no location on disk, e.g. because it is
                a namespace package, which tactus can not describe by name.
        """
        if package_directory is None:
            package_directory = Path(importlib.util.find_spec(package).origin).parent
        package_directory = Path(package_directory)
        config_directory = package_directory / "data" / "config_files"
        packaged_config = _where_it_exists(config_directory / "config.toml")
        chosen = os.getenv(f"{package.upper().replace('-', '_')}_CONFIG_PATH", "")
        return cls(
            PACKAGE_NAME=package,
            VERSION=version(package),
            PACKAGE_DIRECTORY=package_directory,
            DATA_DIRECTORY=package_directory / "data",
            CONFIG_DIRECTORY=config_directory,
            PACKAGE_INCLUDE_DIR=config_directory / "include",
            SCHEMAS_DIRECTORY=config_directory / "config_file_schemas",
            PACKAGE_CONFIG_PATH=packaged_config,
            CONFIG_PATH=(
                Path(chosen).resolve()
                if chosen and Path(chosen).exists()
                else packaged_config
            ),
        )


def _where_it_exists(path: Path) -> Path:
    """Return `path` resolved, or as it is if there is nothing there to resolve."""
    return path.resolve() if path.is_file() else path
