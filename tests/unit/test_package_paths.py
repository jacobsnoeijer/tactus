#!/usr/bin/env python3
"""Tests for the files a package built on tactus brings, and where they end up.

`PackagePaths` is the layout tactus uses for itself, stated so it can be derived for
another package; `use_package` is an application or plug-in asking for it and putting
the result on tactus's search paths. Stand-alone tactus is covered by every other test
in this directory: these are about the second package.
"""

from pathlib import Path

import pytest

from tactus.config_parser import (
    TACTUS_PATHS,
    ConfigParserDefaults,
    ConfigPaths,
    PackagePaths,
    use_package,
)


@pytest.fixture(autouse=True)
def restore_searchpaths():
    """Keep the real search paths, and put both back after each test."""
    schemas = ConfigPaths.SCHEMAS_SEARCHPATHS[:]
    data = ConfigPaths.CONFIG_DATA_SEARCHPATHS[:]
    yield None
    ConfigPaths.SCHEMAS_SEARCHPATHS[:] = schemas
    ConfigPaths.CONFIG_DATA_SEARCHPATHS[:] = data


@pytest.fixture
def app_directory(tmp_path, monkeypatch):
    """A package called `my-app`, with the files of an application and a version.

    Returns:
        Path: The directory of the package, which is what `use_package` is given when
            a package is not findable on disk -- and a test package never is.
    """
    monkeypatch.setattr("tactus.package_paths.version", lambda _package: "9.9.9")
    directory = tmp_path / "my_app"
    directory.mkdir()
    (directory / "__init__.py").write_text("")
    return directory


def _application(app_directory: Path) -> Path:
    """Give the package data, a default config and schema files; return its schemas."""
    schemas = app_directory / "data" / "config_files" / "config_file_schemas"
    schemas.mkdir(parents=True)
    (schemas / "main_config_schema.json").write_text("{}")
    (app_directory / "data" / "config_files" / "config.toml").write_text("")
    (app_directory / "data" / "lookup.txt").write_text("")
    return schemas


class TestTactusIsOnePackageAmongThese:
    """Tactus's own files are the same layout, not a special case of it."""

    def test_the_packaged_defaults_are_tactuss_paths(self):
        assert ConfigParserDefaults.DATA_DIRECTORY == TACTUS_PATHS.DATA_DIRECTORY
        assert ConfigParserDefaults.SCHEMAS_DIRECTORY == TACTUS_PATHS.SCHEMAS_DIRECTORY
        assert (
            ConfigParserDefaults.PACKAGE_INCLUDE_DIR == TACTUS_PATHS.PACKAGE_INCLUDE_DIR
        )
        # tactus is what `importlib.metadata` knows it as, and the packaged config is
        # found rather than assumed: this is the file a stand-alone run reads by default
        assert TACTUS_PATHS.PACKAGE_NAME == "tactus"
        assert TACTUS_PATHS.PACKAGE_CONFIG_PATH.is_file()
        assert TACTUS_PATHS.CONFIG_PATH == TACTUS_PATHS.PACKAGE_CONFIG_PATH

    def test_the_default_config_of_a_stand_alone_run_is_named_by_tactus_config_path(
        self, tmp_path, monkeypatch
    ):
        """The envvar rule is the one tactus has always had, applied to any package."""
        other = tmp_path / "elsewhere.toml"
        other.write_text("")
        monkeypatch.setenv("TACTUS_CONFIG_PATH", str(other))
        assert (other.resolve()) == PackagePaths.of(
            "tactus", TACTUS_PATHS.PACKAGE_DIRECTORY
        ).CONFIG_PATH

    def test_a_default_config_that_is_not_there_is_not_used(self, monkeypatch):
        """A named config that does not exist falls back, as it always did."""
        monkeypatch.setenv("TACTUS_CONFIG_PATH", "/does/not/exist.toml")
        paths = PackagePaths.of("tactus", TACTUS_PATHS.PACKAGE_DIRECTORY)
        assert paths.CONFIG_PATH == paths.PACKAGE_CONFIG_PATH


class TestAPackageOfItsOwn:
    """A second package: the same derivation, and its files in front."""

    def test_the_layout_is_derived_from_the_package_name(self, app_directory):
        schemas = _application(app_directory)
        paths = use_package("my-app", app_directory)
        assert paths.PACKAGE_NAME == "my-app"
        assert paths.VERSION == "9.9.9"
        assert app_directory == paths.PACKAGE_DIRECTORY
        assert schemas == paths.SCHEMAS_DIRECTORY
        assert paths.PACKAGE_CONFIG_PATH.is_file()
        # searched before tactus's own, which is what makes a config of this
        # application be validated against this application's schema files
        assert Path(ConfigPaths.SCHEMAS_SEARCHPATHS[0]) == schemas
        data = ConfigPaths.CONFIG_DATA_SEARCHPATHS
        assert Path(str(data[0])) == app_directory / "data"
        assert ConfigParserDefaults.DATA_DIRECTORY in [Path(str(p)) for p in data]

    def test_the_default_config_is_named_by_the_packages_own_envvar(
        self, app_directory, tmp_path, monkeypatch
    ):
        """`my-app` is asked with `MY_APP_CONFIG_PATH`: one rule, any name."""
        chosen = tmp_path / "my-case.toml"
        chosen.write_text("")
        monkeypatch.setenv("MY_APP_CONFIG_PATH", str(chosen))
        paths = use_package("my-app", app_directory)
        assert chosen.resolve() == paths.CONFIG_PATH
        assert paths.PACKAGE_CONFIG_PATH != paths.CONFIG_PATH

    def test_a_package_that_ships_nothing_of_its_own_changes_nothing(self, app_directory):
        """Code alone, with no data and no schema files: tactus keeps its own path."""
        schemas = ConfigPaths.SCHEMAS_SEARCHPATHS[:]
        data = ConfigPaths.CONFIG_DATA_SEARCHPATHS[:]
        paths = use_package("my-app", app_directory)
        assert schemas == ConfigPaths.SCHEMAS_SEARCHPATHS
        assert data == ConfigPaths.CONFIG_DATA_SEARCHPATHS
        # a package need not have a config to be one: `--config-file` names it
        assert paths.PACKAGE_CONFIG_PATH.is_file() is False
        assert paths.CONFIG_PATH == paths.PACKAGE_CONFIG_PATH

    def test_a_package_that_ships_only_schemas_needs_no_config_of_its_own(
        self, app_directory
    ):
        """A plug-in adds a section and ships nothing else -- and no data is missing."""
        schemas = app_directory / "data" / "config_files" / "config_file_schemas"
        schemas.mkdir(parents=True)
        (schemas / "myapp_section_schema.json").write_text("{}")
        paths = use_package("my-app", app_directory)
        assert Path(ConfigPaths.SCHEMAS_SEARCHPATHS[0]) == schemas
        # its `data` directory holds nothing but schema files, and is searched all the
        # same: it is the directory the schema files are in
        assert Path(str(ConfigPaths.CONFIG_DATA_SEARCHPATHS[0])) == app_directory / "data"
        assert paths.PACKAGE_CONFIG_PATH.is_file() is False
        assert paths.CONFIG_PATH == paths.PACKAGE_CONFIG_PATH

    def test_using_a_package_twice_adds_its_data_once(self, app_directory):
        """A package is imported by every entry point, and the path stays a set."""
        _application(app_directory)
        use_package("my-app", app_directory)
        use_package("my-app", app_directory)
        data = str(app_directory / "data")
        assert ConfigPaths.CONFIG_DATA_SEARCHPATHS.count(data) == 1
        schemas = str(app_directory / "data" / "config_files" / "config_file_schemas")
        assert ConfigPaths.SCHEMAS_SEARCHPATHS.count(schemas) == 1
