"""One physical reader serves native RPCs and an isolated external channel."""

import asyncio
from types import SimpleNamespace

import pytest
from sboom_ha._tlv import decode, field
from sboom_ha.api import SberSpeakerClient


def envelope(mid, *, request=True, data=b""):
    return (
        field(1, 0, 2) + field(2, 2, mid.encode()) + field(5, 2, data) + field(10, 0, int(request))
    )


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.closed = False
        self.transport = SimpleNamespace(
            get_extra_info=lambda name: SimpleNamespace(
                getpeercert=lambda binary_form: b"trusted physical peer"
            )
        )

    def __aiter__(self):
        return self

    async def __anext__(self):
        frame = await self.incoming.get()
        if frame is None:
            raise StopAsyncIteration
        return frame

    async def send(self, raw):
        self.outgoing.put_nowait(raw)

    async def close(self):
        self.closed = True
        self.incoming.put_nowait(None)


@pytest.fixture
async def connected():
    ws = Socket()
    events = []

    async def on_event(raw, parsed):
        events.append(raw)

    client = SberSpeakerClient("speaker", on_event=on_event)
    client._ws = ws
    client._disconnected.clear()
    client.start_listening()
    try:
        yield client, ws, events
    finally:
        await client.close()
        await asyncio.sleep(0)


async def test_shared_and_native_replies_are_isolated_and_push_survives(connected):
    client, ws, events = connected
    channel = client.open_raw_channel()
    assert channel.peer_certificate == b"trusted physical peer"
    native = asyncio.create_task(client.send_raw_request(envelope("native"), "native"))
    await channel.send(envelope("external"))
    sent = [decode(await ws.outgoing.get())[2] for _ in range(2)]
    assert set(sent) == {"native", "external"}
    ws.incoming.put_nowait(envelope("external", request=False))
    push = envelope("push", request=False, data=b"notification")
    ws.incoming.put_nowait(push)
    ws.incoming.put_nowait(envelope("native", request=False))
    assert decode(await channel.recv())[2] == "external"
    assert decode(await native)[2] == "native"
    assert events == [push]
    await channel.close()
    assert not ws.closed


async def test_peer_service_request_and_reply_use_same_single_reader(connected):
    client, ws, events = connected
    channel = client.open_raw_channel()
    service = envelope("service", data=field(3, 2, b""))
    ws.incoming.put_nowait(service)
    assert await channel.recv() == service
    response = envelope("service", request=False)
    await channel.send(response)
    assert await ws.outgoing.get() == response
    assert events == [service]
    await channel.close()
    assert not ws.closed


async def test_close_releases_pending_recv_and_cancels_only_channel_requests(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    await channel.send(envelope("pending"))
    await ws.outgoing.get()
    receiving = asyncio.create_task(channel.recv())
    await channel.close()
    with pytest.raises(ConnectionError):
        await receiving
    assert not client._pending
    assert not ws.closed
    with pytest.raises(ConnectionError):
        await channel.send(envelope("closed"))
    replacement = client.open_raw_channel()
    await replacement.close()


async def test_disconnect_invalidates_old_handle_without_replay_on_new_socket(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    await channel.send(envelope("waiting"))
    await ws.outgoing.get()
    ws.incoming.put_nowait(None)
    await client.disconnected.wait()
    with pytest.raises(ConnectionError):
        await channel.recv()
    replacement = Socket()
    client._ws = replacement
    client._disconnected.clear()
    with pytest.raises(ConnectionError):
        await channel.send(envelope("must-not-replay"))
    assert replacement.outgoing.empty()
    await channel.close()


async def test_exclusive_channel_and_no_channel_when_disconnected(connected):
    client, _, _ = connected
    channel = client.open_raw_channel()
    with pytest.raises(RuntimeError):
        client.open_raw_channel()
    await channel.close()
    await client.close()
    with pytest.raises(ConnectionError):
        client.open_raw_channel()


async def test_queue_overflow_fails_instead_of_dropping_protocol_frames(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    for number in range(300):
        ws.incoming.put_nowait(envelope(f"service-{number}"))
    await asyncio.sleep(0)
    with pytest.raises(ConnectionError):
        await channel.recv()
    assert not ws.closed
    await channel.close()


async def test_request_limit_is_bounded(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    with pytest.raises(ConnectionError):
        for number in range(200):
            await channel.send(envelope(f"pending-{number}"))
    assert ws.outgoing.qsize() <= 64
    await channel.close()
    assert not client._pending


async def test_invalid_and_duplicate_ids_cannot_overwrite_native_pending(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    with pytest.raises(ValueError):
        await channel.send(b"bad")
    native = asyncio.create_task(client.send_raw_request(envelope("same"), "same"))
    await ws.outgoing.get()
    await channel.send(envelope("same"))
    with pytest.raises(ValueError):
        await channel.recv()
    ws.incoming.put_nowait(envelope("same", request=False))
    assert decode(await native)[2] == "same"
    assert ws.outgoing.empty()
    await channel.close()


async def test_missing_peer_certificate_refuses_channel_before_writes(connected):
    client, ws, _ = connected
    ws.transport = None
    with pytest.raises(ConnectionError):
        client.open_raw_channel()
    assert ws.outgoing.empty()


async def test_star_command_type_three_preserves_native_tts_envelope(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    request = field(1, 0, 3) + field(2, 2, b"tts") + field(8, 2, b"command") + field(10, 0, 1)
    await channel.send(request)
    assert await ws.outgoing.get() == request
    response = field(1, 0, 3) + field(2, 2, b"tts") + field(10, 0, 0)
    ws.incoming.put_nowait(response)
    assert await channel.recv() == response
    await channel.close()


async def test_parent_close_joins_cancelled_channel_writes_before_returning(connected):
    client, ws, _ = connected
    writing, release = asyncio.Event(), asyncio.Event()

    async def delayed_send(raw):
        writing.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    ws.send = delayed_send
    channel = client.open_raw_channel()
    await channel.send(envelope("slow"))
    await writing.wait()
    closing = asyncio.create_task(client.close())
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not closing.done(), "parent returned while channel writes still running"
    finally:
        release.set()
        await closing
        await channel.close()


async def test_logical_close_cancels_queued_service_reply_without_late_write(connected):
    client, ws, _ = connected
    channel = client.open_raw_channel()
    await client._lock.acquire()
    writer = asyncio.create_task(channel.send(envelope("service", request=False)))
    try:
        await asyncio.sleep(0)
        await channel.close()
    finally:
        client._lock.release()
    with pytest.raises((ConnectionError, asyncio.CancelledError)):
        await writer
    assert ws.outgoing.empty()
    assert not ws.closed


async def test_disconnect_then_parent_close_joins_old_generation_cleanup(connected):
    client, ws, _ = connected
    writing, release = asyncio.Event(), asyncio.Event()

    async def delayed_send(raw):
        writing.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    ws.send = delayed_send
    channel = client.open_raw_channel()
    await channel.send(envelope("disconnect-during-write"))
    await writing.wait()
    ws.incoming.put_nowait(None)
    await client.disconnected.wait()
    closing = asyncio.create_task(client.close())
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not closing.done(), "disconnected generation cleanup was not joined"
    finally:
        release.set()
        await closing
        await channel.close()
