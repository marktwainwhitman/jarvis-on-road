import asyncio
from unittest.mock import AsyncMock

from scripts.jarvis_power import Power


def test_usb_recovery_and_timeout():
    async def scenario():
        shutdown = AsyncMock()
        power = Power(b"secret", shutdown)
        power.sample(True, False, 0)
        power.sample(False, True, 1)
        power.sample(True, True, 5)
        assert power.state == "usb"
        power.sample(False, True, 6)
        power.sample(False, True, 10.9)
        assert not power.pending
        power.sample(False, True, 11)
        power.sample(False, True, 12)
        await asyncio.sleep(0)
        shutdown.assert_awaited_once()
        assert power.command(b"status") == "pending"
    asyncio.run(scenario())


def test_low_reserve():
    async def scenario():
        shutdown = AsyncMock()
        power = Power(b"secret", shutdown)
        power.sample(False, False, 0)
        await asyncio.sleep(0)
        shutdown.assert_awaited_once()
    asyncio.run(scenario())


def test_manual():
    async def scenario():
        shutdown = AsyncMock()
        power = Power(b"secret", shutdown)
        assert power.command(b"shutdown bad") == "denied"
        assert not power.pending
        assert power.command(b"shutdown secret") == "accepted"
        await asyncio.sleep(0)
        shutdown.assert_awaited_once()
    asyncio.run(scenario())
