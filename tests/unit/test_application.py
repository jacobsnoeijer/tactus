#!/usr/bin/env python3
"""Tests for which package a tactus process runs as.

`application()` is the answer, and the interesting part is how it arrives: a package
says so itself, after tactus was already imported and already answered something else.
"""

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from loguru import logger

import tactus
import tactus.application
from tactus.__main__ import main_for
from tactus.application import (
    application,
    describe_run,
    registered_package,
    set_application_from_environment,
)
from tactus.argparse_wrapper import get_args_parser, subparsers_of
from tactus.config_parser import (
    TACTUS_PATHS,
    ConfigParserDefaults,
    ConfigPaths,
    PackagePaths,
    ParsedConfig,
    use_application,
    use_package,
)
from tactus.host_actions import package_home_keys, with_ecf_homes, with_package_homes
from tactus.logs import log_elapsed_time

#: A schema that adds no defaults, for tests about what a config of ones own says.
NO_SCHEMA = {"type": "object"}


@pytest.fixture(autouse=True)
def stand_alone_run(monkeypatch):
    """Start every test as a plain tactus process, whatever ran in the one before.

    An application that announces itself is remembered by the process, and these tests
    run in one interpreter: without this, a test that chose an application would leave
    every later file in the session answering `application()` about it -- and searching
    that package's schema files, which is what a root schema is looked for in.
    """
    monkeypatch.setattr(tactus.application, "_active", None)
    monkeypatch.setattr(tactus.application, "_DEFAULT", None)
    monkeypatch.setattr(tactus.application, "_registered", {})
    schemas = ConfigPaths.SCHEMAS_SEARCHPATHS[:]
    data = ConfigPaths.CONFIG_DATA_SEARCHPATHS[:]
    yield None
    ConfigPaths.SCHEMAS_SEARCHPATHS[:] = schemas
    ConfigPaths.CONFIG_DATA_SEARCHPATHS[:] = data


@pytest.fixture
def app_directory(tmp_path, monkeypatch):
    """A package called `my-app`, with an application's files and a version.

    Returns:
        Path: Where it is, which is what a caller names when the package is not
            findable on disk -- and a test package never is.
    """
    monkeypatch.setattr("tactus.package_paths.version", lambda _package: "9.9.9")
    directory = tmp_path / "my_app"
    directory.mkdir()
    (directory / "__init__.py").write_text("")
    schemas = directory / "data" / "config_files" / "config_file_schemas"
    schemas.mkdir(parents=True)
    (schemas / "main_config_schema.json").write_text("{}")
    (directory / "data" / "config_files" / "config.toml").write_text("x = 1")
    return directory


@pytest.fixture
def installed_app(tmp_path, monkeypatch):
    """Put an application package on `sys.path`, importable by name as an installed one is.

    A job is told its application by *name*, so checking that needs a package which can
    really be imported and really has a version to report -- neither is true of the
    directories the other fixtures here build, and a subprocess can not be monkeypatched.
    What the package says when imported is up to the caller, because the two things a
    package can claim -- where its files are, and that this run belongs to it -- have to
    be tested apart from each other.

    Yields:
        Callable: `installed_app(claims_to_be_the_run=True)`, writing the package and
            returning its directory.
    """

    def write(claims_to_be_the_run: bool = True) -> Path:
        entry = "use_application" if claims_to_be_the_run else "use_package"
        package = site / "fake_app"
        schemas = package / "data/config_files/config_file_schemas"
        schemas.mkdir(parents=True, exist_ok=True)
        (schemas / "main_config_schema.json").write_text("{}")
        (package / "__init__.py").write_text(
            f"from tactus.config_parser import {entry}\n\n{entry}('fake_app')\n"
        )
        return package

    site = tmp_path / "site"
    metadata = site / "fake_app-0.0.1.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fake_app\nVersion: 0.0.1\n"
    )
    monkeypatch.syspath_prepend(str(site))
    importlib.invalidate_caches()
    yield write
    # The package is imported by name, so it is the process that remembers it.
    sys.modules.pop("fake_app", None)


def _run(code: str, **environment) -> str:
    """Run `code` in a fresh interpreter told `environment`, and return what it printed.

    A job is a new process, so what a container knows *at its own import* can only be
    checked in one.
    """
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(tactus.__file__).parent.parent),
            **environment,
        },
    )
    return result.stdout.strip()


class TestWhatARunIs:
    """1. One process, one application, and tactus is what nothing decided."""

    def test_a_process_that_names_nothing_runs_as_tactus(self):
        app = application()
        assert app.PACKAGE_NAME == "tactus"
        assert Path(tactus.__file__).parent == app.PACKAGE_DIRECTORY
        assert app.CONFIG_PATH.is_file()

    def test_the_answer_is_read_late_because_the_choice_arrives_late(self):
        """Whatever is asked before an application speaks is tactus, and after: it.

        This is the contract the rest of tactus depends on: `application()` is called
        where a value is used, never captured at import, because an application package
        imports tactus in order to say what it is.
        """
        assert application().PACKAGE_NAME == "tactus"
        tactus.application.set_application(PackagePaths.of("tactus", Path("/elsewhere")))
        assert Path("/elsewhere") == application().PACKAGE_DIRECTORY

    def test_the_same_package_named_twice_is_still_one_run(self, app_directory):
        use_application("my-app", app_directory)
        again = use_application("my-app", app_directory)
        assert again == application()
        assert again.PACKAGE_NAME == "my-app"


class TestAnApplicationSaysSo:
    """2. Registering files and running as that package are different claims."""

    def test_a_package_that_only_registers_files_leaves_the_run_alone(
        self, app_directory
    ):
        """A plug-in contributes schema files; the banner is still the host's."""
        use_package("my-app", app_directory)
        assert application().PACKAGE_NAME == "tactus"
        # ... and its files are in front, which is all a plug-in asked for
        assert Path(ConfigPaths.SCHEMAS_SEARCHPATHS[0]) == app_directory / (
            "data/config_files/config_file_schemas"
        )

    def test_an_application_becomes_the_run(self, app_directory):
        paths = use_application("my-app", app_directory)
        assert application() == paths
        assert paths.PACKAGE_NAME == "my-app"
        assert paths.VERSION == "9.9.9"
        # the files: a plug-in's claim, held by an application too
        assert Path(ConfigPaths.SCHEMAS_SEARCHPATHS[0]) == paths.SCHEMAS_DIRECTORY
        assert Path(str(ConfigPaths.CONFIG_DATA_SEARCHPATHS[0])) == paths.DATA_DIRECTORY

    def test_which_config_a_run_falls_back_on_follows_the_application(
        self, app_directory, tmp_path, monkeypatch
    ):
        """`-c` missing means the application's config, its envvar, in that order."""
        assert use_application("my-app", app_directory).CONFIG_PATH.is_file()
        chosen = tmp_path / "my-case.toml"
        chosen.write_text("")
        monkeypatch.setenv("MY_APP_CONFIG_PATH", str(chosen))
        assert chosen.resolve() == use_application("my-app", app_directory).CONFIG_PATH

    def test_a_package_that_ships_no_config_is_still_an_application(
        self, tmp_path, monkeypatch
    ):
        """Nothing to fall back on is not the same as being unable to run as it."""
        monkeypatch.setattr("tactus.package_paths.version", lambda _package: "1.2.3")
        directory = tmp_path / "code_only"
        directory.mkdir()
        paths = use_application("code-only", directory)
        assert application().PACKAGE_NAME == "code-only"
        assert paths.CONFIG_PATH == paths.PACKAGE_CONFIG_PATH
        assert paths.CONFIG_PATH.is_file() is False


class TestWhatARunSaysItIs:
    """3. What a run calls itself is the application, not the package under it."""

    def test_the_command_line_is_the_applications_own(self, app_directory):
        use_application("my-app", app_directory)
        assert get_args_parser().prog == "my-app"

    def test_the_version_a_command_line_reports_is_the_applications(
        self, app_directory, capsys
    ):
        use_application("my-app", app_directory)
        with pytest.raises(SystemExit):
            get_args_parser().parse_args(["--version"])
        assert capsys.readouterr().out.strip() == "my-app v9.9.9"

    def test_the_config_a_run_falls_back_on_is_the_applications(self, app_directory):
        """`-c` missing: the default the parser offers is the application's config."""
        use_application("my-app", app_directory)
        args = get_args_parser().parse_args(["show", "config"])
        assert args.config_file == application().CONFIG_PATH

    def test_a_run_is_announced_as_the_application_that_started_it(self, app_directory):
        """The banner reads the application when the run starts, not when it imported.

        This is the ordering that makes `main_for` work: an application package imports
        tactus to be able to say what it is, so a name settled at import is tactus's.
        """
        records = []
        sink = logger.add(records.append, level="INFO")
        try:
            use_application("my-app", app_directory)

            @log_elapsed_time()
            def main(argv=None):
                return None

            main()
        finally:
            logger.remove(sink)
        announced = [str(r) for r in records if "Start" in str(r)]
        assert len(announced) == 1
        assert "my-app v9.9.9" in announced[0]

    def test_a_name_given_explicitly_is_still_respected(self, app_directory):
        """A caller that names the run itself is not argued with."""
        use_application("my-app", app_directory)
        records = []
        sink = logger.add(records.append, level="INFO")
        try:

            @log_elapsed_time(package_name="something-else", version="0.0")
            def main(argv=None):
                return None

            main()
        finally:
            logger.remove(sink)
        assert "something-else v0.0" in str(records[0])

    def test_showing_paths_names_both_installations_whose_files_are_in_play(
        self, app_directory
    ):
        """In an application run a path can have come from either of two packages.

        This is the one place that used to answer with a single directory, which was
        tactus's and read like it was the run's.
        """
        use_application("my-app", app_directory)
        records = []
        sink = logger.add(records.append, level="INFO")
        try:
            ConfigPaths.print(ConfigParserDefaults.CONFIG_PATH, "pytest")
        finally:
            logger.remove(sink)
        text = "\n".join(str(record) for record in records)
        assert "my-app paths for host=pytest" in text
        assert f"Application directory: {app_directory}" in text
        assert f"Tactus directory: {TACTUS_PATHS.PACKAGE_DIRECTORY}" in text


class TestTheEntryPointOfAnApplication:
    """4. One line in an application is enough to have a tactus command line."""

    def test_the_entry_point_names_the_run_and_the_application_is_set(
        self, app_directory
    ):
        entry = main_for("my-app", app_directory)
        assert entry.__name__ == "main"
        assert application().PACKAGE_NAME == "my-app"

    def test_the_entry_point_runs_tactuss_own_command_line(
        self, app_directory, monkeypatch
    ):
        """One line in an application, and the CLI is tactus's -- announced as its own.

        The parser is stopped where it is built: what is being checked is that the call
        arrives at tactus's `main` and that the run has already been named, not that a
        whole command line runs inside a unit test.
        """
        seen = {}

        def decline_to_parse(*_args, **_kwargs):
            seen["reached_tactus"] = True
            raise SystemExit(0)

        monkeypatch.setattr("tactus.__main__.get_args_parser", decline_to_parse)
        records = []
        sink = logger.add(records.append, level="INFO")
        try:
            entry = main_for("my-app", app_directory)
            with pytest.raises(SystemExit):
                entry(["show", "config"])
        finally:
            logger.remove(sink)
        assert seen.get("reached_tactus")
        assert "Start my-app v9.9.9" in str(records[0])


class TestAJobIsToldWhichApplicationItRunsAs:
    """5. A container tactus ships belongs to whoever submitted the job."""

    def test_a_package_named_for_a_job_is_what_that_job_runs_as(
        self, installed_app, monkeypatch
    ):
        package = installed_app()
        monkeypatch.setenv("TACTUS_APPLICATION", "fake_app")
        app = set_application_from_environment()
        assert app.PACKAGE_NAME == "fake_app"
        assert package == app.PACKAGE_DIRECTORY
        # ... and importing it is also what puts its files in front
        assert Path(ConfigPaths.SCHEMAS_SEARCHPATHS[0]) == app.SCHEMAS_DIRECTORY

    def test_a_package_named_for_a_job_claims_it_however_it_registered(
        self, installed_app, monkeypatch
    ):
        """`use_package` is enough: the variable is what makes a run belong to it.

        A package that says only where its files are still has its tasks in it, and a job
        that was told its name can not run those tasks without claiming it -- which is the
        choice the submitting process already made on the user's behalf.
        """
        package = installed_app(claims_to_be_the_run=False)
        monkeypatch.setenv("TACTUS_APPLICATION", "fake_app")
        app = set_application_from_environment()
        assert app.PACKAGE_NAME == "fake_app"
        assert package == app.PACKAGE_DIRECTORY
        assert describe_run().startswith("fake_app ")

    def test_a_package_that_registers_nothing_is_not_an_application(self, monkeypatch):
        """An import that answers nothing about tactus files can not be a run either."""
        monkeypatch.setenv("TACTUS_APPLICATION", "json")
        with pytest.raises(RuntimeError) as error:
            set_application_from_environment()
        assert "TACTUS_APPLICATION=json" in str(error.value)

    def test_a_plugin_untouched_by_the_variable_renames_nothing(self, installed_app):
        """A package that is not the one named stays a plug-in: files, no claim.

        That is the whole difference between `use_package` and `use_application`, and it is
        the reason a plug-in can be built on tactus without taking over the run.
        """
        package = installed_app(claims_to_be_the_run=False)
        use_package("fake_app", package)
        assert application().PACKAGE_NAME == "tactus"
        assert registered_package("fake_app") is not None

    def test_a_job_nothing_named_runs_as_tactus(self, monkeypatch):
        monkeypatch.delenv("TACTUS_APPLICATION", raising=False)
        assert set_application_from_environment().PACKAGE_NAME == "tactus"

    def test_a_job_of_tactus_itself_does_not_import_tactus_again(self, monkeypatch):
        """`TACTUS_APPLICATION=tactus` is what a stand-alone submission exports."""
        monkeypatch.setenv("TACTUS_APPLICATION", "tactus")
        assert set_application_from_environment().PACKAGE_NAME == "tactus"

    def test_a_container_learns_its_application_as_it_is_imported(self, installed_app):
        """The choice is made at the containers' own import, not when a task starts.

        Checked in a fresh interpreter, which is what a job is: an in-process test of
        `set_application_from_environment` would not notice a container that asked the
        question after something of the application had already been looked for.
        """
        package = installed_app()
        printed = _run(
            "import tactus.templates.stand_alone;"
            "from tactus.application import application;"
            "from tactus.config_parser import ConfigPaths;"
            "print(application().PACKAGE_NAME, ConfigPaths.SCHEMAS_SEARCHPATHS[0])",
            TACTUS_APPLICATION="fake_app",
            PYTHONPATH=":".join([
                str(package.parent),
                str(Path(tactus.__file__).parent.parent),
            ]),
        )
        assert printed.startswith("fake_app ")
        assert printed.endswith(str(package / "data/config_files/config_file_schemas"))

    def test_a_job_announces_the_application_and_the_tactus_under_it(
        self, installed_app, monkeypatch
    ):
        """A task log says both names, a tactus job says one."""
        installed_app()
        monkeypatch.setenv("TACTUS_APPLICATION", "fake_app")
        set_application_from_environment()
        assert describe_run() == f"fake_app v0.0.1 (tactus v{TACTUS_PATHS.VERSION})"

    def test_a_run_of_tactus_says_only_tactus(self, monkeypatch):
        monkeypatch.delenv("TACTUS_APPLICATION", raising=False)
        assert describe_run() == f"tactus v{TACTUS_PATHS.VERSION}"

    def test_the_application_of_a_job_is_forwarded_by_both_submission_paths(self):
        """`TACTUS_APPLICATION` is exported by a job and defined by a suite.

        An ecflow `%VAR%` with no matching variable is left in place in the job script,
        so being exported is only half of it.
        """
        from tactus.submission import ECFLOW_JOB_VARIABLES

        assert "TACTUS_APPLICATION" in ECFLOW_JOB_VARIABLES

    def test_a_name_no_package_answers_to_says_so_with_the_variable_that_named_it(
        self, monkeypatch
    ):
        """A job whose application is not installed here fails on the name, not later.

        Its tasks are in the package that is missing, so running on as tactus would only
        move the failure to a `task not found` somewhere far from the cause.
        """
        monkeypatch.setenv("TACTUS_APPLICATION", "no_such_application")
        with pytest.raises(ModuleNotFoundError) as error:
            set_application_from_environment()
        assert "TACTUS_APPLICATION=no_such_application" in str(error.value)


class TestTheHomesAConfigIsGiven:
    """`[platform]` names an installation per package, because a run has two of them."""

    def test_a_run_of_tactus_names_only_tactus(self):
        keys = package_home_keys()
        assert keys == ["tactus_home"]

    def test_an_application_run_names_its_own_alongside_tactuss(self, app_directory):
        """The whole reason `@MY_APP_HOME@` and `@TACTUS_HOME@` are two macros."""
        use_application("my-app", app_directory)
        keys = package_home_keys()
        assert keys == ["tactus_home", "my_app_home"]

    def test_the_two_homes_of_an_application_run_are_the_two_directories(
        self, app_directory
    ):
        """One config says where my_app is and where tactus is, and they differ."""
        use_application("my-app", app_directory)
        config = with_package_homes(ParsedConfig({"platform": {}}, json_schema=NO_SCHEMA))
        assert config["platform.my_app_home"] == str(app_directory)
        assert config["platform.tactus_home"] == str(TACTUS_PATHS.PACKAGE_DIRECTORY)

    def test_the_ecflow_homes_ask_the_same_question_of_each_package(self, app_directory):
        """`ecf_<package>_home`: the path the ecflow server sees, one per installation."""
        use_application("my-app", app_directory)
        assert package_home_keys(prefix="ecf_") == ["ecf_tactus_home", "ecf_my_app_home"]
        config = ParsedConfig(
            {
                "scheduler": {
                    "ecfvars": {"ecf_tactus_home": "strip_off_mount_path('/a/b',)"}
                }
            },
            json_schema={},
        )
        assert with_ecf_homes(config)["scheduler.ecfvars.ecf_tactus_home"] == "/a/b"

    def test_a_config_that_names_no_ecflow_homes_is_handed_back_as_it_came(self):
        """Not every run has a scheduler to tell where the packages are."""
        config = ParsedConfig({"general": {"case": "x"}}, json_schema=NO_SCHEMA)
        assert with_ecf_homes(config) is config


class TestTheApplicationAddsItsOwnCommands:
    """6. An application's command line is tactus's, plus its own `argparse_wrapper.py`.

    The agreement is a name on disk, not an argument: tactus looks for
    `<package>/argparse_wrapper.py` and calls the `add_commands(parser, commands)` in it,
    with the parser tactus has finished building. An application had that file, ending in
    a comment that read "Configure parsers for my_app specific commands / TO BE FILLED IN
    NEEDED"; what an application needs is that place, with a parser that is already the
    whole command line -- and not the overrides the file used to have to make for itself
    before it could fill anything in.

    So every test here writes the file. There is no other way to reach the rule, and that
    is the point: the feature is a file an application can be told about in one sentence.
    """

    #: Tactus's own commands, so a test can say what was added rather than replaced.
    TACTUS_COMMANDS = {
        "run",
        "case",
        "start",
        "compile",
        "show",
        "doc",
        "namelist",
        "test",
        "remove",
        "replace",
    }

    #: `sum`, the command an application adds: `my-app sum`.
    ADD_A_COMMAND = """
def add_commands(parser, commands):
    parser_sum = commands.add_parser(
        "sum", help="Add the numbers of a case", parents=[get_common_parser()]
    )
    parser_sum.set_defaults(run_command=lambda _args, config: config["general.case"])
"""

    @pytest.fixture
    def package(self, app_directory, monkeypatch):
        """The application's package, importable the way an installed one is.

        The commands module is found by import, so the package has to be on `sys.path`,
        and `my-app` has to spell its module `my_app`. Each test gets its own `tmp_path`,
        and a module the process still remembers from the previous directory would answer
        for this one's file -- a confusing way to pass a test about a file that is not
        there.
        """
        monkeypatch.syspath_prepend(str(app_directory.parent))
        importlib.invalidate_caches()
        yield app_directory
        for name in ("my_app", "my_app.argparse_wrapper"):
            sys.modules.pop(name, None)

    @staticmethod
    def _commands_file(package: Path, body: str) -> Path:
        """Write `body` as the application's `argparse_wrapper.py`.

        Args:
            package (Path): The application's package directory.
            body (str): What follows the imports, at module level.

        Returns:
            Path: The file.
        """
        path = package / "argparse_wrapper.py"
        path.write_text(
            "from pathlib import Path\n\n"
            "from tactus.argparse_wrapper import get_common_parser, subparsers_of\n\n"
            + body
        )
        return path

    @staticmethod
    def _recorded() -> dict:
        """What the imported commands module recorded, for the tests that run one."""
        return sys.modules["my_app.argparse_wrapper"].seen

    def test_the_command_in_the_applications_file_is_on_its_command_line(self, package):
        """Nothing is passed to tactus for this: the file is the whole arrangement."""
        use_application("my-app", package)
        self._commands_file(package, self.ADD_A_COMMAND)
        commands = set(subparsers_of(get_args_parser()).choices)
        assert "sum" in commands
        assert commands >= self.TACTUS_COMMANDS, "it adds, it replaces nothing"

    def test_the_application_arguments_come_along_with_the_tactus_ones(
        self, package, tmp_path
    ):
        """`parents=[get_common_parser()]`: `-c`, `--host-file`, `--schema-file`, ..."""
        use_application("my-app", package)
        self._commands_file(package, self.ADD_A_COMMAND)
        other = tmp_path / "other.toml"
        args = get_args_parser().parse_args(["sum", "-c", str(other)])
        assert args.config_file == other
        assert args.schema_file is None

    def test_a_package_that_ships_no_commands_module_adds_nothing(self, package):
        """The common case: an application with no commands, and no error about it."""
        use_application("my-app", package)
        assert set(subparsers_of(get_args_parser()).choices) == self.TACTUS_COMMANDS

    def test_tactus_itself_never_looks_for_a_commands_module(self):
        """The rule: the engine's commands are written in the engine's parser.

        Asked the other way round, this would be a module importing itself and looking for
        an `add_commands` it does not define, and no stand-alone tactus command line would
        start.
        """
        assert application().PACKAGE_NAME == "tactus"
        assert set(subparsers_of(get_args_parser()).choices) == self.TACTUS_COMMANDS

    def test_a_commands_module_without_the_hook_is_reported(self, package):
        """The file name is the agreement; a file that breaks it is not silence."""
        use_application("my-app", package)
        self._commands_file(package, "SOMETHING_ELSE = 1\n")
        with pytest.raises(RuntimeError, match="defines no"):
            get_args_parser()

    def test_a_commands_module_that_cannot_be_imported_is_not_taken_for_no_commands(
        self, package
    ):
        """A broken installation says so, rather than quietly losing somebody's command."""
        use_application("my-app", package)
        self._commands_file(
            package,
            "import definitely_not_installed_anywhere\n" + self.ADD_A_COMMAND,
        )
        with pytest.raises(
            ModuleNotFoundError, match="definitely_not_installed_anywhere"
        ):
            get_args_parser()

    def test_a_command_can_be_put_below_a_tactus_command_too(self, package):
        """`my-app show numbers`, beside `show config`: the same parser, one level down.

        argparse keeps the sub-commands of a parser in an action it does not name, which is
        what `subparsers_of` is for: an application that reaches this far should not have to
        know a private attribute of a package it did not write.
        """
        use_application("my-app", package)
        self._commands_file(
            package,
            """
def add_commands(parser, commands):
    show = subparsers_of(commands.choices["show"])
    numbers = show.add_parser("numbers", parents=[get_common_parser()])
    numbers.set_defaults(run_command=lambda _args, _config: None)
""",
        )
        args = get_args_parser().parse_args(["show", "numbers"])
        assert (args.command, args.show_what) == ("show", "numbers")

    def test_an_application_makes_tactuss_command_do_what_it_wants(self, package):
        """It is the finished parser: a default of a command tactus wrote is fair game."""
        use_application("my-app", package)
        self._commands_file(
            package,
            """
def add_commands(parser, commands):
    commands.choices["run"].set_defaults(template_job=Path("/my/container.py"))
""",
        )
        args = get_args_parser().parse_args(["run", "--task", "anything"])
        assert args.template_job == Path("/my/container.py")

    def test_the_command_of_the_application_runs_with_the_config_of_the_application(
        self, package
    ):
        """The whole contract, in the only way it can be shown: by running it.

        `main_for` is called as an entry point is, and the command from the application's
        file is handed the config tactus read for it -- the one this application ships,
        validated against this application's schema. That is why the file needs no parser
        of its own and no config loader of its own.
        """
        self._commands_file(
            package,
            """
seen = {}


def add_commands(parser, commands):
    recorder = commands.add_parser("record", parents=[get_common_parser()])
    recorder.set_defaults(
        run_command=lambda args, config: seen.update(args=args, config=config)
    )
""",
        )
        use_application("my-app", package)
        main_for("my-app", package)(["record"])
        assert self._recorded()["config"]["x"] == 1
        assert Path(self._recorded()["args"].config_file) == application().CONFIG_PATH

    def test_a_command_that_reads_its_own_config_is_told_not_to_be_given_one(
        self, package, tmp_path
    ):
        """`standalone_command=True`: the `test` command's arrangement, offered to all.

        A command that manages its own config -- a test runner, a case generator that takes
        several files -- would otherwise be handed a config it asked for nowhere, and one
        read from a default it never chose.
        """
        self._commands_file(
            package,
            """
seen = {}


def add_commands(parser, commands):
    own = commands.add_parser("own-config")
    own.add_argument("files", nargs="*", type=Path)
    own.set_defaults(
        run_command=lambda args, **extra: seen.update(args=args, config=extra),
        standalone_command=True,
    )
""",
        )
        use_application("my-app", package)
        one = tmp_path / "a.toml"
        main_for("my-app", package)(["own-config", str(one)])
        assert self._recorded()["config"] == {}, "a standalone command gets no config"
        assert self._recorded()["args"].files == [one]

    def test_the_application_command_is_in_the_help_of_the_run(self, package, capsys):
        """A command nobody can find in `--help` is a command nobody has."""
        use_application("my-app", package)
        self._commands_file(package, self.ADD_A_COMMAND)
        with pytest.raises(SystemExit):
            main_for("my-app", package)(["--help"])
        listed = capsys.readouterr().out
        assert "sum" in listed
        assert "Add the numbers of a case" in listed
        assert "usage: my-app" in listed
