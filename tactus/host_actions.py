#!/usr/bin/env python3
"""Handle host detection."""

import os
import re
import socket
import time
from dataclasses import dataclass

import yaml

from .application import application
from .config_parser import TACTUS_PATHS, ConfigPaths
from .logs import logger
from .os_utils import ping
from .toolbox import Platform


def _as_list(patterns):
    """Return a pattern or a list of patterns as a list.

    Args:
        patterns (str|list|tuple): One regex or a sequence of regexes

    Returns:
        (list): List of regexes

    Raises:
        TypeError: If patterns is neither a string nor a list/tuple of strings
    """
    if isinstance(patterns, str):
        return [patterns]
    if isinstance(patterns, (list, tuple)) and all(isinstance(p, str) for p in patterns):
        return list(patterns)
    raise TypeError(f"Expected a regex or a list of regexes, got {patterns!r}")


class TactusHost:
    """TactusHost object."""

    def __init__(self, known_hosts=None, known_hosts_file=None):
        """Constructs the TactusHost object."""
        self.known_hosts = self._load_known_hosts(
            known_hosts=known_hosts, known_hosts_file=known_hosts_file
        )
        # An empty TACTUS_HOST is treated as not set
        self.tactus_host = os.getenv("TACTUS_HOST") or None
        self.hostname = socket.gethostname()

    @property
    def available_hosts(self):
        """List of the known host names."""
        return list(self.known_hosts)

    @property
    def default_host(self):
        """The fallback host, i.e. the first known host (None if there are none)."""
        return next(iter(self.known_hosts), None)

    @staticmethod
    def _load_known_hosts(known_hosts=None, known_hosts_file=None):
        """Loads the known_hosts config.

        Args:
            known_hosts (dict, optional): Known hosts dict. Defaults to None
            known_hosts_file (str, optional): Known hosts file. Defaults to None

        Returns:
            known_host (dict): Known hosts config

        Raises:
            RuntimeError: No host identifiers loaded
        """
        source = "the given known_hosts"
        if known_hosts is None:
            if known_hosts_file is None:
                known_hosts_file = ConfigPaths.path_from_subpath("known_hosts.yml")
            source = known_hosts_file
            with open(known_hosts_file, "rb") as infile:
                known_hosts = yaml.safe_load(infile)

        if not known_hosts:
            raise RuntimeError(f"No hosts available in {source}")
        if not isinstance(known_hosts, dict):
            raise RuntimeError(f"Known hosts in {source} must be a mapping")

        return known_hosts

    def _detect_by_hostname(self, hostname_pattern):
        """Detect tactus host by hostname regex.

        Args:
            hostname_pattern(list|str) : hostname regex(es) to match

        Returns:
            (boolean): Match or not

        """
        return any(re.match(x, self.hostname) for x in _as_list(hostname_pattern))

    def _detect_by_env(self, env_variable):
        """Detect tactus host by environment variable regex.

        Args:
            env_variable(dict) : Environment variables to search for

        Returns:
            (boolean): True if any of the variables matches

        Raises:
            TypeError: If env_variable is not a mapping

        """
        if not isinstance(env_variable, dict):
            raise TypeError(f"env rule must be a mapping, got {env_variable!r}")

        for var, value in env_variable.items():
            env_value = os.environ.get(var)
            if env_value is not None and any(
                re.match(x, env_value) for x in _as_list(value)
            ):
                return True

        return False

    def _matched_rules(self, rules):
        """Return the detection methods of a host whose rules match.

        Args:
            rules (dict): Detection rules for one host, {method: pattern}

        Returns:
            (list): The methods that matched

        Raises:
            RuntimeError: Unknown detection method
        """
        matched = []
        for method, pattern in rules.items():
            detect = getattr(self, f"_detect_by_{method}", None)
            if detect is None:
                raise RuntimeError(f"No tactus-host detection using {method}")
            if detect(pattern):
                matched.append(method)
        return matched

    def detect_tactus_host(self, use_default=True):
        """Detect tactus host by matching various properties.

        First check self.tactus_host as set by os.getenv("TACTUS_HOST"),
        second use the defined hosts in known_hosts.yml. A host is detected
        when all of its rules match. If no host matches, return the first
        host defined in known_hosts.yml (or None if use_default is False).

        Args:
            use_default (boolean, optional): Flag to return default host if host not found

        Returns:
            tactus_host (str): mapped hostname

        Raises:
            RuntimeError: Ambiguous or incomplete matches
        """
        if self.tactus_host is not None:
            return self.tactus_host

        logger.debug("hostname={}", self.hostname)
        complete = []
        partial = {}
        for host, rules in self.known_hosts.items():
            matched = self._matched_rules(rules)
            if len(matched) == len(rules):
                complete.append(host)
            elif matched:
                partial[host] = matched

        if len(complete) > 1:
            raise RuntimeError(f"Ambiguous matches: {complete}")

        if len(complete) == 1:
            host = complete[0]
            if partial:
                logger.debug("Ignoring partial matches {}, using {}", partial, host)
            logger.debug("tactus-host detected: {}", host)
            return host

        if partial:
            for host, matched in partial.items():
                logger.error(
                    "Host {} matched {} but not all rules: {}",
                    host,
                    matched,
                    self.known_hosts[host],
                )
            raise RuntimeError(f"Incomplete match for {list(partial)}")

        return self._catch_no_detected_host(use_default)

    def _catch_no_detected_host(self, use_default):
        """Return the fallback when no host is detected.

        Args:
            use_default (boolean): Return the default host instead of None

        Returns:
            (str|None): The default host or None
        """
        host = self.default_host if use_default else None
        logger.info("No tactus-host detected from {}, use {}", self.hostname, host)
        return host


#: What a config writes when it means "the installation, wherever this run finds it".
#: `platform.tactus_home` defaults to it in tactus's host files, and so does the entry
#: for an application's own, so both are filled in by `with_package_homes`.
SYSTEM_HOME = "set-by-the-system"


def set_tactus_home(config, tactus_home=None):
    """Where tactus's own files are, as this config wants them recorded.

    Args:
        config (ParsedConfig): Parsed config file contents.
        tactus_home (str): Externally set tactus_home, which wins over the config.

    Returns:
        str: The directory to address the files shipped with tactus from.
    """
    if tactus_home is not None:
        return tactus_home

    try:
        tactus_home_from_config = config["platform.tactus_home"]
    except KeyError:
        tactus_home_from_config = SYSTEM_HOME

    if tactus_home_from_config != SYSTEM_HOME:
        return tactus_home_from_config
    # Tactus's own installation, not the application's: this is the home that
    # addresses the files shipped *with tactus*, which an application run uses too.
    return str(TACTUS_PATHS.PACKAGE_DIRECTORY)


def package_home_keys(prefix: str = ""):
    """The config keys naming an installation, one per package whose files this run needs.

    Tactus's own, always: it is where the task containers and the aux scripts live. And in
    a run that belongs to an application, the application's too, because that is where its
    tasks and its data are. `<prefix><package>_home` is how a data file tells the two
    apart: `@TACTUS_HOME@` and `@MY_APP_HOME@`.

    Args:
        prefix (str): Section to name the keys for, e.g. `ecf_` for `[scheduler.ecfvars]`.

    Returns:
        list: One key per installation, tactus's first.
    """
    keys = [f"{prefix}tactus_home"]
    app = application()
    key = f"{prefix}{app.PACKAGE_NAME.replace('-', '_')}_home"
    return keys if key == keys[0] else [*keys, key]


def with_package_homes(config, tactus_home=None):
    """Return a copy of `config` saying where the files of each package in this run are.

    `[platform]` gets an entry for every installation whose files a config may have to
    name: `tactus_home`, always, and `<application>_home` in a run that belongs to an
    application. Each becomes a macro of the same name in capitals, which is how a data
    file says which installation it means: `@MY_APP_HOME@` in one of the application's
    files is its `data`, and `@TACTUS_HOME@` on the next line is still tactus's.

    A home the config sets to anything but the sentinel is left alone, so naming the
    installation is what every run gets for free and pointing one somewhere else is what a
    config can still do.

    Args:
        config (ParsedConfig): Parsed config file contents.
        tactus_home (str, optional): Override for tactus's own, e.g. from `--tactus-home`.

    Returns:
        ParsedConfig: `config` with `[platform]` updated.
    """
    homes = {"tactus_home": set_tactus_home(config, tactus_home)}
    app = application()
    for key in package_home_keys():
        if key not in homes and config.get(f"platform.{key}", SYSTEM_HOME) == SYSTEM_HOME:
            homes[key] = str(app.PACKAGE_DIRECTORY)
    return config.copy(update={"platform": homes})


def with_ecf_homes(config):
    """Return a copy of `config` with each installation's ecflow home settled.

    The home a suite is told is not always the one the submitting client sees: on hosts
    that mount a directory differently for the ecflow server, a host file writes
    `strip_off_mount_path('@TACTUS_HOME@',)` and means it to be *evaluated*, not only
    substituted. That question is about each package the suite has files of, so it
    of all of them here rather than of tactus alone.

    Args:
        config (ParsedConfig): Parsed config file contents.

    Returns:
        ParsedConfig: `config` with `[scheduler.ecfvars]` updated.
    """
    ecfvars = {}
    for key in package_home_keys(prefix="ecf_"):
        value = config.get(f"scheduler.ecfvars.{key}", None)
        if value is not None:
            ecfvars[key] = str(
                Platform(config).evaluate(value, object_="tactus.os_utils")
            )
    if not ecfvars:
        # A run whose config has no scheduler has no home to settle, and this must not be
        # the reason one appears: which sections exist is the schema's business.
        return config
    return config.copy(update={"scheduler": {"ecfvars": ecfvars}})


class HostNotFoundError(ValueError):
    """Custom exception."""


class AmbigiousHostError(ValueError):
    """Custom exception."""


@dataclass
class SelectHost:
    """Class for the host selection."""

    @staticmethod
    def _select_host_from_list(hosts, tries=3, delay=1):
        """Set ecf_host from list of options.

           Try to ping server tries times before giving up.

        Arguments:
            hosts (list): list of host options
            tries (int): number of times to try to find a host
            delay (int): number of seconds to wait between each try

        Returns:
            host (str): Selected host

        Raises:
            HostNotFoundError: In case no host is found
            AmbigiousHostError: In case more than one host is found
        """
        hosts = [host.strip() for host in hosts]
        for ntry in range(1, tries + 1):
            found_hosts = [host for host in hosts if ping(host)]

            if len(found_hosts) == 1:
                return found_hosts[0]

            if len(found_hosts) > 1:
                msg = f"Ambigious host selection:{','.join(found_hosts)}"
                logger.error(msg)
                raise AmbigiousHostError(msg)

            if hosts and ntry < tries:
                time.sleep(delay)

        msg = f"No host found, tried:{','.join(hosts)}"
        logger.error(msg)
        raise HostNotFoundError(msg)
