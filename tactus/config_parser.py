#!/usr/bin/env python3
"""Registration and validation of options passed in the config file."""

import contextlib
import copy
import glob
import json
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional, Tuple

import fastjsonschema
import frozendict
import jsonref
import tomli
import tomlkit
import xmltodict
import yaml
from dicttoxml import dicttoxml as dtx
from fastjsonschema import JsonSchemaValueException
from json_schema_for_humans.generate import (
    GenerationConfiguration,
    generate_from_file_object,
)
from toml_formatter.formatter import FormattedToml

from .application import application, register_package_paths, set_application
from .aux_types import BaseMapping, QuasiConstant
from .datetime_utils import DatetimeConstants
from .formatters import duration_format_validator, duration_slice_format_validator
from .general_utils import recursive_unfreeze
from .logs import logger
from .os_utils import resolve_path_relative_to_package
from .package_paths import PackagePaths
from .toolbox import Platform

#: Tactus's own files, in the layout every package built on tactus uses. These are the
#: files of *this* package, so resolving them here, when the config machinery is loaded,
#: can not be too early: `TACTUS_CONFIG_PATH` is read at that moment, which is the one
#: thing a user of tactus as a library has to have set before importing it. Which package
#: a run belongs to is a different question and is answered later, by `application()`.
TACTUS_PATHS = PackagePaths.of("tactus", Path(__file__).parent)


class ConfigParserDefaults(QuasiConstant):
    """Defaults related to the parsing of config files.

    These are tactus's own files, found by the layout every package built on tactus
    uses: see `tactus.package_paths.PackagePaths`.
    """

    DATA_DIRECTORY = TACTUS_PATHS.DATA_DIRECTORY
    CONFIG_DIRECTORY = TACTUS_PATHS.CONFIG_DIRECTORY
    PACKAGE_INCLUDE_DIR = TACTUS_PATHS.PACKAGE_INCLUDE_DIR

    # Tactus's own config is part of the installation, so a missing one is a broken
    # install rather than a package that ships no default: say so here.
    PACKAGE_CONFIG_PATH = TACTUS_PATHS.PACKAGE_CONFIG_PATH.resolve(strict=True)
    # Define the default path to the config file
    CONFIG_PATH = TACTUS_PATHS.CONFIG_PATH

    SCHEMAS_DIRECTORY = TACTUS_PATHS.SCHEMAS_DIRECTORY
    MAIN_CONFIG_JSON_SCHEMA_PATH = SCHEMAS_DIRECTORY / "main_config_schema.json"
    MAIN_CONFIG_JSON_SCHEMA = json.loads(MAIN_CONFIG_JSON_SCHEMA_PATH.read_text())


def schema_directory(schema_file: str | Path, where: str = "--schema-file") -> str:
    """Return the schema directory `schema_file` stands for.

    A schema file is chosen by pointing at it, the way a config file is chosen,
    and it may also be pointed at a directory of schema files: either way, the
    directory is what the search path works with, because a schema is a set of
    files - the root plus its sections and fragments.

    Args:
        schema_file: Path to a schema file, or to a directory of schema files.
        where: How the path was supplied, used in the error message.

    Returns:
        str: The absolute directory holding the schema files.

    Raises:
        RuntimeError: If the path is relative, or does not exist.
    """
    path = Path(schema_file)
    if not path.is_absolute():
        raise RuntimeError(f"{where} is not an absolute path: {path}")
    directory = path if path.is_dir() else path.parent
    if not directory.is_dir():
        raise RuntimeError(f"{where} does not exist: {path}")
    return str(directory)


def use_schema_file(schema_file: str | Path, where: str = "--schema-file") -> str:
    """Put the schema files of `schema_file` at the front of the schema search path.

    The chosen schema wins wherever it provides something, and tactus keeps
    supplying the rest of the config space from its own schema directory.

    Args:
        schema_file: Path to a schema file, or to a directory of schema files.
        where: How the path was supplied, used in the error message.

    Returns:
        str: The directory added to the search path.
    """
    directory = schema_directory(schema_file, where=where)
    search_paths = ConfigPaths.SCHEMAS_SEARCHPATHS
    if directory in search_paths:
        search_paths.remove(directory)
    search_paths.insert(0, directory)
    return directory


def use_package(
    package: "str | PackagePaths", package_directory: Optional[Path] = None
) -> PackagePaths:
    """Make an installed package's own files part of this process, and return their paths.

    Two things a package built on tactus can bring, and both are searched before
    tactus's own copies of them: its data (namelists, lookup tables, host files), and
    the schema files that describe its part of the config space. The second is what
    decides how a config is validated, in this process and -- because tactus forwards
    the schema path it resolved -- in every job it submits.

    A plug-in calls this once, in its package, at import. A package that is an
    application -- the one a user's command line belongs to -- calls `use_application`,
    which does this and says so.

    Args:
        package: The package, by name or as the `PackagePaths` of it -- the second
            being for a caller that needed to know where its files are before it
            asked tactus to look there.
        package_directory (Path, optional): Where the package is, if it is named and
            the caller knows.

    Returns:
        PackagePaths: The paths of `package`, including the ones it does not have.
    """
    return _register(_paths_of(package, package_directory))


def use_application(
    package: "str | PackagePaths", package_directory: Optional[Path] = None
) -> PackagePaths:
    """Make a package's files part of this process, and run this process as that package.

    `use_package` first: an application's data and schema files are searched before
    tactus's copies. Then the part a plug-in has no use for, which is that everything
    answering "which run is this" starts answering it about this package -- the name in
    a log banner and on a command line, `--version`, the config a run reads when `-c` is
    missing, the directory a run writes logs to, the project whose files `tactus test`
    and `tactus show config` are looking at. Tactus ships one set of job containers, and
    it forwards this choice to the jobs it submits, so a task runs as the application
    that submitted it rather than as tactus.

    An application calls this once, in its package, at import: every way into a run goes
    through the package of the code it runs, the command line directly, and a job through
    the `TACTUS_APPLICATION` it was handed.

    Args:
        package: The package, by name or as the `PackagePaths` of it.
        package_directory (Path, optional): Where the package is, if it is named and
            the caller knows.

    Returns:
        PackagePaths: The paths of `package`, as `use_package` returns them.
    """
    paths = _register(_paths_of(package, package_directory))
    set_application(paths)
    return paths


def _paths_of(
    package: "str | PackagePaths", package_directory: Optional[Path] = None
) -> PackagePaths:
    """The paths of `package`, whether it was named or already described."""
    if isinstance(package, PackagePaths):
        return package
    return PackagePaths.of(package, package_directory)


def _register(paths: PackagePaths) -> PackagePaths:
    """Put the data and schema files at `paths` where a run looks for them."""
    register_package_paths(paths)
    data_directory = str(paths.DATA_DIRECTORY)
    searched = {str(path) for path in ConfigPaths.CONFIG_DATA_SEARCHPATHS}
    if paths.DATA_DIRECTORY.is_dir() and data_directory not in searched:
        ConfigPaths.CONFIG_DATA_SEARCHPATHS.insert(0, data_directory)
    if paths.SCHEMAS_DIRECTORY.is_dir():
        use_schema_file(paths.SCHEMAS_DIRECTORY)
    return paths


def job_schema_searchpath() -> str:
    """Return the schema search path in the form `TACTUS_SCHEMAS_DIR` takes.

    A submitted job validates the config it is handed, and it can only do that
    against the right schema: the directories chosen on the submitting side -
    including an application's own - are not necessarily what a fresh
    interpreter on a compute node would find. Forwarding the resolved path is what
    makes a config validate the same way in the job as it did at submission.
    """
    return ":".join(str(path) for path in ConfigPaths.SCHEMAS_SEARCHPATHS)


class ConfigPaths:
    """Support multiple path search."""

    _env_data_paths = os.getenv("TACTUS_CONFIG_DATA_DIR")
    CONFIG_DATA_SEARCHPATHS = (
        _env_data_paths.split(":") if _env_data_paths is not None else []
    )
    erroneous_paths = [
        path for path in CONFIG_DATA_SEARCHPATHS if not os.path.isabs(path)
    ]
    if len(erroneous_paths) > 0:
        raise RuntimeError(f"TACTUS_CONFIG_DATA_DIR is not absolute: {erroneous_paths}")
    CONFIG_DATA_SEARCHPATHS.append(ConfigParserDefaults.DATA_DIRECTORY)

    #: The chosen schema file, as an envvar: see `use_schema_file`.
    SCHEMA_FILE_ENVVAR = "TACTUS_SCHEMA_FILE"

    _env_schemas_paths = os.getenv("TACTUS_SCHEMAS_DIR")
    SCHEMAS_SEARCHPATHS = (
        _env_schemas_paths.split(":") if _env_schemas_paths is not None else []
    )
    erroneous_schema_paths = [
        path for path in SCHEMAS_SEARCHPATHS if not os.path.isabs(path)
    ]
    if len(erroneous_schema_paths) > 0:
        raise RuntimeError(
            f"TACTUS_SCHEMAS_DIR is not absolute: {erroneous_schema_paths}"
        )
    SCHEMAS_SEARCHPATHS.append(ConfigParserDefaults.SCHEMAS_DIRECTORY)

    _env_schema_file = os.getenv(SCHEMA_FILE_ENVVAR)
    if _env_schema_file is not None:
        for entry in reversed(_env_schema_file.split(":")):
            SCHEMAS_SEARCHPATHS.insert(
                0, schema_directory(entry, where=SCHEMA_FILE_ENVVAR)
            )

    # A directory is on a search path once. The same one arrives twice in a job that
    # forwards its submission-time path and is also given a chosen schema file, and a
    # directory counted twice has its fragments applied twice - which reads as a
    # fragment clashing with the keys it added itself.
    SCHEMAS_SEARCHPATHS[:] = list(dict.fromkeys(SCHEMAS_SEARCHPATHS))

    @staticmethod
    def print(config_file=None, host=None):
        """Prints the available config directories.

        Displays the main config search paths as defined by list_paths
        in addition to the actual search paths in the config file used.

        """

        def path_info(list_paths, dirmap=tuple({})):
            """Populates the a list of search paths with found directories.

            Args:
                list_paths (list): directories to search for
                dirmap (dict): Mapping between display name and actual path

            Returns:
                mapping (dict): Dict of search result

            Raises:
                RuntimeError: In case of multiple conflicting paths detected
            """
            mapping = {}
            for dir_ in list_paths:
                rdir = dirmap.get(dir_, dir_)
                mapping[dir_] = []
                pattern = f"**/{rdir}"

                for searchpath in ConfigPaths.CONFIG_DATA_SEARCHPATHS:
                    res = list(Path(searchpath).rglob(pattern))
                    if len(res) == 1:
                        mapping[dir_].append(str(res[0]))
                    if len(res) > 1:
                        logger.error("Multiple matches found for subpath: {}", searchpath)
                        logger.error("Results: {}", res)
                        raise RuntimeError

            return mapping

        dirmap = {
            "config_file_schemas": "config_files/config_file_schemas",
        }
        list_paths = [
            "config_files",
            "config_file_schemas",
            "namelist_generation_input",
            "input",
        ]
        list_config_paths = []
        raw_config = BasicConfig.from_file(config_file)
        for _key, _value in raw_config.get("include", {}).items():
            key = f"config_file_{_key}_section"
            value = _value.replace("@HOST@", host) if host is not None else _value
            dirmap[key] = value
            if key not in list_paths:
                list_config_paths.append(key)

        path_info_main = path_info(list_paths, dirmap)
        path_info_config = path_info(list_config_paths, dirmap)

        app = application()
        logger.info("{} paths for host={}", app.PACKAGE_NAME, host)
        # Both directories, because in a run of an application there are two
        # installations whose files are in play and "where is this file" has to be
        # answered against each: the application's, which is searched first, and
        # tactus's, which supplies whatever the application leaves out.
        logger.info(" Application directory: {}", app.PACKAGE_DIRECTORY)
        logger.info(" Tactus directory: {}", TACTUS_PATHS.PACKAGE_DIRECTORY)
        logger.info(
            " Searchpaths: {}", [str(x) for x in ConfigPaths.CONFIG_DATA_SEARCHPATHS]
        )
        logger.info(
            " Data paths in search order: {}", json.dumps(path_info_main, indent=4)
        )
        logger.info(
            " Config file include paths in search order: {}",
            json.dumps(path_info_config, indent=4),
        )

    @staticmethod
    def path_from_subpath(subpath, last=False) -> Path:
        """Interface to find full path given any subpath, by searching 'searchpaths'.

        Arguments:
            subpath (str): Subpath to search for
            last(boolan): Return last match

        Returns:
            (Path): Full path to target

        Raises:
            RuntimeRerror: Various errors
        """
        return_index = -1 if last else 0
        pattern = f"**/{subpath}"
        searchpaths = ConfigPaths.CONFIG_DATA_SEARCHPATHS.copy()
        for searchpath in searchpaths:
            results = list(Path(searchpath).rglob(pattern))
            if len(results) > 1 and not last:
                logger.warning("Multiple matches found for subpath: {}", subpath)
                logger.warning("Selecting the first result: {}", results[0])

            if len(results) == 0:
                continue

            return results[return_index]

        raise RuntimeError(f"Could not find {subpath}")


class ConfigFileValidationError(Exception):
    """Error to be raised when parsing the input config file fails."""


class ConflictingValidationSchemasError(Exception):
    """Error to be raised when more than one schema is defined for a config section."""


class BasicConfig(BaseMapping):
    """Base class for configs. Arbitrary entries allowed: no validation is performed."""

    def __init__(self, *args, _metadata=None, **kwargs):
        """Initialise an instance in a `dict`-like fashion."""
        super().__init__(*args, **kwargs)
        self.metadata = _metadata

    @classmethod
    def from_file(cls, path, **kwargs):
        """Retrieve configs from a file in miscellaneous formats.

        Args:
            path (typing.Union[pathlib.Path, str]): Path to the config file.
            **kwargs: Arguments passed to the class constructor.

        Returns:
            cls: Configs retrieved from the specified path.
        """
        path = Path(path).resolve()

        configs = _read_raw_config_file(path)
        return cls(configs, _metadata={"source_file_path": path}, **kwargs)

    def save_as(self, config_file):
        """Save config file.

        Args:
            config_file (str): Path to config file

        Raises:
            TypeError: when unknown filetype as config_file is given.
        """
        BasicConfig.save_dictionary_as(self.dict(), config_file)

    @staticmethod
    def save_dictionary_as(dictionary, config_file):
        """Save config file.

        Args:
            dictionary: dictionary to save
            config_file (str): Path to config file

        Raises:
            TypeError: when unknown filetype as config_file is given.
        """
        suffix = Path(config_file).suffix

        if suffix == ".toml":
            with open(config_file, mode="w", encoding="utf8") as fh:
                tomlkit.dump(dictionary, fh)
            formatted_toml = FormattedToml.from_file(path=config_file)
            with open(config_file, mode="w", encoding="utf8") as f:
                f.write(str(formatted_toml))
        elif suffix == ".xml":
            with open(config_file, mode="wb") as fh:
                fh.write(dtx(dictionary, attr_type=False))
        elif suffix in [".yml", ".yaml"]:
            with open(config_file, mode="wb") as fh:
                yaml.dump(dictionary, fh, encoding="utf-8", default_flow_style=False)
        elif suffix == ".json":
            json_object = json.dumps(dictionary, indent=4)
            with open(config_file, "w", encoding="utf-8") as fh:
                fh.write(json_object)
        else:
            raise TypeError(f"Unknown filetype: {config_file}")

    @BaseMapping.data.setter
    def data(self, new):
        """Set the underlying data stored by the instance."""

        def needs_cleaning(obj):
            if obj is None or isinstance(obj, list):
                return True
            if isinstance(obj, dict):
                for v in obj.values():
                    if needs_cleaning(v):
                        return True
            return False

        def remove_none(obj):
            return {
                k: remove_none(v) if isinstance(v, dict) else v
                for k, v in obj.items()
                if v is not None
            }

        def lists_to_tuples(obj):
            return {
                k: (
                    lists_to_tuples(v)
                    if isinstance(v, dict)
                    else (tuple(v) if isinstance(v, list) else v)
                )
                for k, v in obj.items()
            }

        if needs_cleaning(new):
            new = remove_none(new)
            new = lists_to_tuples(new)

        BaseMapping.data.fset(self, new)

    @property
    def metadata(self):
        """Get the metadata associated with the instance."""
        return getattr(self, "_metadata", {})

    @metadata.setter
    def metadata(self, new):
        """Set the metadata associated with the instance."""
        if new is not None:
            self._metadata = recursive_unfreeze(new)

    def get(self, item, default=None):
        """Get dictionary stored at key as a BasicConfig.

        Args:
            item (str): Key to retrieve (can be nested, e.g. "general.times")
            default: Value to return if key is not found

        Returns:
            BasicConfig: data stored at key as a BasicConfig, or default if key not found
        """
        try:
            result = self[item]
        except KeyError:
            return default

        if type(result) is frozendict.frozendict:
            return BasicConfig(result)
        return result

    def get_as_dict(self, item, default=None):
        """Get dictionary stored at key as a dict.

        Args:
            item (str): Key to retrieve (can be nested, e.g. "general.times")
            default: Value to return if key is not found

        Returns:
            dict: data stored at key as a dict, or default if key ot found
        """
        try:
            result = self[item]
        except KeyError:
            return default

        return recursive_unfreeze(result)


def _resolve_all_of(node):
    """Return schema `node` with every `allOf` folded into one description.

    A section an application fragments is composed as `allOf` over the section's own
    schema and the fragments, which is how a fragment's default comes to be applied:
    the first layer that states one wins, and the fragments are read first. To a
    validator the layering and the folded node say the same thing, but not to a
    documentation generator: it writes a heading per layer, so a fragmented section
    would be documented twice, give two different defaults for one key, and lose the
    anchor the rest of the documentation links to.

    Folding follows the order the layers are read in: `properties` are merged key by
    key, with a later layer -- a more preferred fragment -- winning, which is how a
    fragment re-defaults a key of the section. `required` combines as a union, since
    every layer of an `allOf` has to hold. Any other keyword is what the section
    itself says, or what its base layer says, and a layer below cannot outvote it: a
    fragment's own `description` describes the fragment, not the section.

    Args:
        node: A schema node, as stored in a `JsonSchema`.

    Returns:
        The node with every `allOf` resolved, leaving the input untouched.
    """
    if isinstance(node, list):
        return [_resolve_all_of(item) for item in node]
    if not isinstance(node, dict):
        return node
    folded = {
        key: _resolve_all_of(value) for key, value in node.items() if key != "allOf"
    }
    for layer in reversed(node.get("allOf", [])):
        for key, value in _resolve_all_of(layer).items():
            if key == "properties":
                properties = folded.setdefault("properties", {})
                for name, entry in value.items():
                    properties[name] = {**properties.get(name, {}), **entry}
            elif key == "required":
                folded["required"] = sorted(set(folded.get("required", [])) | set(value))
            else:
                folded.setdefault(key, value)
    return folded


class JsonSchema(BaseMapping):
    """Class to use for JSON schemas. Provides a `validate` method to validate data."""

    def __init__(self, *args, **kwargs):
        """Initialise instance."""
        super().__init__(*args, **kwargs)
        new_data = jsonref.replace_refs(self.data)

        # deepcopy to get rid of the jsonref.JsonRef when storing to data
        new_data = copy.deepcopy(new_data)
        BaseMapping.data.fset(self, new_data)

    @property
    def _validation_function(self):
        return _get_json_validation_function(self)

    def validate(self, data):
        """Return a copy of `data` validated against the stored JSON schema."""
        return self._validation_function(data)

    def get_markdown_doc(self):
        """Return human-readable doc for the schema in markdown format.

        The `allOf` of a composed section is resolved before it is rendered: the
        documentation generator writes a heading per branch of an `allOf`, which would
        document a fragmented section twice over and contradict itself about the
        default of every key both layers describe - and drop the anchor the rest of
        the documentation links to. See `_resolve_all_of`.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(Path(tmpdir) / "schema.json", "w") as schema_file:
                data_copy = _resolve_all_of(self.dict())
                schema_file.write(json.dumps(data_copy))

            with (
                open(Path(tmpdir) / "schema_doc.md", "w") as doc_file,
                contextlib.redirect_stdout(None),
            ):
                generate_from_file_object(
                    schema_file=schema_file,
                    result_file=doc_file,
                    config=GenerationConfiguration(
                        template_name="md",
                        show_toc=False,
                        template_md_options={
                            "show_heading_numbers": False,
                            "properties_table_columns": [
                                "Property",
                                "Pattern",
                                "Type",
                                "Definition",
                                "Title/Description",
                            ],
                            "badge_as_image": True,
                        },
                        with_footer=False,
                    ),
                )

            with open(Path(tmpdir) / "schema_doc.md", "r") as doc_file:
                schema_doc = doc_file.read()

        return schema_doc


class ParsedConfig(BasicConfig):
    """Object that holds parsed configs validated against a `json_schema`."""

    def __new__(cls, *_, **__):
        """Override `__new__` to prevent mocked calls from being used.

        Not having this, cases the unittests running after
        tests/unit/test_experiment.py::TestCaseSetup to fail as reported in
        https://github.com/pytest-dev/pytest/discussions/8009
        """
        return super(ParsedConfig, cls).__new__(cls)

    def __init__(
        self,
        *args,
        json_schema,
        include_dir=ConfigParserDefaults.CONFIG_DIRECTORY,
        host=None,
        **kwargs,
    ):
        """Initialise an instance with an arbitrary number of entries & validate them."""
        self.include_dir = include_dir
        self.json_schema = json_schema
        self.host = host
        super().__init__(*args, **kwargs)

    @BasicConfig.data.setter
    def data(self, new):
        """Set the underlying data stored by the instance.

        Skip the validation if the class is instantiated with an empty schema.

        """
        validate_json_schema = len(self.json_schema) > 0

        new, json_schema = _expand_config_include_section(
            raw_config=new,
            json_schema=self.json_schema,
            config_include_search_dir=self.include_dir,
            host=self.host,
        )
        ParsedConfig.json_schema.fset(self, json_schema, _validate_data=False)

        # Make sure all sections defined in the schema are also present in the new config
        sections_that_should_not_be_defaulted = [
            "include",
            *new,
            *json_schema.get("required", []),
        ]
        for property_name, property_schema in json_schema.get("properties", {}).items():
            if property_name in sections_that_should_not_be_defaulted:
                continue
            if property_schema.get("type", "") == "object":
                new[property_name] = {}

        if validate_json_schema:
            new = self.json_schema.validate(new)
        BasicConfig.data.fset(self, new)

    @property
    def include_dir(self):
        """Return the search dir used sections in the raw config's `include` section."""
        return self._include_dir

    @include_dir.setter
    def include_dir(self, new):
        """Set the search dir for `include` config sections."""
        self._include_dir = Path(new)

    @property
    def json_schema(self):
        """Return the instance's JSON schema."""
        return self._json_schema

    @json_schema.setter
    def json_schema(self, new, _validate_data=True):
        self._json_schema = JsonSchema(new)
        if _validate_data and self.data is not None:
            self.data = self.data

    @classmethod
    def from_file(cls, path, include_dir=None, **kwargs):
        """Do as in `BasicConfig`. If `None`, `include_dir` will become `path.parent`."""
        if include_dir is None:
            include_dir = Path(path).parent
        return super().from_file(path=path, include_dir=include_dir, **kwargs)

    def __repr__(self):
        rtn = super().__repr__().strip(")")
        rtn += f", json_schema={self.json_schema.dumps(style='json')})"
        return rtn

    def expand_macros(self, expand_all=False, protect_time=False):
        """Expand macros in config recursively.

        Args:
            expand_all (boolean): Flag to expand all macros
            protect_time (boolean): Flag to control expansion of time variables

        Returns:
            config (ParsedConfig): Parsed configuration. A config without a `[macros]`
                section simply contributes no macros of its own to the expansion.
        """
        protect_keys = ["basetime", "validtime"]
        config = self.dict()
        if protect_time:
            times = config.get("general", {}).get("times", {})
            time_keys = {key: times.pop(key) for key in protect_keys if key in times}

        if "macros" in config:
            # A config with no `[macros]` section has nothing to expand, and which
            # sections a config has is decided by the schema file it validates
            # against: this is the code that generates jobs for every application.
            macros = config["macros"]
            if "case" in macros and not expand_all:
                macros["select"] = {"case": self["macros.case"]}
            config["macros"] = macros

        macro_platform = Platform(BasicConfig(config))
        config = macro_platform.resolve_macros(self.dict())
        config = self.copy(update=config)
        if protect_time:
            updates = {
                key: value for key, value in time_keys.items() if value is not None
            }
            config = config.copy(update=updates)

        return config


def _read_raw_config_file(config_path: Path):
    """Read raw configs from files in miscellaneous formats.

    Args:
        config_path (Path): Path to the config file.

    Returns:
        dict: Configs read from the specified path.

    Raises:
        NotImplementedError: If the config file format is not supported.
    """
    config_path = resolve_path_relative_to_package(config_path)

    logger.debug("Reading configs from file <{}>", config_path)

    with open(config_path, "rb") as config_file:
        if config_path.suffix == ".toml":
            return tomli.load(config_file)

        if config_path.suffix in [".yaml", ".yml"]:
            return yaml.safe_load(config_file)

        if config_path.suffix == ".json":
            return json.load(config_file)

        if config_path.suffix == ".xml":
            return xmltodict.parse(config_file.read())

    raise NotImplementedError(f'Unsupported config file format "{config_path.suffix}"')


def _get_config_include_definitions(raw_config):
    config_includes = raw_config.get("include", {}).copy()
    overlapping_sections = [key for key in config_includes if key in raw_config]
    if overlapping_sections:
        msg = f"`[include]` section(s) [{', '.join(overlapping_sections)}] "
        msg += "already present in parent config."
        raise ValueError(msg)
    return config_includes


#: The schema file that describes the root of a config, by name. It is excluded
#: from the section search below: it *is* the schema that the sections are added
#: to (see `ConfigParserDefaults.MAIN_CONFIG_JSON_SCHEMA_PATH`).
MAIN_SCHEMA_FILENAME = "main_config_schema.json"

#: Files that describe something other than a config section.
NON_SECTION_SCHEMA_FILES = (MAIN_SCHEMA_FILENAME, "default_config_schema.json")

#: `<section>_section_schema.json`: the schema that owns a config section.
_SECTION_SCHEMA_RE = re.compile(r"^(?P<section>.+)_section_schema\.json$")

#: `<section>+<name>_section_schema.json`: a schema that *adds keys* to the
#: section another directory owns, and may set the default of a key it adds to
#: none of, without taking ownership of it.
_FRAGMENT_SCHEMA_RE = re.compile(
    r"^(?P<section>[^+]+)\+(?P<name>.+)_section_schema\.json$"
)


#: Keywords a fragment may redefine on a key it does not own: what the value
#: defaults to, and how tactus says it to a human. JSON Schema calls these the
#: annotation keywords, and the name is the rule -- none of them decides whether a
#: config is valid, so an application cannot break what the section's owner, and
#: the code that reads the key, rely on. `type`, `enum` and `format` are the
#: assertions, and a fragment that changes one of those is a fork of the section.
_FRAGMENT_ANNOTATIONS = frozenset({"default", "description", "title"})


def _read_schema_file(path: Path) -> dict:
    """Return the contents of schema file `path`, read on every call.

    Schema files are deliberately not cached: an application under development
    edits them in place, and a test that rewrites a file must see the new content.
    """
    return json.loads(Path(path).read_text())


def main_config_schema_path(schemas_paths: Optional[List] = None) -> Path:
    """Return the schema file that describes the root of a config.

    Sections are resolved from a search path of schema directories (see
    `_get_all_json_schemas`), and so is the root: the first directory that
    provides `main_config_schema.json` wins, the packaged one being the last
    directory of that path. This is how an application takes ownership of the
    config space it is validated against: keys that tactus requires of its own
    users, like `[general] times`, are not required of an application whose root
    schema does not mention them.

    Args:
        schemas_paths: Schema directories to search, most preferred first.
            Defaults to ``ConfigPaths.SCHEMAS_SEARCHPATHS``.

    Returns:
        pathlib.Path: The root schema file in effect.
    """
    if schemas_paths is None:
        schemas_paths = ConfigPaths.SCHEMAS_SEARCHPATHS
    for schemas_path in schemas_paths:
        candidate = Path(schemas_path) / MAIN_SCHEMA_FILENAME
        if candidate.is_file():
            return candidate
    return ConfigParserDefaults.MAIN_CONFIG_JSON_SCHEMA_PATH


def get_main_json_schema(schemas_paths: Optional[List] = None) -> dict:
    """Return the root validation schema in effect, as a fresh dict.

    Use this instead of `ConfigParserDefaults.MAIN_CONFIG_JSON_SCHEMA` where the
    schema should follow the application that is installed: the constant is the
    packaged schema of tactus itself, which stays the fallback.

    Raises:
        ConflictingValidationSchemasError: If the search path has a fragment of a
            section no schema describes, see `check_schema_fragments`.
    """
    if schemas_paths is None:
        schemas_paths = ConfigPaths.SCHEMAS_SEARCHPATHS
    json_schema = _read_schema_file(main_config_schema_path(schemas_paths))
    check_schema_fragments(json_schema, schemas_paths)
    return json_schema


def check_schema_fragments(json_schema: dict, schemas_paths: List) -> None:
    """Raise if the search path holds a fragment of a section nothing describes.

    A fragment is named after the section it adds keys to, so a typo in that name
    would drop the fragment silently, which reads much later as "this option does
    not exist". Judging that needs the root schema and the whole path at the same
    time, and the only place that has both is where tactus resolves the root for
    itself. A document handed in by a caller is not that: `tactus test`, a
    modifications file, a validation of one section, and the intermediate document
    the `[include]` machinery works with all describe fewer sections than the config
    space has, and none of them is a mistake in somebody's schema file.

    Args:
        json_schema: The root schema document.
        schemas_paths: Ordered schema directories, most preferred first.

    Raises:
        ConflictingValidationSchemasError: If a fragment names an unknown section.
    """
    described = set(json_schema.get("properties", {}))
    for schemas_path in schemas_paths:
        for fragment in sorted(Path(schemas_path).glob("*+*_section_schema.json")):
            match = _FRAGMENT_SCHEMA_RE.match(fragment.name)
            if match is None:
                continue
            section_name = match["section"]
            if section_name in described or _base_schema_file(
                section_name, schemas_paths
            ):
                continue
            raise _orphaned_fragment_error(section_name, fragment)


def _base_schema_file(section_name: str, schemas_paths: List) -> Optional[Path]:
    """Return the schema file that owns `section_name`, or None if none does.

    The first directory of the search path that provides
    `<section>_section_schema.json` owns the section.
    """
    for schemas_path in schemas_paths:
        candidate = Path(schemas_path) / f"{section_name}_section_schema.json"
        if candidate.is_file():
            return candidate
    return None


def _section_names_in_path(schemas_paths: List) -> List[str]:
    """Return every section named by a schema file in the path, most preferred first.

    A file named `<section>_section_schema.json` describes a section, and a
    fragment (`<section>+<name>_section_schema.json`) adds keys to one, so the
    presence of the file is all the opt-in a section needs.
    """
    section_names: List[str] = []
    for schemas_path in schemas_paths:
        for filename in sorted(glob.glob(f"{schemas_path}/*.json")):
            basename = os.path.basename(filename)
            if basename in NON_SECTION_SCHEMA_FILES or _FRAGMENT_SCHEMA_RE.match(
                basename
            ):
                continue
            match = _SECTION_SCHEMA_RE.match(basename)
            if match and match["section"] not in section_names:
                section_names.append(match["section"])
    return section_names


def _orphaned_fragment_error(section_name: str, fragment_path: Path) -> Exception:
    """Return the error for a fragment that adds keys to an unknown section."""
    return ConflictingValidationSchemasError(
        f"Schema fragment {fragment_path.name} adds keys to section "
        f"[{section_name}], but nothing in the schema search path describes that "
        f"section. Provide {section_name}_section_schema.json, or fix the name "
        "of the fragment."
    )


def _fragment_files(section_name: str, schemas_paths: List) -> List[Path]:
    """Return the fragment files that add keys to `section_name`, preferred first."""
    fragments: List[Path] = []
    for schemas_path in schemas_paths:
        pattern = f"{section_name}+*_section_schema.json"
        fragments.extend(sorted(Path(schemas_path).glob(pattern)))
    return fragments


def _ref_of(entry) -> Optional[Path]:
    """Return the file a schema entry points at, or None if it points at nothing."""
    ref = entry.get("$ref") if isinstance(entry, dict) else None
    if isinstance(ref, str) and ref.startswith("file:"):
        return Path(ref[len("file:") :])
    return None


def _redefinition_error(
    section_name: str,
    fragment_path: Path,
    base_path: Optional[Path],
    clash: List[str],
    more_than_annotations: List[str],
    clashing_with_fragments: bool,
) -> Exception:
    """Return the error for a fragment that redefines a key somebody else owns.

    Args:
        section_name: The section the fragment belongs to.
        fragment_path: The file that asked for the key.
        base_path: The file that owns the section, if a file does.
        clash: Keys that were already defined.
        more_than_annotations: Clashing keys the fragment describes with something
            besides a default and a description, which is what it may override.
        clashing_with_fragments: Whether a key of the clash came from another
            fragment rather than from the section itself.
    """
    if clashing_with_fragments:
        defined_by = "another schema fragment"
    elif base_path:
        defined_by = base_path.name
    else:
        defined_by = "the root schema"
    message = (
        f"Schema fragment {fragment_path.name} redefines {clash} of config section "
        f"[{section_name}], which {defined_by} already defines."
    )
    if more_than_annotations:
        # The narrow case worth spelling out: re-describing a default is allowed, and
        # a rejected fragment usually differs from an allowed one by one keyword.
        message += (
            f" {sorted(set(more_than_annotations))} is described with something that "
            "decides validity: a fragment may take over only what a key defaults to "
            "and how it is described, so leave `type`, `enum` and the rest to the "
            f"file that owns the section. Provide your own "
            f"{section_name}_section_schema.json to change those."
        )
    else:
        message += (
            " Add a key of your own, or provide your own "
            f"{section_name}_section_schema.json instead of a fragment. To change "
            "only what an existing key defaults to, or how it is described, define "
            "those and nothing else."
        )
    return ConflictingValidationSchemasError(message)


def _fragment_refs(entries: List) -> List[Path]:
    """Return the fragment files an already composed section entry refers to.

    Composing happens once per schema document, but a copied config is validated
    again with the schema the first pass produced, so the second pass has to
    recognise its own work.
    """
    refs = []
    for entry in entries:
        path = _ref_of(entry)
        if path is not None and _FRAGMENT_SCHEMA_RE.match(path.name):
            refs.append(path)
    return refs


def _only_annotations(entry) -> bool:
    """Whether a fragment's description of an existing key says only annotations.

    This is what a fragment may say about a key it does not own: what it defaults
    to, and how the key is described. An application's installation genuinely
    differs about both -- where its binaries are, which data files it ships, and
    what those paths are called in its own terms -- while the assertions of a key
    are what the code that reads it and the section that owns it agree on.

    A fragment's *own* top-level `description` is deliberately not an override: it
    says what the fragment is for, and every fragment of a section would otherwise
    outvote the section's own description of itself.
    """
    return isinstance(entry, dict) and entry and set(entry) <= _FRAGMENT_ANNOTATIONS


def _check_additive(
    section_name: str,
    fragment_path: Path,
    base_path: Optional[Path],
    base_keys: set,
    added_keys: set,
) -> None:
    """Check that a fragment only adds keys and re-defaults, and raise if it does not.

    Args:
        section_name: The section the fragment belongs to.
        fragment_path: The fragment file to check.
        base_path: The file that owns the section, if a file does.
        base_keys: Keys the section itself already defines.
        added_keys: Keys earlier fragments already added.

    Raises:
        ConflictingValidationSchemasError: If the fragment redefines a property
            that an earlier fragment added, or a property of the section with
            anything besides its default.
    """
    properties = _read_schema_file(fragment_path).get("properties", {})
    overrides = {
        key
        for key, entry in properties.items()
        if key in base_keys and _only_annotations(entry)
    }
    clash = sorted(set(properties) & (added_keys | set(base_keys) - overrides))
    if clash:
        rejected = [
            key
            for key in clash
            if key in base_keys and not _only_annotations(properties[key])
        ]
        raise _redefinition_error(
            section_name,
            fragment_path,
            base_path,
            clash,
            rejected,
            bool(set(clash) & added_keys),
        )
    return overrides


def _document_at_pointer(document: dict, pointer: str) -> Optional[dict]:
    """Return the node a local JSON pointer (`#/definitions/general`) selects.

    Returns None when the pointer does not resolve: a root schema is free to
    point anywhere, and a fragment of something that is not there is reported by
    the caller as a conflict rather than by raising here.
    """
    if not pointer.startswith("#"):
        return None
    node = document
    for raw_segment in pointer.lstrip("#").split("/")[1:]:
        segment = raw_segment.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or segment not in node:
            return None
        node = node[segment]
    return node if isinstance(node, dict) else None


def _merge_fragments(
    json_schema: dict,
    section_name: str,
    base_entry: dict,
    base_path: Optional[Path],
    fragments: List[Path],
) -> dict:
    """Return the schema entry of `section_name` with its fragments merged in.

    Either shape is an `allOf`, and in both the fragments are the layers in front: a
    `default` is applied by the first layer that states one, so an application that
    fragments a section has to be the one to state it. The root's own description of a
    section is a layer too, and behind them all -- left at the top of the node, its
    defaults would be applied before any fragment had a say.

    Two shapes, depending on where the base comes from:

    - A base that is a file of its own is layered under a reference to that file, so
      the schema keeps pointing at the files that produced it. The composed entry
      deliberately carries no `type`: a section no config declares stays absent rather
      than appearing as an empty one (see the defaulting in `ParsedConfig.data`).
    - A base that a root schema describes in its own `definitions` is layered under
      that description, as there is no file to refer to.

    Either way the merge is additive, which is what makes an application's schema files
    safe to layer on top of tactus's own: a key that already exists is an error rather
    than a silent shadow. All a fragment may say about a key it does not own is what it
    defaults to and how it reads -- see `_only_annotations`.

    Args:
        json_schema: The schema document the section belongs to.
        section_name: Name of the config section being described.
        base_entry: Schema entry of the section as resolved without fragments (a
            `$ref` to its base file, or the section as a root schema describes it).
        base_path: The base schema file of the section, if a file provides it.
        fragments: Fragment files, most preferred first.

    Raises:
        ConflictingValidationSchemasError: If a fragment adds a property that the
            base, or another fragment, already defines.
    """
    if not fragments:
        return base_entry

    if base_path is None:
        # The base is a section a root schema describes itself, so there is no
        # file to merge into: compose around it instead. Merging into the node
        # would make the second pass over a schema - a copied config is validated
        # again - read as the fragment redefining its own keys.
        composed = base_entry.get("allOf") or [base_entry]
        applied = _fragment_refs(composed)
        pending = [fragment for fragment in fragments if fragment not in applied]
        if not pending:
            return base_entry
        # The section as the root describes it, with nothing read into it: a pointer
        # to its own `definitions` before the schema was inlined, the node itself
        # after, because inlining leaves a fragment's entry indistinguishable.
        ref = base_entry.get("$ref")
        base_node = (
            _document_at_pointer(json_schema, ref) if isinstance(ref, str) else base_entry
        )
        base_node = base_node or base_entry
        layers = [
            *_apply_fragments(
                section_name,
                fragments,
                base_path,
                set(base_node.get("properties", {})),
                applied,
            ),
            # The base, wherever it stands in what a previous pass composed: an
            # already composed entry has its fragments in front of it.
            *(
                entry
                for entry in composed
                if entry is base_entry or _ref_of(entry) not in applied
            ),
        ]
        # The root's own description of the section becomes a layer of its own. Were it
        # left at the top of the node, its defaults would be applied before any
        # fragment had a say, and nothing could re-default them. Only the `type` stays
        # at the top: whether a section a config leaves out appears as an empty one is
        # decided there, and adding a fragment must not change that.
        merged: dict = {"allOf": layers}
        if base_node.get("type"):
            merged["type"] = base_node["type"]
        json_schema["properties"][section_name] = merged
        return merged

    base_schema = _read_schema_file(base_path)
    merged = {
        "allOf": [
            *_apply_fragments(
                section_name,
                fragments,
                base_path,
                set(base_schema.get("properties", {})),
            ),
            base_entry,
        ]
    }
    description = base_schema.get("description")
    if description:
        merged["description"] = description
    return merged


def _apply_fragments(
    section_name: str,
    fragments: List[Path],
    base_path: Optional[Path],
    base_keys: set,
    applied: Optional[List[Path]] = None,
) -> List[dict]:
    """Return the entries of a section's fragments, checked and most preferred first.

    The order is not cosmetic: a `default` is applied by the first schema that states
    one, so a fragment has to be read before the section it fragments to have its
    default win. A fragment a previous pass already applied is not checked again --
    it would clash with itself -- but it does contribute its keys, so a later
    fragment cannot redefine them, and one a previous pass applied from a directory
    no longer in the path is kept rather than dropped.

    Args:
        section_name: The section being composed.
        fragments: Fragment files to apply, most preferred first.
        base_path: The file that owns the section, if a file does.
        base_keys: Keys the section itself defines.
        applied: Fragment files a previous pass already added.

    Returns:
        list: One `{"$ref": "file:..."}` entry per fragment, in the order to read them.

    Raises:
        ConflictingValidationSchemasError: If a fragment redefines a key it may not.
    """
    applied = applied or []
    order = [*fragments, *[f for f in applied if f not in fragments]]
    entries: List[dict] = []
    added_keys: set = set()
    for fragment_path in order:
        properties = _read_schema_file(fragment_path).get("properties", {})
        if fragment_path not in applied:
            _check_additive(section_name, fragment_path, base_path, base_keys, added_keys)
        added_keys |= set(properties)
        entries.append({"$ref": f"file:{fragment_path}"})
    return entries


def _resolve_section_schema(
    section_name: str,
    schemas_paths: List,
    json_schema: dict,
    warn_missing: bool = False,
) -> dict:
    """Return the schema entry of one section, with fragments merged in.

    The first directory in `schemas_paths` that provides
    `<section>_section_schema.json` owns the section; fragment files
    (`<section>+<name>_section_schema.json`) from any directory add keys to it.
    A section that no directory describes falls back to the permissive default
    schema of the last directory (which is tactus's own).

    Args:
        section_name: Name of the config section.
        schemas_paths: Ordered schema directories, most preferred first.
        json_schema: The schema the section belongs to; its inlined description
            of the section is used as the base when no file provides one.
        warn_missing: Whether to log about a section that has no schema file.

    Returns:
        dict: The (possibly composed) schema entry for the section.
    """
    base_path = _base_schema_file(section_name, schemas_paths)

    inline = json_schema.get("properties", {}).get(section_name)
    fragments = _fragment_files(section_name, schemas_paths)
    if base_path is None and inline is None:
        if warn_missing:
            logger.warning(
                'No validation schema for config section "{}". Using default.',
                section_name,
            )
        # default_section_schema.json lives in the tactus schemas dir
        # (assumed to be last in list)
        base_path = Path(schemas_paths[-1]) / "default_section_schema.json"

    base_entry = {"$ref": f"file:{base_path}"} if base_path else copy.deepcopy(inline)
    return _merge_fragments(json_schema, section_name, base_entry, base_path, fragments)


def _compose_root_sections(json_schema: dict, schemas_paths: List) -> dict:
    """Apply the search path's fragments to the sections of a root schema.

    A root schema describes some sections itself, in its own `definitions`
    (`general` and `suite_control` in tactus's schema): those have no file to add
    keys to, so a fragment of one is merged into the node the root holds. This is
    what lets an application add a key to a section it does not own, and it has to
    happen wherever the root is known: a config that uses `[include]` is composed
    section by section, and the root itself never sees the search path.

    Args:
        json_schema: The root schema document.
        schemas_paths: Ordered schema directories, most preferred first.

    Returns:
        dict: The root schema, with fragments applied.
    """
    described = set(json_schema.get("properties", {}))
    for schemas_path in schemas_paths:
        for fragment in sorted(Path(schemas_path).glob("*+*_section_schema.json")):
            match = _FRAGMENT_SCHEMA_RE.match(fragment.name)
            if match is None:
                continue
            section_name = match["section"]
            if section_name not in described:
                # A file owns this section: `_get_all_json_schemas` composes it
                # together with its fragments.
                continue
            entry = json_schema["properties"][section_name]
            json_schema["properties"][section_name] = _merge_fragments(
                json_schema,
                section_name,
                entry,
                _base_schema_file(section_name, schemas_paths),
                _fragment_files(section_name, schemas_paths),
            )
    return json_schema


def _get_all_json_schemas(json_schema, schemas_paths, skip=()):
    """Load and add all json schema files from a list of schema directories.

    Directories are searched in order; the first directory that defines a schema for a
    given section name wins (higher-priority paths should be placed at the front of the
    list). A directory that only wants to add keys to a section another directory owns
    ships a fragment, `<section>+<name>_section_schema.json`.

    Args:
        json_schema (dict): Input json schema
        schemas_paths (list): Ordered list of paths to search for json schema files
        skip (iterable): Section names to leave alone, because the caller resolves
            those itself. An application that ships a file for such a section is not
            consulted for it.

    Returns:
        json_schema (dict): Updated json dict

    """
    schemas_paths = list(schemas_paths)
    # A root schema of an application's own only has to name the sections it
    # cares about: everything the search path provides is added here.
    json_schema.setdefault("properties", {})
    section_names = _section_names_in_path(schemas_paths)

    for section_name in section_names:
        if section_name in skip:
            continue
        json_schema["properties"].update({
            section_name: _resolve_section_schema(
                section_name, schemas_paths, json_schema
            )
        })

    return json_schema


def schema_provenance(schemas_paths: Optional[List] = None) -> dict:
    """Return the schema files that describe each config section.

    Answers "where did this key come from?", which is not obvious from a config:
    sections are resolved from a search path, and a fragment adds keys to a
    section another directory owns. The root schema is not part of the result; see
    `main_config_schema_path` for that.

    Args:
        schemas_paths: Schema directories, most preferred first. Defaults to
            ``ConfigPaths.SCHEMAS_SEARCHPATHS``.

    Returns:
        dict: Section name to a list of schema files: the one that owns the
            section - its own file, or the root schema, for the sections a root
            describes in its own `definitions` - followed by the fragments that
            add keys to it.
    """
    if schemas_paths is None:
        schemas_paths = ConfigPaths.SCHEMAS_SEARCHPATHS
    root_path = main_config_schema_path(schemas_paths)
    root = _read_schema_file(root_path)
    # A root schema's own sections come first; a file in the search path describing
    # the same section wins, which is how tactus has always composed its schema.
    provenance = {section: [root_path] for section in root.get("properties", {})}
    for section_name in _section_names_in_path(schemas_paths):
        provenance[section_name] = [
            _base_schema_file(section_name, schemas_paths) or root_path
        ]
    for section_name, files in provenance.items():
        files.extend(_fragment_files(section_name, schemas_paths))
    return provenance


def _expand_config_include_section(
    raw_config: dict,
    json_schema: JsonSchema,
    config_include_search_dir=ConfigParserDefaults.CONFIG_DIRECTORY,
    schemas_path: Optional[List[Path] | Path] = None,
    _parent_sections: Tuple = (),
    host: Optional[str] = None,
) -> Tuple[dict, JsonSchema]:
    """Merge config includes and return new config & corresponding validation schema.

    Args:
        raw_config (dict): The raw configuration dictionary to process, potentially
            containing include directives.
        json_schema (JsonSchema): The JSON schema associated with ``raw_config``.
        config_include_search_dir: Directory in which to search for included config
            files. Defaults to ``ConfigParserDefaults.CONFIG_DIRECTORY``.
        schemas_path (Path | list[Path] | None): A single Path, a list of Paths, or
            None.  When None, defaults to ``ConfigPaths.SCHEMAS_SEARCHPATHS``
            (evaluated at call time so that callers can insert extra directories into
            that list before invoking this function). When a list is supplied,
            directories are searched in order and the first directory that contains a
            matching schema file wins.
        _parent_sections (tuple): Tuple of ancestor section names used internally to
            track nesting during recursive expansion. Should not be set by callers.
        host (str | None): Optional host identifier passed down during recursive
            expansion. Defaults to None.

    Returns:
        tuple[dict, JsonSchema]: A 2-tuple of ``(merged_config, merged_schema)`` where
            ``merged_config`` is the fully expanded configuration dictionary and
            ``merged_schema`` is the corresponding merged JSON schema.

    Raises:
        RunTimeError: If include path requires a host to be set, and no host
            input argument is provided.
        ConflictingValidationSchemasError: If a json schema for an include section
            is found the parent json schema. Such schema must be added to a
            separate file.
    """
    if schemas_path is None:
        schemas_path = ConfigPaths.SCHEMAS_SEARCHPATHS
    if not isinstance(schemas_path, list):
        # Accept a single Path/str for backward compatibility
        schemas_path = [schemas_path]

    # If the json schema is empty on arrival, keep it empty
    raw_config = recursive_unfreeze(raw_config)
    json_schema = recursive_unfreeze(json_schema)

    config_include_defs = _get_config_include_definitions(raw_config)

    if "properties" not in json_schema:
        json_schema["properties"] = {}
    if not _parent_sections:
        # The root document is where the config space is laid out: the fragments of the
        # sections it describes itself, and the sections it does not mention at all --
        # which is how an application adds to the space its configs are validated
        # against. A nested document describes one section, and adding the other
        # sections to it would make them apply to keys that merely share a name: an
        # included `[platform]` with an `impact` key of its own would be judged by
        # `impact_section_schema.json`. For a section that is a plain `$ref` that went
        # unnoticed, because `jsonref` lets a `$ref` win over the keys beside it;
        # composed sections (`allOf` of a base file and its fragments) have nothing to
        # hide behind.
        _compose_root_sections(json_schema, schemas_path)
        # A section this config includes is resolved from its own file below, and
        # describing it here as well is what `ConflictingValidationSchemasError`
        # guards: so the walk of the search path leaves the included ones out.
        _get_all_json_schemas(json_schema, schemas_path, skip=config_include_defs)

    config_include_search_dir = Path(config_include_search_dir).resolve()
    config_include_sections = {}
    for section_name, include_path_ in config_include_defs.items():
        if isinstance(include_path_, str):
            if "@HOST@" in include_path_ and host is None:
                raise RuntimeError(
                    f"include_path={include_path_} requires host to be set"
                )
            include_path = (
                include_path_.replace("@HOST@", host)
                if host is not None
                else include_path_
            )
            include_path = Path(include_path)
            if not include_path.is_absolute():
                include_path = ConfigPaths.path_from_subpath(include_path)
            logger.info("Include: {}", include_path)
            included_config_section = _read_raw_config_file(include_path)
        else:
            included_config_section = include_path_
        _sections_traversed = (*_parent_sections, section_name)
        sections_traversed_str = " -> ".join(_sections_traversed)
        if "include" in raw_config and section_name in json_schema["properties"]:
            msg = "Validation schema for `[include]` section "
            msg += f' "{sections_traversed_str}" '
            msg += "also detected in its parent section's schema. "
            msg += "`[include]` schemas must NOT be added to their parent's schemas,"
            msg += "but rather in their own separate files."
            raise ConflictingValidationSchemasError(msg)

        schema_entry = _resolve_section_schema(
            section_name,
            list(schemas_path),
            json_schema,
            warn_missing=bool(config_include_defs),
        )

        updated_config, updated_schema = _expand_config_include_section(
            raw_config=included_config_section,
            json_schema=schema_entry,
            config_include_search_dir=config_include_search_dir,
            schemas_path=schemas_path,
            _parent_sections=_sections_traversed,
        )
        config_include_sections.update(updated_config)
        json_schema["properties"].update({section_name: updated_schema})

    raw_config.update(config_include_sections)
    if "include" in raw_config:
        raw_config.pop("include")

    return raw_config, json_schema


def _get_json_validation_function(json_schema):
    """Return a validation function compiled with schema `json_schema`."""
    if not json_schema:
        # Validation will just convert everything to dict in this case
        return lambda obj: recursive_unfreeze(obj)
    validation_func = fastjsonschema.compile(
        json_schema.dict(),
        formats={
            "duration": duration_format_validator,
            "duration_slice": duration_slice_format_validator,
        },
    )

    def validate(obj):
        try:
            return validation_func(recursive_unfreeze(obj))
        except JsonSchemaValueException as err:
            error_path = " -> ".join(err.path[1:])
            human_readable_msg = err.message.replace(err.name, "").strip()

            # Give a better err msg when times/date-times/durations don't follow ISO 8601
            human_readable_msg = human_readable_msg.replace(
                f"must match pattern {DatetimeConstants.ISO_8601_TIME_DURATION_REGEX}",
                "must be an ISO 8601 duration string",
            )
            for spec in ["date-time", "date", "time"]:
                human_readable_msg = human_readable_msg.replace(
                    f"must be {spec}", f"must be an ISO 8601 {spec} string"
                )

            raise ConfigFileValidationError(
                f'"{error_path}" {human_readable_msg}. '
                + f'Received type "{type(err.value).__name__}" with value "{err.value}".'
            ) from err

    return validate


def evaluate_dynamic_dates(config_data):
    """Replace dynamic dates like 'yesterday' with actual timestamps."""
    times_section = config_data.get("general", {}).get("times", {})

    if times_section.get("start") == "yesterday":
        yesterday = datetime.utcnow() - timedelta(days=1)
        start_time = datetime(yesterday.year, yesterday.month, yesterday.day, 0, 0, 0)
        times_section["start"] = start_time.isoformat() + "Z"

    return config_data
