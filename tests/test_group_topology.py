"""Synthetic UIC messages through pywam's XML decoder and event receiver."""

import json
from unittest.mock import AsyncMock, Mock

import pytest

from pywam.lib.api_response import ApiResponse, api_decode
from pywam.speaker import Speaker


def message(speaker, method, body="", result="ok"):
    return api_decode(
        f"<UIC><method>{method}</method><version>1.0</version>"
        f"<speakerip>{speaker.ip}</speakerip><user_identifier>public</user_identifier>"
        f'<response result="{result}">{body}</response></UIC>'
    )


@pytest.fixture
def speakers():
    devices = [Speaker(f"192.0.2.{i}") for i in range(1, 6)]
    for i, device in enumerate(devices, 1):
        device.events.receiver(message(
            device, "MainInfo",
            f"<spkmacaddr>02:00:00:00:00:{i:02x}</spkmacaddr>"
            "<grouptype>N</grouptype><groupspknum>0</groupspknum>"
            "<groupmainip>0.0.0.0</groupmainip>"
            "<groupmainmacaddr>00:00:00:00:00:00</groupmainmacaddr>",
        ))
        device.events.receiver(message(
            device, "SpkName", f"<spkname>Room{i}</spkname>"
        ))
        assert device.attribute.is_grouped is False
        assert device.attribute.mac and device.attribute.name
        device.client.request = AsyncMock(return_value=ApiResponse())
    return devices


def roster(master, slaves, name="Rooms"):
    entries = "".join(
        f'<subspk index="{i}"><subspkip>{s.ip}</subspkip>'
        f"<subspkmacaddr>{s.attribute.mac}</subspkmacaddr></subspk>"
        for i, s in enumerate(slaves, 1)
    )
    return message(
        master, "MultispkGroup",
        f"<audiosourcemacaddr>{master.attribute.mac}</audiosourcemacaddr>"
        f"<audiosourcename>{master.attribute.name}</audiosourcename>"
        "<audiosourcetype>speaker</audiosourcetype><groupindex>1</groupindex>"
        f"<groupname>{name}</groupname><grouptype>M</grouptype>"
        f"<spknum>{len(slaves) + 1}</spknum>"
        f"<subspklistcount>{len(slaves)}</subspklistcount>"
        f"<subspklist>{entries}</subspklist>",
    )


def slave_report(slave, master, count, result="ok"):
    return message(
        slave, "MultispkGroup",
        f"<groupmainip>{master.ip}</groupmainip>"
        f"<groupmainmacaddr>{master.attribute.mac}</groupmainmacaddr>"
        "<groupindex>1</groupindex><grouptype>S</grouptype>"
        f"<spknum>{count}</spknum>", result,
    )


def report_group(master, slaves):
    master.events.receiver(roster(master, slaves))
    for slave in slaves:
        slave.events.receiver(slave_report(slave, master, len(slaves) + 1))


async def dispatch(master, after, before=(), name="Rooms"):
    """Run real grouping and matching, with no socket or final master report."""
    start = message(
        master, "MultispkGroupStartEvent",
        f"<groupname>{name}</groupname><grouptype>M</grouptype>",
    )

    async def acknowledge(request):
        master.events.receiver(start)
        client = master.client
        client._response_queue = Mock(get=AsyncMock(side_effect=[start]))
        try:
            return await client._wait_for_response(request)
        finally:
            client._response_queue = None

    master.client.request = AsyncMock(side_effect=acknowledge)
    await master.group(list(before), after, name)
    master.client.request.assert_awaited_once()
    args = master.client.request.await_args.args[0].args
    assert {v for k, v, _ in args if k == "subspkip"} == {s.ip for s in after}
    for slave in after:
        assert slave.client.request.await_args.args[0].method == "SetMultispkGroup"


def topology(device):
    a = device.attribute
    return (a.is_grouped, a.is_master, a.is_slave, a.number_of_speakers,
            a.group_name, a.master_ip, a.master_mac)


def assert_slave(slave, master, count):
    assert topology(slave) == (
        True, False, True, count, None, master.ip, master.attribute.mac
    )


async def test_final_master_report_after_start(speakers):
    master, slave = speakers[:2]
    await dispatch(master, [slave])
    assert master.attribute.is_grouped is False
    final = roster(master, [slave])
    assert final.get_key("subspklist")["subspk"]["subspkip"] == slave.ip
    master.events.receiver(final)
    assert topology(master) == (True, True, False, 2, "Rooms", None, None)


def test_slave_report_and_failed_update(speakers):
    master, slave = speakers[:2]
    slave.events.receiver(slave_report(slave, master, 2))
    assert_slave(slave, master, 2)
    slave.events.receiver(slave_report(slave, master, 5, result="ng"))
    assert_slave(slave, master, 2)


async def test_five_speakers_slaves_report_before_master(speakers):
    master, *slaves = speakers
    await dispatch(master, slaves)
    for slave in slaves:
        slave.events.receiver(slave_report(slave, master, 5))
    assert master.attribute.is_grouped is False
    final = roster(master, slaves)
    assert final.get_key("subspklistcount") == "4"
    entries = final.get_key("subspklist")["subspk"]
    assert [(e["subspkip"], e["subspkmacaddr"]) for e in entries] == [
        (s.ip, s.attribute.mac) for s in slaves
    ]
    master.events.receiver(final)
    assert topology(master) == (True, True, False, 5, "Rooms", None, None)
    for slave in slaves:
        assert_slave(slave, master, 5)


async def test_unexpected_ungroup_after_start(speakers):
    master, slave = speakers[:2]
    await dispatch(master, [slave])
    slave.events.receiver(slave_report(slave, master, 2))
    assert_slave(slave, master, 2)
    for device in (slave, master):
        device.events.receiver(message(device, "Ungroup"))
        assert topology(device) == (False, False, False, 0, "", None, None)


async def test_expand_two_to_five(speakers):
    master, *slaves = speakers
    report_group(master, slaves[:1])
    await dispatch(master, slaves, slaves[:1])
    assert master.attribute.number_of_speakers == 2
    assert_slave(slaves[0], master, 2)
    report_group(master, slaves)
    assert master.attribute.number_of_speakers == 5
    for slave in slaves:
        assert_slave(slave, master, 5)


async def test_partial_removal_five_to_three(speakers):
    master, *slaves = speakers
    report_group(master, slaves)
    kept = slaves[:2]
    for removed in slaves[2:]:
        def ungroup(request, device=removed):
            assert request.method == "SetUngroup"
            reply = message(device, "Ungroup")
            device.events.receiver(reply)
            return reply

        removed.client.request.side_effect = ungroup
    await dispatch(master, kept, slaves)
    report_group(master, kept)
    assert master.attribute.number_of_speakers == 3
    for slave in kept:
        assert_slave(slave, master, 3)
    for removed in slaves[2:]:
        removed.client.request.assert_awaited_once()
        assert removed.attribute.is_grouped is False


def test_duplicate_report_preserves_membership(speakers):
    master, *slaves = speakers
    master.events.receiver(roster(master, slaves))
    before = topology(master)
    master.events.receiver(roster(master, slaves))
    assert topology(master) == before
    assert master.attribute.number_of_speakers == 5


def test_equal_size_roster_change_reaches_state_subscribers(speakers):
    master, first, second = speakers[:3]
    changes = []
    master.events.register_subscriber(changes.append, info_level=1)
    master.events.receiver(roster(master, [first]))
    original = topology(master)
    assert master.attribute.group_roster == ((first.ip, first.attribute.mac),)
    assert master.attribute.reported_slave_count == 1
    changes.clear()
    master.events.receiver(roster(master, [second]))
    assert topology(master) == original
    assert changes == [{"group_roster": ((second.ip, second.attribute.mac),)}]


@pytest.mark.parametrize("mac", ["AA-BB-CC-DD-EE-FF", "aabbccddeeff"])
def test_preserve_reported_mac_format(speakers, mac):
    master, slave = speakers[:2]
    final = roster(master, [slave])
    final.data["subspklist"]["subspk"]["subspkmacaddr"] = mac
    master.events.receiver(final)
    assert master.attribute.group_roster[0].mac == mac


def test_duplicate_roster_does_not_notify_again(speakers):
    master, *slaves = speakers
    changes = []
    master.events.register_subscriber(changes.append, info_level=1)
    master.events.receiver(roster(master, slaves))
    master.events.receiver(roster(master, slaves))
    assert len(changes) == 1
    assert changes[0]["group_roster"] == master.attribute.group_roster


def test_roster_snapshot_is_immutable_and_detached(speakers):
    master, *slaves = speakers
    final = roster(master, slaves)
    master.events.receiver(final)
    snapshot = master.attribute.get_state_copy()
    entries = master.attribute.group_roster
    internal = master.attribute._get_int_state_copy()
    for pairs in (snapshot["group_roster"], internal["_subspklist"]):
        assert all(type(pair) is tuple for pair in pairs)
        assert json.loads(json.dumps(pairs)) == [[s.ip, s.attribute.mac] for s in slaves]
    assert snapshot["reported_slave_count"] == 4
    assert [(m.ip, m.mac) for m in entries] == [
        (s.ip, s.attribute.mac) for s in slaves
    ]
    final.data["subspklist"]["subspk"][0]["subspkip"] = "192.0.2.99"
    assert master.attribute.group_roster[0].ip == slaves[0].ip
    with pytest.raises(AttributeError):
        entries[0].ip = "192.0.2.99"
    with pytest.raises(TypeError):
        entries[0] = entries[1]
    master.events.receiver(roster(master, slaves[:2]))
    assert len(entries) == len(snapshot["group_roster"]) == 4
    assert master.attribute.group_roster == entries[:2]


@pytest.mark.parametrize("body, count, expected", [
    ("", None, None),
    ("<subspklistcount>0</subspklistcount>", 0, ()),
    ("<subspklistcount>0</subspklistcount><subspklist/>", 0, ()),
    ("<subspklistcount>2</subspklistcount>", 2, None),
    ("<subspklistcount>-1</subspklistcount>", None, None),
    ("<subspklistcount>bad</subspklistcount>", None, None),
    ("<subspklist>broken</subspklist>", None, None),
    ("<subspklist><subspk/></subspklist>", None, None),
])
def test_missing_empty_or_malformed_roster(speakers, body, count, expected):
    master, slave = speakers[:2]
    assert master.attribute.group_roster is None
    assert master.attribute.reported_slave_count is None
    master.events.receiver(roster(master, [slave]))
    master.events.receiver(message(
        master, "MultispkGroup", "<grouptype>M</grouptype><spknum>1</spknum>" + body
    ))
    assert master.attribute.group_roster == expected
    assert master.attribute.reported_slave_count == count


@pytest.mark.parametrize("field, bad", [
    ("subspkip", None), ("subspkip", "999.0.0.1"),
    ("subspkmacaddr", "invalid"), ("subspkmacaddr", {}),
])
def test_one_malformed_entry_invalidates_whole_roster(speakers, field, bad):
    master, *slaves = speakers
    final = roster(master, slaves)
    final.data["subspklist"]["subspk"][-1][field] = bad
    master.events.receiver(final)
    assert master.attribute.group_roster is None
    assert master.attribute.reported_slave_count == 4


@pytest.mark.parametrize("value, expected", [(None, None), ("bad", None), ("3", 3)])
def test_reported_count_independent_of_roster(speakers, value, expected):
    master, slave = speakers[:2]
    final = roster(master, [slave])
    if value is None:
        del final.data["subspklistcount"]
    else:
        final.data["subspklistcount"] = value
    master.events.receiver(final)
    assert master.attribute.group_roster == ((slave.ip, slave.attribute.mac),)
    assert master.attribute.reported_slave_count == expected


@pytest.mark.parametrize("method, body", [
    ("Ungroup", ""),
    ("MainInfo", "<grouptype>N</grouptype>"),
    ("MainInfo", "<grouptype>S</grouptype>"),
    ("MultispkGroup", "<grouptype>S</grouptype><spknum>2</spknum>"),
    ("MultispkGroup", ""),
])
def test_role_loss_invalidates_roster(speakers, method, body):
    master, slave = speakers[:2]
    master.events.receiver(roster(master, [slave]))
    master.events.receiver(message(master, method, body))
    assert master.attribute.group_roster is None
    assert master.attribute.reported_slave_count is None


def test_failed_and_non_roster_events_preserve_last_master_report(speakers):
    master, slave = speakers[:2]
    master.events.receiver(roster(master, [slave]))
    for event in (
        message(master, "MultispkGroup", "<grouptype>S</grouptype>", "ng"),
        message(master, "Ungroup", result="ng"),
        message(master, "MainInfo", "<grouptype>M</grouptype>"),
        message(master, "MultispkGroupStartEvent", "<grouptype>M</grouptype>"),
    ):
        master.events.receiver(event)
        assert master.attribute.group_roster == ((slave.ip, slave.attribute.mac),)
        assert master.attribute.reported_slave_count == 1


def test_malformed_total_does_not_break_state_snapshot(speakers):
    master, slave = speakers[:2]
    final = roster(master, [slave])
    final.data["spknum"] = "bad"
    master.events.receiver(final)
    state = master.attribute.get_state_copy()
    assert state["number_of_speakers"] is None
    assert state["reported_slave_count"] == 1


# Characterization only. These cases record gaps in verification at f5a52e5.
@pytest.mark.parametrize("missing", [1, 2])
async def test_characterize_silent_slaves_keep_previous_state(speakers, missing):
    master, *slaves = speakers
    await dispatch(master, slaves)
    master.events.receiver(roster(master, slaves))
    for slave in slaves[:-missing]:
        slave.events.receiver(slave_report(slave, master, 5))
        assert_slave(slave, master, 5)
    assert master.attribute.number_of_speakers == 5
    for silent in slaves[-missing:]:
        assert silent.attribute.is_grouped is False


def test_characterize_disagreement_is_not_reconciled(speakers):
    master, slave, other = speakers[:3]
    master.events.receiver(roster(master, [slave]))
    slave.events.receiver(slave_report(slave, other, 3))
    assert_slave(slave, other, 3)
    assert master.attribute.is_master is True
    assert master.attribute.number_of_speakers == 2


def test_characterize_out_of_order_slave_report_after_ungroup(speakers):
    master, slave = speakers[:2]
    late = slave_report(slave, master, 2)
    report_group(master, [slave])
    slave.events.receiver(message(slave, "Ungroup"))
    assert slave.attribute.is_grouped is False
    slave.events.receiver(late)
    assert_slave(slave, master, 2)


async def test_characterize_previous_operation_overwrites_newer_roster(speakers):
    master, *slaves = speakers
    await dispatch(master, slaves[:1], name="Old")
    old = roster(master, slaves[:1], name="Old")
    master.events.receiver(old)
    slaves[0].events.receiver(slave_report(slaves[0], master, 2))
    await dispatch(master, slaves, slaves[:1])
    report_group(master, slaves)
    assert master.attribute.number_of_speakers == 5
    master.events.receiver(old)
    assert master.attribute.number_of_speakers == 2
    assert master.attribute.group_name == "Old"
    for slave in slaves:
        assert_slave(slave, master, 5)


async def test_characterize_missing_final_master_report(speakers):
    master, *slaves = speakers
    await dispatch(master, slaves)
    for slave in slaves:
        slave.events.receiver(slave_report(slave, master, 5))
        assert_slave(slave, master, 5)
    assert master.attribute.is_grouped is False
    assert master.attribute.number_of_speakers == 0
