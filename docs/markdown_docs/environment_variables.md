
[![GitHub](https://img.shields.io/badge/github-%23121011.svg?style=for-the-badge&logo=github&logoColor=white)](https://github.com/ACCORD-NWP/tactus)
[![Github Pages](https://img.shields.io/badge/github%20pages-121013?style=for-the-badge&logo=github&logoColor=white)](https://ACCORD-NWP.github.io/tacus-docs/)

[![Linting](https://github.com/ACCORD-NWP/tactus/actions/workflows/linting.yaml/badge.svg)](https://github.com/ACCORD-NWP/tactus/actions/workflows/linting.yaml)
[![Tests](https://github.com/ACCORD-NWP/tactus/actions/workflows/tests.yaml/badge.svg)](https://github.com/ACCORD-NWP/tactus/actions/workflows/tests.yaml)
[![codecov](https://codecov.io/github/ACCORD-NWP/tactus/branch/develop/graph/badge.svg?token=4PRUK8DMZF)](https://codecov.io/github/ACCORD-NWP/tactus)

# Tactus environment variables

The following environment variables can be used to control various behaviour.

- TACTUS_LOGLEVEL sets the logger log level. Select e.g. between info and debug. For more options see the [loguru](https://loguru.readthedocs.io/) documentation.
- TACTUS_HOST allows to override the automatic detection of host. The host is used to pick up specific configuration settings. See e.g. `tactus show host`
- TACTUS_CONFIG_DATA_DIR sets additional search paths for config files. This is useful when using tactus as a package. To see paths in use run `tactus show paths`.
- TACTUS_CONFIG_PATH names the config file to use when the command line gives no `--config-file`. The same rule holds for any package built on tactus, under its own name: `MY_APP_CONFIG_PATH` for a package called `my_app`. Each falls back on the config that package ships, which is the config an application's own run reads when `-c` is missing, once it has registered itself with `tactus.config_parser.use_application()`.
- TACTUS_SCHEMAS_DIR sets additional search paths for schema files, i.e. for the validation of config files. A colon-separated list, most preferred first. To see paths in use run `tactus show schemas`, see also the "Schema files" doc page.
- TACTUS_SCHEMA_FILE selects the schema file, or the directory of schema files, that configs are validated against. A colon-separated list, most preferred first, and equivalent to `--schema-file`. It is set in submitted jobs to the schema search path that was in effect at submission.
- TACTUS_APPLICATION names the application a submitted job runs as, by import name, e.g. `my_app`. It is set by tactus in every job it writes, next to TACTUS_SCHEMAS_DIR, and a job answers it by importing that package: the task then logs its own name, and its config, schema files, tasks and `[platform] <package>_home` are the application's rather than tactus's. A command line does not read it, because it already knows what it is -- `my-app run` imported `my_app` and `tactus run` is tactus's own. Set it by hand only to check what a job would do.
