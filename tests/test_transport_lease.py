"""Временная передача транспорта при работающем координаторе HA."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests._fakes import build_coordinator, make_state, make_track


@pytest.fixture
async def coord():
    coordinator = build_coordinator()
    client = coordinator.client
    client.connect = AsyncMock(side_effect=client.disconnected.clear)
    client.close = AsyncMock(side_effect=client.disconnected.set)
    client.start_listening = lambda: None
    client.get_state = AsyncMock(return_value=make_state(volume=23))
    client.get_metadata = AsyncMock(return_value=make_track())
    client.get_paired_bt_devices = AsyncMock(return_value=[])
    coordinator._probe_hw_capabilities = AsyncMock()
    coordinator._maybe_fetch_lyrics = lambda: None
    coordinator._queue_listening = lambda track: None
    coordinator.hass.async_create_background_task = asyncio.create_task
    await coordinator.async_start()
    await asyncio.sleep(0)  # supervisor вошёл в ожидание keep-alive
    try:
        yield coordinator
    finally:
        await coordinator.async_stop()


async def test_lease_closes_socket_and_preserves_cached_state(coord):
    client = coord.client
    original = coord._supervisor_task
    state, track = coord.state, coord.track
    stopped = asyncio.Event()
    coord.async_add_stop_listener(stopped.set)
    async with coord.async_transport_lease():
        assert original.done()
        assert client.disconnected.is_set()
        assert coord.entry.runtime_data is coord
        assert coord.connected
        client.get_state.reset_mock()
        assert await coord._async_update_data() == {"state": state, "track": track}
        client.get_state.assert_not_awaited()
        with pytest.raises(RuntimeError):
            await coord.async_execute("pause")
        with pytest.raises(RuntimeError):
            await coord.async_bluetooth("status")
    assert not stopped.is_set()
    await asyncio.sleep(0)
    assert client.connect.await_count == 2
    assert not client.disconnected.is_set()


async def test_cancelled_waiter_never_takes_another_borrowers_lease(coord):
    entered = asyncio.Event()

    lease = coord.async_transport_lease

    async def borrow():
        async with lease():
            entered.set()

    async with coord.async_transport_lease():
        cancelled = asyncio.create_task(borrow())
        waiting = asyncio.create_task(borrow())
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert not entered.is_set()
        assert coord.client.connect.await_count == 1
    await waiting
    assert entered.is_set()


@pytest.mark.parametrize("unload", [False, True])
async def test_repeated_cancellation_joins_pending_close(coord, unload):
    closing, finish_close, entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    disconnected = coord.client.disconnected

    async def close():
        closing.set()
        await finish_close.wait()
        disconnected.set()

    lease = coord.async_transport_lease

    async def borrow():
        async with lease():
            entered.set()

    coord.client.close = close
    borrower = asyncio.create_task(borrow())
    try:
        async with asyncio.timeout(2):
            await closing.wait()
            borrower.cancel()
            await asyncio.sleep(0)
            borrower.cancel()
            await asyncio.sleep(0)
            assert not borrower.done()
            stopping = asyncio.create_task(coord.async_stop()) if unload else None
            await asyncio.sleep(0)
            finish_close.set()
            with pytest.raises(asyncio.CancelledError):
                await borrower
            if stopping:
                await stopping
    finally:
        finish_close.set()
    assert not entered.is_set()
    await asyncio.sleep(0)
    assert coord.client.connect.await_count == (1 if unload else 2)


@pytest.mark.parametrize("cancel_stop", [False, True])
async def test_unload_waits_for_lease_before_permitting_reload(coord, cancel_stop):
    lease = coord.async_transport_lease

    async def borrow():
        async with lease():
            pytest.fail("аренда выгруженного координатора")

    flushed = asyncio.Event()
    coord.lyrics.async_flush = AsyncMock(side_effect=flushed.set)
    async with coord.async_transport_lease():
        waiting = asyncio.create_task(borrow())
        stopping = asyncio.create_task(coord.async_stop())
        async with asyncio.timeout(2):
            await flushed.wait()
        if cancel_stop:
            for _ in range(2):
                stopping.cancel()
                await asyncio.sleep(0)
        assert not stopping.done(), "HA может начать reload во время активной аренды"
    if cancel_stop:
        with pytest.raises(asyncio.CancelledError):
            await stopping
    else:
        await stopping
    with pytest.raises(RuntimeError):
        await waiting
    await asyncio.sleep(0)
    assert coord.client.connect.await_count == 1


@pytest.mark.parametrize("cancel", [True, False])
async def test_release_restores_supervisor_even_when_offline(coord, cancel):
    entered, attempted = asyncio.Event(), asyncio.Event()

    async def offline():
        attempted.set()
        raise OSError("offline")

    lease = coord.async_transport_lease

    async def borrow():
        async with lease():
            entered.set()
            if cancel:
                await asyncio.Future()
            return "finished"

    coord.client.connect.side_effect = offline
    borrower = asyncio.create_task(borrow())
    async with asyncio.timeout(2):
        await entered.wait()
        if cancel:
            borrower.cancel()
            with pytest.raises(asyncio.CancelledError):
                await borrower
        else:
            assert await borrower == "finished"
        await attempted.wait()
    assert not coord._supervisor_task.done()


async def test_handoff_waits_for_inflight_poll_and_skips_new_polls(coord):
    polling, finish_poll, entered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def poll(*, notify):
        assert not polling.is_set(), "второй опрос во время передачи транспорта"
        polling.set()
        await finish_poll.wait()

    lease = coord.async_transport_lease

    async def borrow():
        async with lease():
            entered.set()

    coord._refresh_state_and_track = poll
    async with asyncio.timeout(2):
        active_poll = asyncio.create_task(coord._async_update_data())
        await polling.wait()
        borrower = asyncio.create_task(borrow())
        await asyncio.sleep(0)
        try:
            assert await coord._async_update_data() == {"state": coord.state, "track": coord.track}
            assert not entered.is_set()
        finally:
            finish_poll.set()
        await active_poll
        await borrower
    assert entered.is_set()


async def test_shared_channel_preserves_native_poll_and_socket(coord):
    from types import SimpleNamespace

    channel = SimpleNamespace(close=AsyncMock())
    coord.client.open_raw_channel = lambda: channel
    connections = coord.client.connect.await_count
    async with coord.async_cast_channel() as active:
        assert active is channel
        assert not coord._transport_paused
        coord.client.get_state.reset_mock()
        await coord._async_update_data()
        coord.client.get_state.assert_awaited_once()
        assert not coord.client.disconnected.is_set()
    channel.close.assert_awaited_once()
    assert coord.client.connect.await_count == connections


async def test_legacy_lease_waits_until_shared_channel_is_closed(coord):
    from types import SimpleNamespace

    channel = SimpleNamespace(close=AsyncMock())
    coord.client.open_raw_channel = lambda: channel
    entered = asyncio.Event()

    async def borrow():
        async with coord.async_transport_lease():
            entered.set()

    async with coord.async_cast_channel():
        borrower = asyncio.create_task(borrow())
        await asyncio.sleep(0)
        assert not entered.is_set()
    await borrower
    assert entered.is_set()


async def test_cancelled_shared_owner_closes_logical_channel_only(coord):
    from types import SimpleNamespace

    entered = asyncio.Event()
    channel = SimpleNamespace(close=AsyncMock())
    coord.client.open_raw_channel = lambda: channel
    supervisor = coord._supervisor_task

    async def borrow():
        async with coord.async_cast_channel():
            entered.set()
            await asyncio.Event().wait()

    borrower = asyncio.create_task(borrow())
    await entered.wait()
    borrower.cancel()
    with pytest.raises(asyncio.CancelledError):
        await borrower
    channel.close.assert_awaited_once()
    assert supervisor is coord._supervisor_task
    assert not coord.client.disconnected.is_set()


async def test_stopped_coordinator_refuses_shared_channel(coord):
    await coord.async_stop()
    with pytest.raises(RuntimeError):
        async with coord.async_cast_channel():
            pytest.fail('must not borrow a stopped coordinator')
