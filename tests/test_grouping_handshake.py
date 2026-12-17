"""Offline regression and characterization tests for pywam 02474aa."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from pywam.lib import api_call
from pywam.lib.api_response import ApiResponse
from pywam.lib.exceptions import ApiCallTimeoutError
from pywam.speaker import Speaker

IP = "192.0.2.1"
MAC = "02:00:00:00:00:01"
START = "MultispkGroupStartEvent"
FINAL = "MultispkGroup"


@pytest.fixture
def master():
    return Speaker(IP)


@pytest.fixture
def call():
    return api_call.set_multispk_group_mainspk(
        "Room", 2, MAC, "Main", [{"ip": "192.0.2.2", "mac": "02:00:00:00:00:02"}]
    )


def event(method=START, *, ip=IP, success=True, role="M", name="Room", user="public"):
    return ApiResponse(
        method=method, speaker_ip=ip, success=success, user=user,
        data={"grouptype": role, "groupname": name},
    )


async def match(client, request, *responses):
    # Finite input makes an unexpected extra read fail immediately.
    client._response_queue = Mock(spec=asyncio.Queue)
    client._response_queue.get.side_effect = responses
    return await client._wait_for_response(request)


def test_master_factory(call):
    assert call.accept_group_start is True
    assert call.expected_response == FINAL
    assert call.user_check is False
    assert call.timeout_multiple == 3


def test_slave_factory():
    slave = api_call.set_multispk_group_subspk("Room", 2, IP, MAC)
    assert slave.accept_group_start is False
    assert slave.expected_response == ""


def test_unrelated_factory():
    assert api_call.get_volume().accept_group_start is False


async def test_master_accepts_start_before_final(master, call):
    start = event()
    assert await match(master.client, call, start, event(FINAL)) is start


@pytest.mark.parametrize("ignored", [
    pytest.param(event(success=False), id="failed"),
    pytest.param(event(ip="192.0.2.2"), id="wrong-ip"),
    pytest.param(event(role="S"), id="slave-role"),
    pytest.param(event(role="N"), id="ungrouped"),
    pytest.param(event("CurrentFunc"), id="unrelated"),
])
async def test_ignores_invalid_event_then_accepts_final(master, call, ignored):
    final = event(FINAL)
    assert await match(master.client, call, ignored, final) is final


async def test_ordinary_response_without_start(master, call):
    final = event(FINAL)
    assert await match(master.client, call, final) is final


async def test_user_checked_call_ignores_start_and_other_user(master):
    request = api_call.browse_main(0, 10)
    wrong = event("RadioList", user="other")
    right = event("RadioList", user=master.user)
    assert await match(master.client, request, event(), wrong, right) is right


async def test_characterize_wrong_group_name_is_accepted(master, call):
    wrong = event(name="Other")
    assert await match(master.client, call, wrong, event()) is wrong


async def test_characterize_replayed_start_is_accepted(master, call):
    # A previous acknowledgement delivered again during a new request.
    previous = event()
    assert await match(master.client, call, previous) is previous
    assert await match(master.client, call, previous, event()) is previous


async def test_characterize_negative_ordinary_response_matches(master, call):
    negative = event(FINAL, success=False)
    assert await match(master.client, call, negative) is negative


async def test_master_request_timeout(master, call, monkeypatch):
    client = master.client
    client.request_timeout = 5
    client._event_reader = Mock()
    client._event_writer = Mock()
    client._listening.set()
    writer = Mock(spec=asyncio.StreamWriter)
    monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(None, writer)))
    wait_for = asyncio.wait_for
    deadlines = []

    async def expire_response(awaitable, timeout):
        deadlines.append(timeout)
        # Allow connection setup, then force expiry without waiting 15 seconds.
        return await wait_for(awaitable, timeout if len(deadlines) == 1 else 0)

    monkeypatch.setattr(asyncio, "wait_for", expire_response)
    with pytest.raises(ApiCallTimeoutError, match="No response from speaker"):
        await client.request(call)
    assert deadlines == [client.connection_timeout, 15]
    assert client._response_queue is None
    writer.wait_closed.assert_awaited_once()


def group_members(master, expansion):
    slaves = [Speaker("192.0.2.2"), Speaker("192.0.2.3")]
    for index, speaker in enumerate([master, *slaves], 1):
        speaker.attribute._spkmacaddr = f"02:00:00:00:00:{index:02x}"
        speaker.attribute._spkname = f"Speaker{index}"
        speaker.attribute._groupspknum = 1
        speaker.attribute._grouptype = "N"
    if expansion:
        master.attribute._grouptype = "M"
        slaves[0].attribute._grouptype = "S"
        slaves[0].attribute._groupmainip = IP
        master.attribute._groupspknum = slaves[0].attribute._groupspknum = 2

    return slaves


@pytest.mark.parametrize("expansion", [False, True], ids=["fresh", "expand"])
async def test_group_configures_all_slaves_after_start(master, expansion):
    slaves = group_members(master, expansion)
    accepted = asyncio.Event()

    async def configure_master(request):
        start = event()
        assert await match(master.client, request, start) is start
        assert master.events.event_MultispkGroupStartEvent(start) is False
        accepted.set()
        return start

    async def configure_slave(request):
        assert accepted.is_set()
        assert request.method == "SetMultispkGroup"
        assert ("type", "sub", "str") in request.args
        return ApiResponse()

    master.client.request = AsyncMock(side_effect=configure_master)
    for slave in slaves:
        slave.client.request = AsyncMock(side_effect=configure_slave)
    await master.group(slaves[:1] if expansion else [], slaves, "Room")
    master.client.request.assert_awaited_once()
    for slave in slaves:
        slave.client.request.assert_awaited_once()
    assert master.attribute.is_grouped is expansion
    assert slaves[0].attribute.is_grouped is expansion
    assert slaves[1].attribute.is_grouped is False


async def test_remove_last_slave_ungroups_slave_then_master(master):
    slave = group_members(master, True)[0]
    order = []

    async def ungroup_slave(request):
        order.append(("slave", request.method))
        return event("Ungroup")

    async def ungroup_master(request):
        order.append(("master", request.method))
        return event("Ungroup")

    slave.client.request = AsyncMock(side_effect=ungroup_slave)
    master.client.request = AsyncMock(side_effect=ungroup_master)
    await master.group([slave], [])
    assert order == [("slave", "SetUngroup"), ("master", "SetUngroup")]


async def test_master_timeout_prevents_slave_configuration(master):
    slaves = group_members(master, False)
    master.client.request = AsyncMock(side_effect=ApiCallTimeoutError("timeout"))
    for slave in slaves:
        slave.client.request = AsyncMock()
    with pytest.raises(ApiCallTimeoutError):
        await master.group([], slaves)
    for slave in slaves:
        slave.client.request.assert_not_awaited()


async def test_one_slave_connection_failure_propagates(master):
    slaves = group_members(master, False)
    master.client.request = AsyncMock(return_value=event())
    slaves[0].client.request = AsyncMock(return_value=ApiResponse())
    slaves[1].client.request = AsyncMock(side_effect=ConnectionError("offline"))
    with pytest.raises(ConnectionError, match="offline"):
        await master.group([], slaves)
    slaves[0].client.request.assert_awaited_once()
    slaves[1].client.request.assert_awaited_once()
