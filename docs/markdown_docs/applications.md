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


## Commands of your own

A command that is yours and not tactus's goes in a file that is yours and not tactus's:
`my_app/argparse_wrapper.py`, named after tactus's own module for the command line, and
holding one function called `add_commands`. Tactus looks for that name when it builds the
command line of a run, so the entry point in `my_app/__main__.py` stays the one line it
was and says nothing about commands:

```python
# my_app/argparse_wrapper.py
from tactus.argparse_wrapper import get_common_parser


def add_commands(parser, commands):
    """Put this application's commands on the parser tactus finished building."""
    parser_sum = commands.add_parser(
        "sum",
        help="Add the numbers of a case",
        parents=[get_common_parser()],
    )
    parser_sum.set_defaults(run_command=log_total)
```

`add_commands` is called last, on a parser that is already what `my-app --help` shows, and
that is what makes it more than a place to add a command: `subparsers_of` gives the
commands of any parser, including one's own, so `my-app show numbers` can be added beside
tactus's `show config`, and a default of a command tactus wrote can be changed. The
`parents=[get_common_parser()]` is what gives the command the arguments every tactus
command takes, `-c` among them.

An application that ships no such file adds no commands, which is the common case. One that
ships the file and not the function is told about: the name is the whole arrangement, and a
command line that quietly lost a command is the worst thing it can do.

What the application does not write is the rest of the plumbing. A command function is
called as `run_command(args=args, config=config)`, with the config already read,
host-detected and validated against *the application's* schema - which is why the command
of an application can assume its own sections are in there. A command that should run
without a config at all, as tactus's `test` does, says so with
`set_defaults(standalone_command=True)` and is called with `args`. `adder` is the
whole of it: one file, one function, and no argument parser.

## Defaults of your own

An application's config space is its schema files, and its defaults are the part of them an
application is most likely to disagree about: tactus knows a `[submission]` section has a
`bindir`, only the application knows where its own binaries end up. Rather than copy
tactus's `submission_section_schema.json` and keep it in step by hand, a fragment of that
section says the two lines it cares about:

```json
{
  "properties": {
    "bindir": { "default": "@INSTALL_DIR@/@CYCLE@/@COMPILER@/R64/@IAL_VERSION@/bin" }
  }
}
```

at `data/config_files/config_file_schemas/submission+my_app_section_schema.json`. A default
so stated is what a config that does not mention the key gets, and what `my-app doc config`
documents. A fragment may reword a key it re-defaults (`description`, `title`) and add keys
of its own, and it may not change what a key accepts - `type`, `enum` and the rest stay
with the file that owns the section, and a fragment that tries is refused before the run
starts. The Schema files page has the rule and the reasons.
