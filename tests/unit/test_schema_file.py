#!/usr/bin/env python3
"""Tests for choosing which schema files a config is validated against.

Composition of a schema from the directories that are in the path is covered by
`test_config_parser.py`; this file is about how the path itself is decided: the
command line, the envvar, and what a submitted job is told.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import tactus
from tactus.argparse_wrapper import get_args_parser
from tactus.commands_functions import show_schemas
from tactus.config_parser import (
    ConfigParserDefaults,
    ConfigPaths,
    ParsedConfig,
    get_main_json_schema,
    job_schema_searchpath,
    main_config_schema_path,
    schema_directory,
    schema_provenance,
    use_schema_file,
)

DATE_FREE_ROOT = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "Application config",
    "type": "object",
    "required": ["general"],
    "properties": {
        "general": {
            "type": "object",
            "properties": {"case": {"type": "string"}},
            "required": ["case"],
        }
    },
}


@pytest.fixture
def app_schemas(tmp_path):
    """A directory holding a root schema of an application's own."""
    (tmp_path / "main_config_schema.json").write_text(json.dumps(DATE_FREE_ROOT))
    return tmp_path


@pytest.fixture(autouse=True)
def restore_schemas_searchpaths():
    """Keep the real search path, and put it back after each test."""
    original = ConfigPaths.SCHEMAS_SEARCHPATHS[:]
    ConfigPaths.SCHEMAS_SEARCHPATHS[:] = [str(ConfigParserDefaults.SCHEMAS_DIRECTORY)]
    yield None
    ConfigPaths.SCHEMAS_SEARCHPATHS[:] = original


def _searchpath_of_fresh_interpreter(**environment):
    """Return the schema search path a new interpreter settles on."""
    script = (
        "from tactus.config_parser import ConfigPaths;"
        "print('\\n'.join(str(p) for p in ConfigPaths.SCHEMAS_SEARCHPATHS))"
    )
    output = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(tactus.__file__).parent.parent),
            **environment,
        },
    ).stdout
    return output.splitlines()


class TestChoosingTheSchemaFile:
    """`--schema-file` and `TACTUS_SCHEMA_FILE` pick the schema, like `--config-file`.

    The path given leads the schema search path: it wins wherever it provides a
    section, and the schema files packaged with tactus supply the rest. That is
    the whole contract, and it is what makes validation on a compute node a matter
    of forwarding a path rather than knowing which application is installed.
    """

    def test_a_schema_file_stands_for_its_directory(self, app_schemas):
        """Pointing at the root file is the same as pointing at the directory."""
        assert schema_directory(app_schemas / "main_config_schema.json") == str(
            app_schemas
        )
        assert schema_directory(app_schemas) == str(app_schemas)

    def test_a_relative_or_missing_path_is_an_error(self):
        """A typo must not read as 'tactus's own schema is fine'."""
        with pytest.raises(RuntimeError, match="not an absolute path"):
            schema_directory("main_config_schema.json")
        with pytest.raises(RuntimeError, match="does not exist"):
            schema_directory("/definitely/not/here/main_config_schema.json")

    def test_the_chosen_directory_leads_the_search_path(self, app_schemas):
        """It is in front of tactus's own schemas, and named once."""
        assert use_schema_file(app_schemas) == str(app_schemas)
        assert use_schema_file(app_schemas) == str(app_schemas)
        assert ConfigPaths.SCHEMAS_SEARCHPATHS[:2] == [
            str(app_schemas),
            str(ConfigParserDefaults.SCHEMAS_DIRECTORY),
        ]

    def test_the_chosen_root_is_the_one_configs_are_validated_against(self, app_schemas):
        """The mechanism an application needs: a config without dates."""
        use_schema_file(app_schemas)
        config = ParsedConfig(
            {"general": {"case": "adder"}}, json_schema=get_main_json_schema()
        )
        assert config["general.case"] == "adder"
        assert main_config_schema_path() == app_schemas / "main_config_schema.json"

    def test_the_same_config_is_refused_without_the_choice(self):
        """The control for the test above: tactus's own root requires dates."""
        with pytest.raises(Exception, match="times"):
            ParsedConfig(
                {"general": {"case": "adder"}},
                json_schema=get_main_json_schema(),
            )

    def test_the_chosen_root_does_not_hide_the_rest_of_tactus(self, app_schemas):
        """Keys of the sections tactus provides stay available to the config."""
        use_schema_file(app_schemas)
        config = ParsedConfig(
            {"general": {"case": "x"}, "domain": {"number": 1}},
            json_schema=get_main_json_schema(),
        )
        assert "domain" in config

    def test_the_envvar_seeds_the_search_path(self, app_schemas):
        """`TACTUS_SCHEMA_FILE` works in a job that only knows paths."""
        search_paths = _searchpath_of_fresh_interpreter(
            TACTUS_SCHEMA_FILE=str(app_schemas / "main_config_schema.json")
        )
        assert search_paths[0] == str(app_schemas)
        assert str(ConfigParserDefaults.SCHEMAS_DIRECTORY) in search_paths

    def test_the_envvar_may_name_several_schema_files(self, app_schemas, tmp_path):
        """A colon-separated list, most preferred first, like TACTUS_SCHEMAS_DIR."""
        other = tmp_path / "other"
        other.mkdir()
        search_paths = _searchpath_of_fresh_interpreter(
            TACTUS_SCHEMA_FILE=f"{app_schemas}:{other}"
        )
        assert search_paths[:2] == [str(app_schemas), str(other)]

    def test_a_relative_envvar_is_refused(self):
        """The value is forwarded to jobs, so a relative path would be a trap."""
        with pytest.raises(subprocess.CalledProcessError) as error:
            _searchpath_of_fresh_interpreter(TACTUS_SCHEMA_FILE="schemas")
        assert "not an absolute path" in error.value.stderr

    def test_the_command_line_option_exists(self, app_schemas):
        """`--schema-file` is a common option, phrased like `--config-file`."""
        args = get_args_parser().parse_args([
            "show",
            "paths",
            "--schema-file",
            str(app_schemas),
        ])
        assert args.schema_file == app_schemas


class TestSchemaPathForJobs:
    """A submitted job is told which schema files to validate its config against.

    The job parses the config again, on a compute node, in an interpreter that only
    knows its environment: without the path the submission used, it would fall back
    to the schema files of whichever tactus it found, which is how an application's
    extra sections start reading as "unknown option" far from where they were set.
    """

    def test_the_forwarded_path_is_the_one_in_effect(self):
        """It is the whole search path, in order, as a colon-separated string."""
        assert job_schema_searchpath() == ":".join(
            str(path) for path in ConfigPaths.SCHEMAS_SEARCHPATHS
        )

    def test_a_job_sees_the_schema_the_submission_chose(self, app_schemas):
        """Forwarding the resolved path reproduces it in a fresh interpreter."""
        use_schema_file(app_schemas)
        forwarded = job_schema_searchpath()
        search_paths = _searchpath_of_fresh_interpreter(TACTUS_SCHEMAS_DIR=forwarded)
        # a fresh interpreter also appends its own packaged directory, which is
        # the fallback that keeps standalone tactus working without any of this
        assert search_paths[: len(forwarded.split(":"))] == forwarded.split(":")

    def test_a_forwarded_path_still_selects_the_applications_root(self, app_schemas):
        """The root comes out of the path, so the choice survives the hop."""
        use_schema_file(app_schemas)
        script = (
            "from tactus.config_parser import main_config_schema_path;"
            "print(main_config_schema_path())"
        )
        output = subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PYTHONPATH": str(Path(tactus.__file__).parent.parent),
                "TACTUS_SCHEMAS_DIR": job_schema_searchpath(),
            },
        ).stdout
        assert output.strip() == str(app_schemas / "main_config_schema.json")

    def test_every_job_variable_an_ecflow_job_exports_is_defined_by_the_suite(
        self,
    ):
        """`TACTUS_SCHEMAS_DIR` is exported by the job script: it needs a value.

        An ecflow `%VAR%` with no matching variable is left in place, so a job that
        exports the schema path must have it defined when the suite is created.
        """
        from tactus.submission import ECFLOW_JOB_VARIABLES

        assert "TACTUS_SCHEMAS_DIR" in ECFLOW_JOB_VARIABLES


def _fragment(directory, section: str, name: str, keys: dict) -> Path:
    """Write a schema file that adds `keys` to `section`, and return its path."""
    path = Path(directory) / f"{section}+{name}_section_schema.json"
    path.write_text(json.dumps({"properties": keys}))
    return path


class TestShowingTheSchema:
    """`tactus show schemas` answers where the validation of a key came from.

    The answer is not obvious from a config: sections are resolved from a search
    path, a fragment adds keys to a section another directory owns, and some
    sections have no file of their own at all.
    """

    def test_the_owner_of_a_section_is_reported_with_its_fragments(self, tmp_path):
        """A file of tactus's own, plus a fragment of the chosen directory."""
        _fragment(tmp_path, "domain", "app", {"extra": {"type": "integer"}})
        use_schema_file(tmp_path)
        names = [Path(f).name for f in schema_provenance()["domain"]]
        assert names == ["domain_section_schema.json", "domain+app_section_schema.json"]

    def test_a_section_the_root_describes_itself_is_owned_by_the_root(self, tmp_path):
        """`general` and `suite_control` have no file of their own.

        They live in the root schema's `definitions`, which is why a fragment of
        them needs the root document to be composed as well - and why the answer to
        "where is `[general] times` validated?" is the root schema itself.
        """
        _fragment(tmp_path, "general", "app", {"extra": {"type": "integer"}})
        use_schema_file(tmp_path)
        assert [Path(f).name for f in schema_provenance()["include"]] == [
            "main_config_schema.json"
        ]
        assert [Path(f).name for f in schema_provenance()["general"]] == [
            "main_config_schema.json",
            "general+app_section_schema.json",
        ]

    def test_the_command_prints_the_path_the_root_and_the_sections(
        self, tmp_path, capsys
    ):
        """Enough to tell which schema a config was validated against."""
        _fragment(tmp_path, "domain", "app", {"extra": {"type": "integer"}})
        use_schema_file(tmp_path)
        show_schemas(None, None)
        out = capsys.readouterr().out
        assert f"Root schema: {ConfigParserDefaults.SCHEMAS_DIRECTORY}" in out
        assert f"    {tmp_path}" in out
        assert "domain+app_section_schema.json" in out
        assert "domain_section_schema.json" in out


MYAPP_SECTION = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "Myapp Section",
    "type": "object",
    "properties": {"numbers": {"type": "array", "items": {"type": "number"}}},
    "required": ["numbers"],
}


class TestAConfigThatIncludesFiles:
    """An application's sections apply to a case that includes files, too.

    A case that includes sections is composed one section at a time, and the walk
    of the search path used to belong to the other branch: the moment a case pulled
    in a file, the sections an application adds to the config space were gone from
    the schema it was validated against - silently, and only in the cases that do
    most of the real work.
    """

    @pytest.fixture(name="app")
    def fixture_app(self, tmp_path):
        """An application that knows one section of its own."""
        (tmp_path / "main_config_schema.json").write_text(json.dumps(DATE_FREE_ROOT))
        (tmp_path / "myapp_section_schema.json").write_text(json.dumps(MYAPP_SECTION))
        use_schema_file(tmp_path)
        return tmp_path

    @staticmethod
    def _case(numbers):
        """A case that includes a file of tactus's own, and uses the app's section."""
        return {
            "general": {"case": "x"},
            "include": {"macros": "include/macros.toml"},
            "myapp": {"numbers": numbers},
        }

    def test_the_section_an_application_adds_still_constrains_it(self, app):
        assert str(app) in ConfigPaths.SCHEMAS_SEARCHPATHS
        with pytest.raises(Exception, match=re.escape("myapp -> numbers -> 0")):
            ParsedConfig(self._case(["two"]), json_schema=get_main_json_schema())

    def test_a_case_that_includes_files_still_validates(self, app):
        """Including a section the search path describes is not a conflict.

        The walk leaves out the sections a case includes, because those are
        resolved from their own files below it: `macros_section_schema.json` is on
        the path and `include.macros` is in the case, and that combination has to
        stay as unremarkable as it is in every real case.
        """
        assert str(app) in ConfigPaths.SCHEMAS_SEARCHPATHS
        config = ParsedConfig(self._case([2, 3]), json_schema=get_main_json_schema())
        assert list(config["myapp.numbers"]) == [2, 3]
        assert list(config["macros.case.os_macros"]) == ["USER"]


class TestADirectoryIsSearchedOnce:
    """A directory repeated on the search path repeats what it holds."""

    def test_a_chosen_directory_already_in_a_forwarded_path_is_not_listed_twice(
        self, app_schemas
    ):
        """A job forwards the path it resolved, and may also be given a schema file.

        Both say the same thing about a directory, and a fragment read twice clashes
        with the keys it added the first time - which is reported as the application
        redefining its host, for a schema that is perfectly consistent.
        """
        path = _searchpath_of_fresh_interpreter(
            TACTUS_SCHEMAS_DIR=":".join([
                str(app_schemas),
                str(ConfigParserDefaults.SCHEMAS_DIRECTORY),
            ]),
            TACTUS_SCHEMA_FILE=str(app_schemas),
        )
        assert path.count(str(app_schemas)) == 1
        # still the one that wins where it provides something
        assert path[0] == str(app_schemas)
