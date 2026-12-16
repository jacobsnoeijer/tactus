#!/usr/bin/env python3
"""Tactus: the engine an application built on it runs.

Tactus reads a config file, validates it against a schema, and runs the tasks and the
suite that config names. It is used two ways: as its own command line, and as the package
a command line of another application is built on -- which is why what a run is an
instance of is not a fact about this package. See `tactus.application` for which
application a process runs as, and `tactus.package_paths` for where the files of a
package are.
"""
