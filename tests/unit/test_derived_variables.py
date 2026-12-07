#!/usr/bin/env python3
"""Unit tests for the derived_types generation module."""

import re

import pytest

from tactus.config_parser import ParsedConfig
from tactus.derived_variables import derived_variables, set_times


@pytest.fixture(params=["2026-06-11T00:00:00Z", "-P1D", "PT1H"])
def start(request):
    return request.param


def test_a_config_without_a_times_section_has_none_to_set(default_config):
    """`set_times` completes dates, and an application may have none.

    The stand-alone and ecflow containers call this before the task runs, and those
    containers serve every application built on tactus. Which sections a config has
    is decided by the schema it is validated against, so a container must not assume
    `[general.times]` is in it: a task that adds two numbers has no dates to derive.
    """
    raw = default_config.dict()
    raw["general"].pop("times")
    assert set_times(ParsedConfig(raw, json_schema={})) == {}


def test_a_config_without_a_domain_has_nothing_to_derive(default_config):
    """The same for `[domain]`: a grid, levels and boundaries are an application's.

    `derived_variables` is called by both containers before a task runs, and every
    variable it derives is computed from a geometry - so the absence of one says
    there is no geometry in this run, rather than being a missing key.
    """
    raw = default_config.dict()
    raw.pop("domain")
    assert derived_variables(ParsedConfig(raw, json_schema={})) == {}


def test_set_times_varying_start(default_config, start):
    config = default_config.copy(
        update={"general": {"times": {"end": "P1D", "start": start}}}
    )
    config = set_times(config)


def test_set_end_less_than_start_aborts(default_config):
    config = default_config.copy(
        update={
            "general": {
                "times": {"end": "2026-06-06T00:00:00Z", "start": "2026-06-07T00:00:00Z"}
            }
        }
    )
    with pytest.raises(ValueError, match=re.escape("cannot be larger than")):
        config = set_times(config)


def test_set_negative_end_aborts(default_config):
    config = default_config.copy(update={"general": {"times": {"end": "-P1D"}}})
    with pytest.raises(
        ValueError, match=re.escape("cannot be larger than general.times.end")
    ):
        config = set_times(config)


@pytest.fixture(scope="module")
def test_config(default_config):
    return default_config.copy(update=set_times(default_config)).copy(
        update={"domain": {"nimax": 49, "njmax": 69}}
    )


@pytest.fixture(params=["linear", "quadratic", "cubic"])
def set_trunc(request):
    return request.param


@pytest.fixture(params=["linear", "quadratic", "cubic"])
def set_trunc_oro(request):
    return request.param


@pytest.fixture(params=["truncation", "spectral"])
def smoothing_method(request):
    return request.param


def test_truncation_settings(test_config, set_trunc, set_trunc_oro, smoothing_method):
    nsmax_map = {"linear": 39, "quadratic": 26, "cubic": 19}
    nmsmax_map = {"linear": 29, "quadratic": 19, "cubic": 14}
    xtrunc_map = {"linear": 2, "quadratic": 3, "cubic": 4}

    if smoothing_method == "spectral":
        lspsmoro_map = test_config["domain.spectral_smoothing_by_gridtype"]
        truth = {
            "lspsmoro": lspsmoro_map[set_trunc],
            "nsmax": nsmax_map[set_trunc],
            "nsmax_oro": nsmax_map[set_trunc],
            "nmsmax": nmsmax_map[set_trunc],
            "nmsmax_oro": nmsmax_map[set_trunc],
            "xtrunc": xtrunc_map[set_trunc],
        }
    elif smoothing_method == "truncation":
        truth = {
            "lspsmoro": False,
            "nsmax": nsmax_map[set_trunc],
            "nsmax_oro": nsmax_map[set_trunc_oro],
            "nmsmax": nmsmax_map[set_trunc],
            "nmsmax_oro": nmsmax_map[set_trunc_oro],
            "xtrunc": xtrunc_map[set_trunc],
        }
    else:
        raise NotImplementedError(
            f"Test for orographic_smoothing_method={smoothing_method} is not implemented"
        )

    config = test_config.copy(
        update={
            "domain": {
                "gridtype": set_trunc,
                "gridtype_oro": set_trunc_oro,
                "orographic_smoothing_method": smoothing_method,
            }
        }
    )

    update = derived_variables(config)

    subset = {
        "lspsmoro": update["domain"]["lspsmoro"],
        "nsmax": update["domain"]["nsmax"],
        "nmsmax": update["domain"]["nmsmax"],
        "nsmax_oro": update["domain"]["nsmax_oro"],
        "nmsmax_oro": update["domain"]["nmsmax_oro"],
        "xtrunc": update["domain"]["xtrunc"],
    }

    assert subset == truth
