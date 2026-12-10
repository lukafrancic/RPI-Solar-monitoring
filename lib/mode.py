"""The four operating modes and the TaskManager that keeps one running."""
import asyncio
import json
import logging
import math
import os
import random
import signal
import time
from collections.abc import Coroutine

from lib.core import (DecisionMaker, Hub, MqqtPublisher, MqqtSubscriber, Pins,
                      SolarEdgeModbus, TimeBlock)
from lib.storage import EnergyStore
from lib.utils import (LOG_DIR, TransferData, load_modbus_config,
                       load_mqtt_config, load_sys_config)

log = logging.getLogger("solar.task")


class BaseMode:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.publisher: DecisionMaker | MqqtPublisher | None = None
        self.data_acq: SolarEdgeModbus | MqqtSubscriber | None = None


    def get_task(self) -> list[Coroutine]:
        """
        Set everything up and return the loops that have to run.
        """
        raise NotImplementedError


    def stop_task(self):
        if self.data_acq:
            self.data_acq.stop()
        if self.publisher:
            self.publisher.stop()


    def manage_msg(self, msg: dict):
        """Handle a message sent by the web page."""



class Simulator(BaseMode):
    """
    Test mode: generates made-up power values and lets the user switch the
    output pins by hand from the web page.
    """
    LOOP_TIME = 5

    def __init__(self, hub: Hub):
        super().__init__(hub)
        self._pins: Pins | None = None
        self._load = 1500.0
        self._data: TransferData | None = None


    async def loop(self):
        config = load_sys_config()
        limits = (config.limit_1, config.limit_2, config.limit_3,
                  config.limit_4, config.limit_5)
        tb = TimeBlock()

        while True:
            # the "sun" goes up and down once every 20 minutes
            sun = math.sin(time.time() / 1200 * 2 * math.pi)
            pv = int(max(0.0, sun) * 6000 * random.uniform(0.9, 1.0))
            self._load += random.uniform(-400, 400)
            self._load = min(max(self._load, 200), 7000)
            load = int(self._load)

            tb.update_needed()
            block = tb.get_time_block()

            self._data = TransferData(
                grid=pv - load, PV=pv, load=load, status="SIMULATOR",
                time_block=f"Blok {block}: {limits[block - 1]} W")
            self.hub.record(self._data)
            self.hub.broadcast(self._data, self._pins.states())

            await asyncio.sleep(self.LOOP_TIME)


    def get_task(self):
        self._pins = Pins(load_sys_config())
        return [self.loop()]


    def stop_task(self):
        if self._pins:
            self._pins.close()


    def manage_msg(self, msg: dict):
        if not self._pins or not self._pins.ok:
            log.warning("Can't switch pin %s, pins are not initialized",
                        msg.get("pin"))
            return
        pin = str(msg["pin"]).strip()
        state = bool(msg["enabled"])
        self._pins.set(pin, state)
        log.info("Manual control: pin %s %s", pin, "on" if state else "off")
        if self._data:
            # show the change on the dashboard right away
            self.hub.broadcast(self._data, self._pins.states())



class Standalone(BaseMode):
    def get_task(self):
        self.publisher = DecisionMaker(load_sys_config(), self.hub)
        self.data_acq = SolarEdgeModbus(
            load_modbus_config(), self.publisher, self.hub)

        return [self.data_acq.loop(), self.publisher.loop()]



class Publisher(BaseMode):
    def get_task(self):
        self.publisher = MqqtPublisher(load_mqtt_config())
        self.publisher.start_loop()

        self.data_acq = SolarEdgeModbus(
            load_modbus_config(), self.publisher, self.hub, broadcast=True)

        return [self.data_acq.loop()]



class Subscriber(BaseMode):
    def get_task(self):
        self.publisher = DecisionMaker(load_sys_config(), self.hub)

        self.data_acq = MqqtSubscriber(
            load_mqtt_config(), self.publisher, self.hub)
        self.data_acq.start_loop()

        return [self.publisher.loop()]



MODES: dict[str, type[BaseMode]] = {
    "Simulator": Simulator,
    "Standalone": Standalone,
    "Publisher": Publisher,
    "Subscriber": Subscriber,
}



class TaskManager:
    """
    Runs the selected mode and passes its data on to the web page clients
    and to the history storage.

    A mode that crashes is logged and started again after a short pause, the
    web server keeps running in the meantime. Only if it keeps crashing
    right after the start the whole program is stopped, so that systemd can
    start it from scratch.
    """
    HEARTBEAT = 3            # seconds between status messages to the page
    QUEUE_SIZE = 30          # messages kept per web page client
    MAX_QUICK_CRASHES = 10   # stop the program after this many in a row

    def __init__(self):
        self.model: BaseMode | None = None
        self.mode_name: str = ""
        self.store: EnergyStore | None = None
        self._supervisor: asyncio.Task | None = None
        self._store_task: asyncio.Task | None = None
        self._heartbeat: asyncio.Task | None = None
        self._clients: set[asyncio.Queue] = set()
        self._last_data: dict | None = None
        self._last_data_time: float | None = None
        self._started = time.monotonic()
        self._restarts = 0


    # ---- web page clients -------------------------------------------------

    def add_client(self) -> asyncio.Queue:
        """
        Register a web page. Returns the queue with the (json) messages for
        it, starting with the current state.
        """
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.QUEUE_SIZE)
        queue.put_nowait(json.dumps(self.status()))
        if self._last_data is not None:
            queue.put_nowait(json.dumps(self._last_data))
        self._clients.add(queue)
        return queue


    def remove_client(self, queue: asyncio.Queue):
        self._clients.discard(queue)


    def _send(self, msg: dict):
        """
        Queue a message for every web page. Never blocks: a page that can't
        keep up loses its oldest messages instead of holding up the rest.
        """
        text = json.dumps(msg)
        for queue in self._clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(text)


    def broadcast(self, data: TransferData,
                  outputs: list[dict] | None = None):
        """
        outputs: the state of the output pins (see Pins.states), None when
            the mode has no outputs or they are not available.
        """
        self._last_data_time = time.monotonic()
        self._last_data = {
            "type": "data", "ts": time.time(), **data.model_dump(),
            "outputs": outputs}
        self._send(self._last_data)


    def record(self, data: TransferData):
        if self.store:
            self.store.add(data)


    def status(self) -> dict:
        now = time.monotonic()
        return {
            "type": "status",
            "time": time.time(),
            "uptime": int(now - self._started),
            "mode": self.mode_name,
            "running": self.model is not None,
            "restarts": self._restarts,
            "data_age": (None if self._last_data_time is None
                         else round(now - self._last_data_time, 1)),
            "clients": len(self._clients),
        }


    async def _heartbeat_loop(self):
        while True:
            await asyncio.sleep(self.HEARTBEAT)
            self._send(self.status())


    def manage_msg(self, text: str):
        try:
            msg = json.loads(text)
            if self.model and isinstance(msg, dict):
                self.model.manage_msg(msg)
        except Exception as err:
            log.warning("Bad message from web page (%s): %.100s", err, text)


    # ---- running the mode -------------------------------------------------

    async def do_new_task(self, name: str):
        """Stop whatever is running and start the given mode."""
        if self._supervisor is not None:
            log.info("Stopping mode %s", self.mode_name)
        await self.cancel_task()

        self.mode_name = name
        self._last_data = None
        self._last_data_time = None

        if self._heartbeat is None:
            self._heartbeat = asyncio.create_task(self._heartbeat_loop())

        if name not in MODES:
            log.error("Unknown mode '%s', nothing is running", name)
            return

        # keep the made-up simulator values out of the real history
        db_name = "energy_sim.db" if name == "Simulator" else "energy.db"
        try:
            self.store = EnergyStore(LOG_DIR / db_name)
            self._store_task = asyncio.create_task(self.store.run())
        except Exception as err:
            log.error("History storage is not available: %s", err)
            self.store = None

        self._supervisor = asyncio.create_task(self._supervise(name))


    async def cancel_task(self):
        """Stop the running mode. Safe to call when nothing is running."""
        for task in (self._supervisor, self._store_task):
            if task is not None:
                task.cancel()
                # the result (cancelled or failed) doesn't matter any more
                await asyncio.gather(task, return_exceptions=True)
        self._supervisor = None
        self._store_task = None
        self.store = None


    async def shutdown(self):
        await self.cancel_task()
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            await asyncio.gather(self._heartbeat, return_exceptions=True)
            self._heartbeat = None


    async def _supervise(self, name: str):
        delay = 5
        quick_crashes = 0

        while True:
            started = time.monotonic()
            try:
                await self._run_mode(name)
            except Exception:
                log.exception("Mode %s crashed", name)

            if time.monotonic() - started < 60:
                quick_crashes += 1
                delay = min(delay * 2, 60)
            else:
                quick_crashes = 0
                delay = 5

            if quick_crashes >= self.MAX_QUICK_CRASHES:
                # fatal crash. Imamo daemon z auto restart
                log.critical(
                    "Mode %s crashed %d times in a row, stopping the program",
                    name, quick_crashes)
                os.kill(os.getpid(), signal.SIGTERM)
                return

            self._restarts += 1
            log.info("Restarting mode %s in %d s", name, delay)
            await asyncio.sleep(delay)


    async def _run_mode(self, name: str):
        """Run the mode until it fails (raises) or gets cancelled."""
        model = MODES[name](self)
        tasks: list[asyncio.Task] = []
        try:
            log.info("Starting mode %s", name)
            tasks = [asyncio.create_task(c) for c in model.get_task()]
            self.model = model

            done, _ = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()   # raises the error of a crashed loop
            raise RuntimeError("a loop ended unexpectedly")
        finally:
            self.model = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                model.stop_task()
            except Exception:
                log.exception("Failed to clean up mode %s", name)
