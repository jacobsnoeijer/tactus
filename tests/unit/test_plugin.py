"""Test plugin fuctionality."""

import os
from pathlib import Path

import pytest
import yaml

import tactus
import tactus.application
from tactus.config_parser import ParsedConfig, use_application
from tactus.plugin import (
    TactusPlugin,
    TactusPluginRegistry,
    TactusPluginRegistryFromConfig,
    TactusPluginRegistryFromFile,
)
from tactus.suites.discover_suite import available_suites
from tactus.tasks.discover_task import available_tasks

#: A schema that adds no defaults, for tests about what a config of ones own says.
NO_SCHEMA = {"type": "object"}


def create_task_class(name, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode="w", encoding="utf8") as fh:
        fh.write(
            f"from tactus.tasks.base import Task\nclass {name}(Task):\n    def __init__(self, config):\n        Task.__init__(self, config)\n"
        )


def create_suite_class(name, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode="w", encoding="utf8") as fh:
        fh.write(
            f"from tactus.suites.base import SuiteDefinition\nclass {name}(SuiteDefinition):\n    def __init__(self, config):\n        SuiteDefinition.__init__(self, config)\n"
        )


def test_plugin(tmp_directory, default_config):
    """Simple plugin test."""
    tasks_dir = f"{tmp_directory}/extension/tasks"
    suites_dir = f"{tmp_directory}/extension/suites"
    reg_config_file = f"{tmp_directory}/plugins.yml"
    config = {"plugins": {"extension": tmp_directory}}
    with open(reg_config_file, mode="w", encoding="utf8") as fh:
        yaml.safe_dump(config, fh)

    reg = TactusPluginRegistry()
    for plg in reg.plugins:
        if plg.name == "tactus":
            assert Path(tactus.__path__[0]).parent / "tactus/tasks" == plg.tasks_path
            assert Path(tactus.__path__[0]).parent / "tactus/suites" == plg.suites_path
        elif plg.name == "extension":
            assert tasks_dir == plg.tasks_path
            assert suites_dir == plg.suites_path
        else:
            raise NotImplementedError

    reg.save_registry(reg_config_file)
    reg = TactusPluginRegistryFromFile(reg_config_file)
    for plg in reg.plugins:
        if plg.name == "tactus":
            assert Path(tactus.__path__[0]).parent / "tactus/tasks" == plg.tasks_path
            assert Path(tactus.__path__[0]).parent / "tactus/suites" == plg.suites_path
        elif plg.name == "extension":
            assert tasks_dir == plg.tasks_path
            assert suites_dir == plg.suites_path
        else:
            raise NotImplementedError

    update = {"general": {"plugin_registry": {"extension": tmp_directory}}}
    config = default_config
    config = config.copy(update=update)
    reg = TactusPluginRegistryFromConfig(config)
    for plg in reg.plugins:
        if plg.name == "tactus":
            assert Path(tactus.__path__[0]).parent / "tactus/tasks" == plg.tasks_path
            assert Path(tactus.__path__[0]).parent / "tactus/suites" == plg.suites_path
        elif plg.name == "extension":
            assert tasks_dir == plg.tasks_path
            assert suites_dir == plg.suites_path
        else:
            raise NotImplementedError


def test_empty_config():
    """Test empty plugins."""
    reg = TactusPluginRegistry()

    for plg in reg.plugins:
        assert Path(tactus.__path__[0]).parent / "tactus/tasks" == plg.tasks_path
        assert Path(tactus.__path__[0]).parent / "tactus/suites" == plg.suites_path


def test_tasks(tmp_directory):
    reg = TactusPluginRegistry()

    create_task_class("MyExtension", f"{tmp_directory}/extension/tasks/mod_file.py")
    create_suite_class("MyExtension", f"{tmp_directory}/extension/suites/mod_suite.py")

    plg = TactusPlugin("extension", Path(tmp_directory))
    reg.register_plugin(plg)
    known_tasks = available_tasks(reg)
    assert "pgd" in known_tasks
    assert "myextension" in known_tasks

    known_suites = available_suites(reg)
    assert "tactussuitedefinition" in known_suites
    assert "myextension" in known_suites


@pytest.fixture
def an_application(tmp_path, monkeypatch):
    """A package built on tactus, installed somewhere, with a task and a suite of its own.

    This process is put back the way it was found: the registry asks which application the
    run is, and a test that answered it would leave every later one in the session looking
    for these tasks.

    Returns:
        Path: The package directory, which is what `use_application` is handed.
    """
    monkeypatch.setattr(tactus.application, "_active", None)
    monkeypatch.setattr(tactus.application, "_registered", {})
    monkeypatch.setattr("tactus.package_paths.version", lambda _package: "9.9.9")
    package = tmp_path / "my_app"
    schemas = package / "data" / "config_files" / "config_file_schemas"
    schemas.mkdir(parents=True)
    (schemas / "main_config_schema.json").write_text("{}")
    (package / "data" / "config_files" / "config.toml").write_text("x = 1")
    (package / "__init__.py").write_text("")
    create_task_class("AddUp", str(package / "tasks" / "addup.py"))
    create_suite_class("MySuite", str(package / "suites" / "mysuite.py"))
    return package


class TestAnApplicationIsRegisteredForItsOwnRun:
    """An application's tasks are found from its installation, not from a config path."""

    def test_the_packages_of_a_run_are_tactus_and_the_application(self, an_application):
        use_application("my-app", an_application)
        registry = TactusPluginRegistry()
        assert [plugin.name for plugin in registry.plugins] == ["tactus", "my_app"]

    def test_the_application_is_registered_where_it_is_installed(self, an_application):
        """A config can not say this: on a compute node `.` is the job's own directory."""
        use_application("my-app", an_application)
        registry = TactusPluginRegistry()
        plugin = next(p for p in registry.plugins if p.name == "my_app")
        assert plugin.path == an_application.parent

    def test_the_tasks_and_suites_of_the_application_are_found(self, an_application):
        """Through the registry a run builds from its config, which is how both are asked.

        `tactus start` resolves `[suite_control] suite_definition` and a task resolves its
        own name the same way, so an application's suite and task have to answer here --
        which they used to only do because a config said where the package was.
        """
        use_application("my-app", an_application)
        config = ParsedConfig({"general": {"case": "x"}}, json_schema=NO_SCHEMA)
        registry = TactusPluginRegistryFromConfig(config)
        assert "addup" in available_tasks(registry)
        assert "mysuite" in available_suites(registry)

    def test_a_config_naming_the_application_again_does_not_add_a_second_path(
        self, an_application, tmp_path, monkeypatch
    ):
        """The way an application says where it is used to be `my_app = "."`.

        It is not wrong for a config to still say it -- the entry is what a plug-in
        uses -- but it can not be allowed to move the installation's tasks.
        """
        use_application("my-app", an_application)
        monkeypatch.chdir(tmp_path)
        registry = TactusPluginRegistry({"plugins": {"my_app": "."}})
        assert [plugin.name for plugin in registry.plugins] == ["tactus", "my_app"]
        assert registry.config["plugins"]["my_app"] == str(an_application.parent)

    def test_a_run_of_tactus_is_still_tactus_alone(self):
        registry = TactusPluginRegistry()
        assert [plugin.name for plugin in registry.plugins] == ["tactus"]

    def test_a_plugin_that_is_not_the_application_is_still_read_from_the_config(
        self, tmp_directory
    ):
        """The other half: a plug-in has no installation to be found by."""
        config = ParsedConfig(
            {"general": {"plugin_registry": {"plugins": {"extension": tmp_directory}}}},
            json_schema={"type": "object"},
        )
        registry = TactusPluginRegistryFromConfig(config)
        assert [plugin.name for plugin in registry.plugins] == ["tactus", "extension"]
