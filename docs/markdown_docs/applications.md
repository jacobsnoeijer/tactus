# Building an application on tactus

Tactus is also the engine of another package's command line: a package that runs its tasks, reads its configs and submits its jobs through tactus. The examples here call one `my_app`, and `adder` the small one that adds two numbers and contributes a single command. Such a package is an *application*: it has its own tasks, its own config files and its own name on a log line, and it is not a copy of tactus.

An application says two things about itself, both from its own package:

```python
# my_app/__init__.py
from tactus.config_parser import use_application

use_application("my_app")
```

```python
# my_app/__main__.py
"""Run `python -m my_app` and the `my-app` command."""

from tactus.__main__ import main_for

main = main_for("my_app")
```

That is all of it. `use_application` registers the package's `data` and schema files ahead of tactus's copies and says that this process runs as `my_app`; `main_for` is tactus's own command line, with the name of the run filled in from whichever package claimed the process. A `pyproject.toml` entry point then looks like `my-app = "my_app.__main__:main"`.

## What that buys the run

- **The name.** `my-app --version`, the banner a run opens with and `my-app run --help` all say `my_app`, not tactus. A task's log opens `Running my_app v1.2.0 (tactus v1.5.0)`, because the one question a failed task on a compute node raises is which of the two it failed in.
- **The config.** Without `-c`, a run reads the config its own package ships, at `my_app/data/config_files/config.toml`; `MY_APP_CONFIG_PATH` names a different one. The variable is named after the package, so an application never has to borrow tactus's name or set anything up to get its own config read.
- **The schema.** `data/config_files/config_file_schemas` is searched first, so a config is validated against *the application's* root schema: sections tactus does not know about are allowed, and NWP ideas the application does not use are not required. See the "Schema files" doc page.
- **The tasks.** `my_app/tasks/` is searched like tactus's own, and a config names them the same way.
- **The files.** `[platform]` gets a home for each installation the run is made of: `tactus_home` for the engine, `my_app_home` for the application. Those are what `@TACTUS_HOME@` and `@MY_APP_HOME@` expand to, so a config can address a data file of either one, and they stay two different directories.
- **The jobs.** Tactus ships one set of job containers and tells every job which application submitted it, through `TACTUS_APPLICATION`. An application does not need its own copies of the containers, and a job of `my_app` runs `my_app`'s tasks and logs as `my_app`.

## Plug-in or application?

A package that contributes tasks and schema files but has no opinion about the command line is a *plug-in*, and registers with `use_package` instead. The difference is the claim on the run, and it is only a difference for a process nobody named: a plug-in's files are searched and a plug-in renames nothing, so a job a plug-in's code contributes still runs as the application that submitted it -- or as tactus, when nothing was submitted. `TACTUS_APPLICATION` is the exception, and it is deliberate: a job is told whose it is, so a package that the variable names becomes the application of that job even when its own import only said `use_package`. A run that was started as `my-app` never has that question, and for it the two functions still differ by the claim.
