"""Control logic and the connections to the inverter and the MQTT broker."""
import asyncio
import json
import logging
import time
from typing import Protocol

import paho.mqtt.client as mqtt
from gpiozero import DigitalOutputDevice
from pymodbus.client import AsyncModbusTcpClient

from lib.logs import LinkLog
from lib.utils import (ModbusConfig, MqttConfig, State, SysConfig,
                       TransferData)

log = logging.getLogger("solar.core")


class Hub(Protocol):
    """Where the data goes: to the web page and to the history storage."""
    def broadcast(self, data: TransferData,
                  outputs: list[dict] | None = None) -> None: ...
    def record(self, data: TransferData) -> None: ...



class TimeBlock:

    TIME_ZONE = (
        (0, 6),
        (6, 7),
        (7, 14),
        (14, 16),
        (16, 20),
        (20, 22),
        (22, 24)
    )

    BLOCK = {
        0: (3, 2, 1, 2, 1, 2, 3), # Visja sezona delovni dan
        1: (4, 3, 2, 3, 2, 3, 4), # visja sezona dela prost dan
        2: (4, 3, 2, 3, 2, 3, 4), # nizja sezona delovni dan
        3: (5, 4, 3, 4, 3, 4, 5)  # nizja sezona dela prost dan
    }

    MONTHS = {
        1: ("H", (1, 2)), # novo leto
        2: ("H", (8,)), # presernov dan
        3: ("L", ()), 
        4: ("L", (27,)), # dan upora
        5: ("L", (1, 2)), # prvi maj
        6: ("L", (25,)), # dan drzavnosti
        7: ("L", ()),
        8: ("L", (15,)), # Marijino vnebozetje
        9: ("L", ()),
        10: ("L", (31,)), # dan reformacije
        11: ("H", (1,)), # dan spomina na mrtve
        12: ("H", (25, 26)) # bozic, dan samostojnosti
    }


    def __init__(self):
        self._prev_hour = -1
        self.ctime = time.time()
        self.ltime = time.localtime(self.ctime)


    def get_time_block(self) -> int:
        
        season, holiday = self.MONTHS[self.ltime.tm_mon]

        z_id = 0
        for i, zone in enumerate(self.TIME_ZONE):
            if zone[0] <= self.ltime.tm_hour and zone[1] > self.ltime.tm_hour:
                z_id = i
                break
        
        block_id = 0
        if self.ltime.tm_mday in holiday or (
            self.ltime.tm_wday == 5 or self.ltime.tm_wday == 6):
            block_id = 1

        if season == "L":
            block_id += 2

        self._prev_hour = self.ltime.tm_hour

        return self.BLOCK[block_id][z_id]


    def update_needed(self) -> bool:
        self.ctime = time.time()
        self.ltime = time.localtime(self.ctime)

        if self._prev_hour == self.ltime.tm_hour:
            return False
        
        return True






class Pins:
    """
    The relay and alarm output pins.

    The relays are simply on or off. The alarm is pulsed while it is on:
    config.alarm_pulse_width is the length of one whole cycle (on + off) in
    milliseconds and config.alarm_duty says how many percent of it the pin
    is on. 2000 ms at 25 % gives 0.5 s on and 1.5 s off. At 100 % the alarm
    is constantly on.
    The pulses are timed by a thread of gpiozero, which is meant for a
    buzzer or a lamp (pulses of 10 ms and longer), not for fast PWM.

    If the pins can't be opened (wrong pin name, not running on a PI) an
    error is logged once and all the calls do nothing, so the rest of the
    program keeps running.
    """
    MIN_PULSE = 0.01    # seconds

    def __init__(self, config: SysConfig):
        self._pins: dict[str, DigitalOutputDevice] = {}
        self._on: dict[str, bool] = {}
        self.relay_names = [
            name.strip() for name in config.relay_pins.split(";")
            if name.strip()]
        self.alarm_name = config.alarm_pin.strip()
        self.ok = False

        duty = min(max(config.alarm_duty, 1), 100) / 100
        cycle = config.alarm_pulse_width / 1000
        self._alarm_on_time = max(cycle * duty, self.MIN_PULSE)
        self._alarm_off_time = cycle * (1 - duty)
        if 0 < self._alarm_off_time < self.MIN_PULSE:
            self._alarm_off_time = self.MIN_PULSE

        try:
            for name in [*self.relay_names, self.alarm_name]:
                self._pins[name] = DigitalOutputDevice(
                    name,
                    active_high=not config.invert_logic,
                    initial_value=False)
                self._on[name] = False
            self.ok = True
        except Exception as err:
            reason = (str(err).strip().splitlines() or [type(err).__name__])[0]
            log.error("Failed to initialize pins, outputs are disabled: %s",
                      reason)
            self.close()

    def set(self, name: str, state: bool) -> None:
        """
        Switch an output on or off. Nothing happens if it is in that state
        already, so this can be called in every cycle. The level of the pin
        depends on config.invert_logic.
        """
        pin = self._pins.get(name)
        if pin is None or self._on[name] == state:
            return
        self._on[name] = state

        if not state:
            pin.off()   # also ends the pulsing
        elif name == self.alarm_name and self._alarm_off_time > 0:
            pin.blink(on_time=self._alarm_on_time,
                      off_time=self._alarm_off_time)
        else:
            pin.on()

    def set_relays(self, state: bool) -> None:
        for name in self.relay_names:
            self.set(name, state)

    def set_alarm(self, state: bool) -> None:
        self.set(self.alarm_name, state)

    def states(self) -> list[dict] | None:
        """
        The outputs for the web page, None if the pins are not available.
        An alarm that is pulsing counts as on.
        """
        if not self.ok:
            return None
        return [
            {"pin": name,
             "role": "alarm" if name == self.alarm_name else "relay",
             "on": on}
            for name, on in self._on.items()]

    def close(self) -> None:
        for name, pin in self._pins.items():
            try:
                pin.off()
                pin.close()
            except Exception as err:
                log.error("Failed to close pin %s: %s", name, err)
        self._pins = {}
        self._on = {}
        self.ok = False



class DecisionMaker:
    """
    A class that runs the relay/alarm logic based on config settings and
    current power levels.
    """
    def __init__(self, config: SysConfig, hub: Hub | None = None):
        self.config: SysConfig = config
        self.hub = hub
        self._pow_high = self.config.limit_1
        self._pow_low = self.config.limit_1 - self.config.limit_diff
        self._pow_list = (
            self.config.limit_1,
            self.config.limit_2,
            self.config.limit_3,
            self.config.limit_4,
            self.config.limit_5
        )
        self.acq_time = config.cycle_time
        self.current_power = 0
        self.last_update: float | None = None
        self._current_data: TransferData = TransferData(online=False)
        self._timeout_logged = False

        self.tb: TimeBlock = TimeBlock()
        self._block_num: int = 0

        # trackers
        self.current_state: State = State.STANDBY
        self._timer = 0

        self.pins = Pins(config)


    def _decision_loop(self):
        """
        The main logic of the class. It acts upon the received power value.
        """
        self._timer += self.acq_time

        match self.current_state:
            case State.STANDBY:
                if self.current_power >= self._pow_high:
                    self.current_state = State.RELAY_ON

                self._timer = 0
                self.pins.set_relays(False)
                self.pins.set_alarm(False)

            case State.RELAY_ON:
                if self.current_power >= self._pow_high and (
                    self._timer > self.config.alarm_delay):
                    self.current_state = State.ALARM_ON
                    self._timer = 0

                if self.current_power < self._pow_low:
                    self.current_state = State.RELAY_TIMEOUT
                    self._timer = 0

                self.pins.set_relays(True)
                self.pins.set_alarm(False)

            case State.RELAY_TIMEOUT:
                if self.current_power >= self._pow_low:
                    self.current_state = State.RELAY_ON
                    self._timer = 0

                if self._timer >= self.config.relay_timeout:
                    self.current_state = State.STANDBY
                    self._timer = 0

                self.pins.set_relays(True)
                self.pins.set_alarm(False)

            case State.ALARM_ON:
                if self.current_power < self._pow_high:
                    self.current_state = State.RELAY_ON
                    self._timer = 0

                if self._timer >= self.config.alarm_on_time:
                    self.current_state = State.ALARM_TIMEOUT
                    self._timer = 0

                self.pins.set_relays(True)
                self.pins.set_alarm(True)

            case State.ALARM_TIMEOUT:
                if self.current_power < self._pow_high:
                    self.current_state = State.RELAY_ON
                    self._timer = 0

                if self._timer >= self.config.alarm_timeout:
                    self.current_state = State.ALARM_ON
                    self._timer = 0

                self.pins.set_relays(True)
                self.pins.set_alarm(False)

            case _:
                self.pins.set_relays(False)
                self.pins.set_alarm(False)
                self.current_state = State.STANDBY
                self._timer = 0


    def update_value(self, data: TransferData):
        """Take over a new measurement. Must be called from the event loop."""
        self._current_data = data
        self.current_power = -data.grid
        self.last_update = time.monotonic()
        log.debug("Received %s", data)


    def _step(self):
        """One cycle: time block, connection timeout, state logic, web."""
        now = time.monotonic()

        if self.tb.update_needed():
            block_id = self.tb.get_time_block()
            new_limit = self._pow_list[block_id - 1]
            if block_id != self._block_num or new_limit != self._pow_high:
                log.info("Time block %d: limit %d W", block_id, new_limit)
            self._pow_high = new_limit
            self._block_num = block_id
            self._pow_low = self._pow_high - self.config.limit_diff

        timed_out = (
            self.last_update is None
            or now - self.last_update > self.config.connection_timeout)
        if timed_out:
            self.current_power = 0
        if timed_out and not self._timeout_logged and (
                self.last_update is not None):
            log.warning("No data for %d s, power value reset to 0",
                        self.config.connection_timeout)
            self._timeout_logged = True
        elif not timed_out and self._timeout_logged:
            log.info("Receiving data again")
            self._timeout_logged = False

        prev_state = self.current_state
        self._decision_loop()
        if self.current_state != prev_state:
            log.info("State %s -> %s (grid power %d W, limit %d W)",
                     prev_state.name, self.current_state.name,
                     self.current_power, self._pow_high)

        if self.hub:
            status = self.current_state.name
            if not self.pins.ok:
                status += " (no GPIO)"
            self.hub.broadcast(self._current_data.model_copy(update={
                "status": status,
                "time_block": f"Blok {self._block_num}: {self._pow_high} W",
                "online": self._current_data.online and not timed_out,
            }), self.pins.states())


    async def loop(self):
        """
        Async loop that should be used by the Task Manager. It runs until
        the task gets cancelled.
        """
        while True:
            t1 = time.monotonic()
            self._step()
            t2 = time.monotonic()
            await asyncio.sleep(max(0.1, self.acq_time - t2 + t1))


    def stop(self):
        self.pins.close()



class SolarEdgeModbus:
    """
    Acquisition class to get data from inverter via Modbus.
    """
    PV_POWER = 83
    PV_SCALE = 84
    GRID_POWER = 206
    GRID_SCALE = 210


    def __init__(self, config: ModbusConfig,
                 publisher: "MqqtPublisher | DecisionMaker",
                 hub: Hub | None = None,
                 broadcast: bool = False):
        """
        publisher: receives every new value through update_value().
        hub: every valid value is recorded there. With broadcast=True the
            values are sent to the web page from here as well (used when
            there is no DecisionMaker doing that).
        """
        self.config = config
        self.acq_time = config.acq_time
        self.publisher = publisher
        self.hub = hub
        self.broadcast = broadcast
        self._log = logging.getLogger("solar.modbus")
        self._link = LinkLog(self._log, f"Inverter {config.ip}:{config.port}")
        self._client: AsyncModbusTcpClient | None = None


    async def _read_register(self, address: int, count: int = 1) -> list[int]:
        """
        Tries to read registers in a safe way. If it fails an empty list is
        returned.

        :param address: modbus address to be read.
        """
        try:
            ret = await self._client.read_holding_registers(
                address, count=count)
            if ret is not None and not ret.isError():
                return ret.registers
        except Exception as err:
            self._log.debug("Read register %d error: %s", address, err)

        return []


    async def _read_power(self, address: int, count: int,
                          scale_index: int) -> int:
        """
        Read a power value in watts. The value is in the first register and
        its power of ten scale factor in register scale_index.

        Raises ValueError if the data is missing or doesn't make sense.
        """
        ret = await self._read_register(address, count)
        if len(ret) != count:
            raise ValueError(
                f"no data at register {address} (received {len(ret)})")

        val = self._uint2int(ret[0])
        pval = self._uint2int(ret[scale_index])
        if not -5 < pval < 5:
            raise ValueError(
                f"scale factor {pval} at register {address} is too big "
                f"({ret[0]}, {ret[scale_index]})")

        return int(val * 10**pval)


    async def _read_all(self) -> TransferData:
        if not await self._client.connect():
            raise ConnectionError("no connection")
        await asyncio.sleep(0.3)
        pv = await self._read_power(self.PV_POWER, 2, 1)
        await asyncio.sleep(0.2)
        grid = await self._read_power(self.GRID_POWER, 5, 4)
        # if we take from grid -> we get negative value
        # if we return to grid -> we get positive value
        return TransferData(grid=grid, PV=pv, load=pv - grid)


    async def get_new_data(self) -> TransferData:
        """
        Read the current power levels in watts. On any failure a sample with
        zero power and online=False is returned.

        A new client is used for every read and the whole read has a hard
        time limit, so a stuck connection can't block the following reads.
        """
        self._client = AsyncModbusTcpClient(
            self.config.ip, port=self.config.port,
            timeout=self.config.timeout)
        try:
            data = await asyncio.wait_for(
                self._read_all(), timeout=max(20, self.config.timeout * 8))
            self._link.ok()
            return data
        except asyncio.TimeoutError:
            self._link.fail("timeout")
        except Exception as err:
            self._link.fail(str(err) or type(err).__name__)
        finally:
            self._close()

        return TransferData(online=False)


    def _close(self):
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception as err:
                self._log.debug("Closing the client failed: %s", err)


    def _uint2int(self, val) -> int:
        """
        Cast unsigned int to signed int.
        """
        if val >= 2**15:
            return val - 2**16

        return val


    async def loop(self) -> None:
        """Runs until the task gets cancelled."""
        while True:
            t1 = time.monotonic()
            data = await self.get_new_data()

            self.publisher.update_value(data)
            if self.hub:
                self.hub.record(data)
                if self.broadcast:
                    self.hub.broadcast(data)

            t2 = time.monotonic()
            await asyncio.sleep(max(0.1, self.acq_time - t2 + t1))


    def stop(self):
        self._close()



class _MqttBase:
    """
    Common MQTT client setup. The connection is made in paho's own thread
    (connect_async + loop_start), so a broker that can't be reached never
    blocks the program and the client keeps retrying on its own.
    """
    def __init__(self, config: MqttConfig, max_queued: int = 0):
        """
        max_queued: number of messages kept while the broker is away,
            0 for no limit.
        """
        self.config = config
        self._log = logging.getLogger("solar.mqtt")
        self._link = LinkLog(
            self._log, f"MQTT broker {config.broker_ip}:{config.port}")

        if hasattr(mqtt, "CallbackAPIVersion"):  # paho-mqtt 2.x
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        else:
            self.client = mqtt.Client()
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_connect_fail = self._on_connect_fail

        self.client.username_pw_set(username=self.config.username,
                                    password=self.config.password)
        self.client.reconnect_delay_set(min_delay=10, max_delay=60)
        # has to be set before connecting
        self.client.max_queued_messages_set(max_queued)
        self.client.connect_async(self.config.broker_ip, self.config.port, 300)


    # The callbacks run in paho's thread. Their arguments differ between
    # paho 1.x (..., rc) and 2.x (..., flags, reason_code, properties).
    def _on_connect(self, client, userdata, flags, rc, *_):
        failed = rc.is_failure if hasattr(rc, "is_failure") else rc != 0
        if failed:
            self._link.fail(f"connection refused ({rc})")
            return
        self._link.ok()
        self._log.info("Connected to MQTT broker")
        self.connected(client)

    def _on_disconnect(self, client, userdata, *args):
        rc = args[1] if len(args) >= 3 else args[0]
        self._link.fail(f"disconnected ({rc})")

    def _on_connect_fail(self, client, userdata):
        self._link.fail("broker not reachable")

    def connected(self, client) -> None:
        pass

    def start_loop(self):
        self.client.loop_start()

    def stop(self):
        try:
            self.client.disconnect()
            self.client.loop_stop()
        except Exception as err:
            self._log.debug("Stopping the client failed: %s", err)



class MqqtSubscriber(_MqttBase):
    def __init__(self, config: MqttConfig, decision_maker: DecisionMaker,
                 hub: Hub | None = None):
        super().__init__(config)
        self.decision_maker = decision_maker
        self.hub = hub
        self._loop = asyncio.get_running_loop()
        self._bad_msg = LinkLog(self._log, "Reading MQTT message")
        self.client.on_message = self._on_message

    def connected(self, client):
        client.subscribe(self.config.topic)

    def _on_message(self, client, userdata, msg):
        try:
            data = TransferData(**json.loads(msg.payload.decode()))
        except Exception as err:
            self._bad_msg.fail(f"{err} in {msg.payload[:80]!r}")
            return
        self._bad_msg.ok()
        # hand over to the event loop thread, where the DecisionMaker lives
        self._loop.call_soon_threadsafe(self._deliver, data)

    def _deliver(self, data: TransferData):
        self.decision_maker.update_value(data)
        if self.hub:
            self.hub.record(data)



class MqqtPublisher(_MqttBase):
    def __init__(self, config: MqttConfig):
        # Don't pile up old values while the broker is away.
        super().__init__(config, max_queued=20)
        self._publish = LinkLog(self._log, "MQTT publish")

    def update_value(self, data: TransferData):
        msg = data.model_dump_json()
        ret = self.client.publish(
            self.config.topic, payload=msg, qos=2, retain=False
        )
        if ret.rc == mqtt.MQTT_ERR_SUCCESS:
            self._publish.ok()
            self._log.debug("Publisher sent: %s", msg)
        else:
            self._publish.fail(mqtt.error_string(ret.rc))
