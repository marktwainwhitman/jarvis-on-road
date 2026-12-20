"""Power controller for the Raspberry Pi host, independent of Docker."""
import asyncio
import logging
import os
import secrets
import signal
from pathlib import Path


class Power:
    def __init__(self, key, shutdown):
        self.key = key
        self.shutdown = shutdown
        self.lost = None
        self.state = "manual"
        self.pending = False

    def request(self):
        if not self.pending:
            self.pending = True
            asyncio.create_task(self.execute())
        return "accepted"

    async def execute(self):
        try:
            await self.shutdown()
        except Exception:
            logging.exception("Poweroff failed")
            self.pending = False

    def sample(self, mains, reserve, now):
        if mains:
            self.lost = None
            self.state = "usb"
            return
        if self.lost is None:
            self.lost = now
        self.state = "backup" if reserve else "low"
        if not reserve or now - self.lost >= 5:
            self.request()

    def command(self, line):
        if line == b"status":
            return "pending" if self.pending else self.state
        if self.key and secrets.compare_digest(line, b"shutdown " + self.key):
            return self.request()
        return "denied"

    async def handle(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 1)
            if line.endswith(b"\n"):
                writer.write(self.command(line[:-1]).encode() + b"\n")
                await writer.drain()
        except (ValueError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()


async def poweroff():
    proc = await asyncio.create_subprocess_exec("/usr/bin/systemctl", "--no-block", "poweroff")
    if await proc.wait():
        raise RuntimeError("systemctl poweroff rejected")


async def main():
    key = Path("/etc/jarvis-power.key").read_bytes().strip()
    if not (16 <= len(key) <= 64 and key.isalnum()):
        raise ValueError("Invalid shutdown key")
    power = Power(key, poweroff)
    ups = os.getenv("JARVIS_UPS") == "stubborn-zero"
    if ups:
        from gpiozero import InputDevice, OutputDevice
        mains = InputDevice(23, pull_up=None, active_state=True)
        reserve = InputDevice(24, pull_up=None, active_state=True)
        running = OutputDevice(25, initial_value=True)

        def stop():
            # systemd stops this unit after Docker and Jarvis.
            running.off()
            raise SystemExit(0)

        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop)
    path = Path("/run/jarvis-power/control.sock")
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(power.handle, path=str(path), limit=128)
    path.chmod(0o600)
    async with server:
        if not ups:
            await server.serve_forever()
        while True:
            power.sample(mains.is_active, reserve.is_active, asyncio.get_running_loop().time())
            await asyncio.sleep(0.2)


if __name__ == "__main__":
    asyncio.run(main())
