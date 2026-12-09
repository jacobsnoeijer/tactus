# Schema files

The config file of a case is validated against a JSON schema before tactus does
anything with it. This page describes where those schema files come from, and how
to supply your own.

## The schema search path

Schema files are looked for in a list of directories, most preferred first. Each
config section is taken from the first directory in the path that describes it,
so a directory can add sections of its own and replace the description of a
section it ships, while everything else keeps coming from tactus.

The packaged directory, `tactus/data/config_files/config_file_schemas`, is always
last in the path: tactus can always validate a tactus config. Two ways of
extending the path look the same as the ones for config files:

| How | Effect |
| --- | --- |
| `TACTUS_SCHEMAS_DIR=/a:/b` | Prepend directories, most preferred first |
| `--schema-file /a/main_config_schema.json`, or a directory | Put that directory first |
| `TACTUS_SCHEMA_FILE=/a:/b` | Same as `--schema-file`, for jobs and scripts |

`--schema-file` is the option to reach for when an application, or a set of
experimental keys, lives somewhere else than where tactus would look. Paths have
to be absolute: a submitted job is handed the resolved path, and a relative one
would mean something different on a compute node.

Run `tactus show schemas` to see what is in effect: the root schema in use, the
search path in order, and which file describes each section.

## The files in a schema directory

| File | Role |
| --- | --- |
| `main_config_schema.json` | The root: which sections exist, and what the rest of the config looks like |
| `<section>_section_schema.json` | Describes one section, e.g. `domain_section_schema.json` |
| `<section>+<name>_section_schema.json` | Adds keys to a section described elsewhere |
| anything else | Not a schema file, ignored |

A root schema only has to name the sections it cares about: sections provided by
a file anywhere in the path are added to it automatically. That is the whole
opt-in, in both directions - tactus does not need to know about a directory that
is in front of it, and a directory in front of tactus does not need to describe
the ~30 sections of a weather model.

### Fragments

A fragment adds keys to a section it does not own, which is what you want when a
package on top of tactus needs one or two options in a section that already
exists:

```json
{
  "properties": {
    "my_option": { "type": "integer", "default": 1 }
  }
}
```

A fragment may also say what a key that *is* already there defaults to, and how it
is described. That is the difference between a tool and an application: tactus
knows a config has a `[submission] bindir`, only the application knows where its
own binaries end up. Myapp's whole `[submission]` fragment is these two lines:

```json
{
  "properties": {
    "bindir": { "default": "@INSTALL_DIR@/@CYCLE@/@COMPILER@/R64/@IAL_VERSION@/bin" },
    "bindir_gl": { "default": "@INSTALL_DIR@/gl/@COMPILER@/@GL_VERSION@/bin/" }
  }
}
```

What a fragment may not do is change what a key *accepts*: `type`, `enum`,
`format`, `required` and the rest decide validity, which is what the code that
reads the key and the schema that owns it agree on. A fragment that describes an
existing key with anything besides a default, a description or a title is refused,
and so is one that adds a key another fragment already added - tactus does not
start, with a `ConflictingValidationSchemasError` naming both files. A fragment of
a section nothing describes gives the same error, which is almost always a typo in
the file name. To change what a key accepts, ship a `<section>_section_schema.json`
of your own instead: being earlier in the path, it wins over the one in tactus.
Own a section that way and you take on keeping it in step with tactus's changes.

The order the layers are read in is what makes an override an override: fragments
first, the section's own schema last, because a default is applied by the first
schema that states one. `tactus doc config` folds those layers back into one
description of the section before it generates anything, so the documentation of a
fragmented key shows the application's default and wording once, under the anchor
the rest of the documentation links to.

## Giving your own root schema

An application built on tactus can describe its config space entirely with a root
schema of its own, in its own package directory:

```
myapp/data/config_files/config_file_schemas/main_config_schema.json
```

Tactus finds that directory once the application registers its package, which is
one line in `myapp/__init__.py`:

```python
from tactus.config_parser import use_application

MYAPP = use_application("myapp")
```

That call puts the application's data and its schema files in front of tactus's own
copies, and says that this process runs as `myapp` - see the "Building an application
on tactus" doc page for what follows from that, including how a submitted job learns it.
It returns where everything is - `MYAPP.SCHEMAS_DIRECTORY`, `MYAPP.CONFIG_PATH` and the
rest, derived from the layout shown above rather than spelled out again. A package that
only contributes schema files, without claiming the run, calls `use_package` instead; a
run of an application that is not imported, and anyone trying a directory out, says the
same thing with `--schema-file` or `TACTUS_SCHEMA_FILE`.

A config validated with it needs no dates, no domain and no other weather-model
concept, and the application's users get its keys validated on the compute nodes
as well, because the schema search path is forwarded to jobs. Sections of tactus
stay available to such a config - the schema is permissive about what tactus
provides, exactly as it is when only tactus is installed.
