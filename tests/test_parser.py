"""Offline tests for collector.parser and collector.juniper_client using trimmed samples."""

from pathlib import Path

from collector.juniper_client import JuniperClient
from collector.jumphost_provider import DeviceSession
from collector.parser import parse_descriptions, parse_extensive, hostname_from_prompt

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
DESC = (SAMPLES / "descriptions_trimmed.json.txt").read_text()
EXT = (SAMPLES / "extensive_member_trimmed.json.txt").read_text()


def test_descriptions_bundle_and_logical():
    rows = parse_descriptions(DESC)
    phys = [r for r in rows if not r.is_logical]
    assert [r.name for r in phys] == ["et-0/0/0", "xe-0/1/0:0", "et-0/1/2"]
    assert phys[0].bundle == "ae21" and phys[2].bundle is None
    assert any(r.is_logical for r in rows)


def test_extensive_counters():
    row = parse_extensive(EXT)[0]
    assert row.groups["output-error-list"]["output-drops"] == 4486646
    assert row.groups["ethernet-fec-statistics"]["fec_ccw_count"] == 8812
    assert "output-drops=4486646" in row.raw_error_match


def test_missing_group_is_none():
    # ae21 sample has no FEC block -> None, not 0
    raw = EXT.replace('"ethernet-fec-statistics"', '"x-removed"')
    row = parse_extensive(raw)[0]
    assert row.groups["ethernet-fec-statistics"]["fec_ccw_count"] is None


def test_hostname_from_prompt():
    assert hostname_from_prompt(DESC) == "jnpr-klpr-01"


class FakeSession(DeviceSession):
    """Returns sample text based on the command; no network."""
    device = "jnpr-klpr-01"

    def run(self, command, timeout=None):
        if command.startswith("show interfaces descriptions"):
            return DESC
        if "extensive" in command:
            return EXT
        return "aakash.shrestha1@jnpr-klpr-01_MX960> show version"

    def close(self):
        pass


def test_client_collect():
    result = JuniperClient(FakeSession()).collect()
    assert result.hostname == "jnpr-klpr-01"
    assert len(result.interfaces) == 3
    assert result.interfaces[0].errors is not None


def test_only_filter_queries_unlisted_port():
    result = JuniperClient(FakeSession()).collect(only=['ae99'])
    assert [i.name for i in result.interfaces] == ['ae99']
    assert 'targets=1' in result.notes



def test_only_all_means_no_filter():
    result = JuniperClient(FakeSession()).collect(only=['All'])
    assert len(result.interfaces) == 3



def test_duplicate_json_keys_are_merged():
    dup = '{"interface-information":[{"physical-interface":[{"name":[{"data":"et-0/0/0"}]}],"physical-interface":[{"name":[{"data":"lo0"}]}]}]}'
    rows = parse_descriptions(dup)
    assert [r.name for r in rows] == ['et-0/0/0', 'lo0']

