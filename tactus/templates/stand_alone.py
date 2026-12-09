"""The container a stand-alone (no scheduler) job runs.

Written out by `submission.py` as a shell script that exports what the task needs and
then runs this file, so everything a run needs to know about itself arrives in the
environment: which task, which config, which schema validated it, and -- since a task's
code is rarely in tactus itself -- which application submitted it.
"""

import os

from tactus.application import describe_run, set_application_from_environment
from tactus.config_parser import ParsedConfig, get_main_json_schema
from tactus.derived_variables import derived_variables, set_times
from tactus.eps.eps_setup import get_member_config
from tactus.host_actions import TactusHost, with_package_homes
from tactus.logs import NAMESPACE, logger
from tactus.submission import ProcessorLayout, TaskSettings
from tactus.tasks.discover_task import get_task

# The application first, before anything of it is asked for: its package is where its
# tasks and its data files are, and importing it is how it says so. A command line does
# not need this, because it started by importing the application it runs as.
set_application_from_environment()

# Tactus's own module code logs under its own name, whoever the run belongs to.
logger.enable(NAMESPACE)


def default_main(task: str, config_file: str, tactus_home: str):
    """Execute default main.

    Args:
        task (str): Task name
        config_file (str): Config file
        tactus_home(str): tactus home path
    """
    tactus_host = TactusHost().detect_tactus_host()
    logger.info("Read config from {}", config_file)
    config = ParsedConfig.from_file(
        config_file,
        json_schema=get_main_json_schema(),
        host=tactus_host,
    )
    # Get eps member specific config if a member is specified
    member_info = ""
    if config.get("task.args.use_member_stand_alone", True):
        try:
            member = int(config["general.member"])
        except KeyError:
            # This application has no members: `[general]` is its own section, and
            # `member` is not in it. Which sections exist is decided by the schema
            # a config validates against, so the shared container has to accept a
            # config that says nothing about ensembles.
            logger.debug("No member given, skipping eps setup for task {}", task)
        except (TypeError, ValueError):
            logger.debug("MEMBER is not an integer, skipping eps setup for task {}", task)
        else:
            if "eps.general.members" not in config:
                # Nothing lists the members this index could select, so there is no
                # member config to overwrite: the run has no ensembles in it. Which
                # sections a config has is decided by the schema it validates against.
                logger.debug(
                    "No members in the config, skipping eps setup for task {}", task
                )
            else:
                # Update config based on member
                logger.info("Setup EPS")
                config = get_member_config(config, member=member)
                member_info = f" for member {member}"

    config = config.copy(update=set_times(config))
    # Whichever of the two installations this run is on, its files can be named.
    config = with_package_homes(config, tactus_home)

    task_settings = TaskSettings(config).get_task_settings(task)
    processor_layout = ProcessorLayout(task_settings)
    update = derived_variables(config, processor_layout=processor_layout)
    config = config.copy(update=update)

    logger.info("Running {}{}", task, member_info)
    get_task(task, config).run()
    logger.info("Finished {}{}", task, member_info)


if __name__ == "__main__":
    logger.info("Running {}", describe_run())
    default_main(
        task=os.environ["STAND_ALONE_TASK_NAME"],
        config_file=os.environ["STAND_ALONE_TASK_CONFIG"],
        tactus_home=os.environ["STAND_ALONE_TACTUS_HOME"],
    )
