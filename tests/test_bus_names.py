"""Bus and net-name helpers, ported from KiCad 9 (NET_SETTINGS::ParseBusVector,
ParseBusGroup, EscapeString/UnescapeString).  The end-to-end behaviour is
covered by the bus fixtures in test_kicad_golden.py."""

import pytest

from kigen.connectivity import (
    escape_net_name,
    is_bus_name,
    parse_bus_group,
    parse_bus_vector,
    unescape_net_name,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("D[0..3]", ("D", ["D0", "D1", "D2", "D3"])),
        ("D[3..0]", ("D", ["D0", "D1", "D2", "D3"])),  # always counted upwards
        ("LED[1..2]P", ("LED", ["LED1P", "LED2P"])),  # +, -, P, N suffixes allowed
        ("D[0..1]_N", None),  # any other suffix: not a bus
        ("DATA[a..b]", None),
        ("D[0..0]", None),
        ("D", None),
    ],
)
def test_parse_bus_vector(text, expected):
    assert parse_bus_vector(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("CTRL{CLK EN}", ("CTRL", ["CLK", "EN"])),
        ("{SPI}", ("", ["SPI"])),  # an alias, or a single member
        ("X{CLK, D[0..1]}", ("X", ["CLK", "D[0..1]"])),  # members may be vectors
        ("~{RESET}", None),  # overbar formatting, not a group
        ("PLAIN", None),
    ],
)
def test_parse_bus_group(text, expected):
    assert parse_bus_group(text) == expected


def test_is_bus_name_works_on_escaped_names():
    assert is_bus_name("D[0..7]")
    assert is_bus_name("{SPI}")
    assert not is_bus_name("A{slash}B")  # an escaped '/', not a group
    assert not is_bus_name("~{RESET}")


def test_net_name_escaping():
    assert escape_net_name("A/B\nC") == "A{slash}BC"
    assert unescape_net_name("A{slash}B") == "A/B"
