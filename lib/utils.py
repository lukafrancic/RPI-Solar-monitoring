"""Shared data models and config file handling."""
import json
import logging
import os
from enum import Enum, auto
from pathlib import Path

from pydantic import BaseModel

ROOT_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT_DIR / "config"
LOG_DIR = ROOT_DIR / "logs"

log = logging.getLogger("solar.config")


class SysConfig(BaseModel):
    mode: str = "Simulator" # RPI-setup
    alarm_pin: str = "J8:3"
    alarm_duty: int = 100 # percent of each cycle the alarm pin is on while the alarm is active, 100 = constantly on
    alarm_pulse_width: int = 1000 # length of one whole alarm cycle (on + off) in milliseconds, not used at 100 % duty
    relay_pins: str = "J8:11; J8:13" # list of pins GPIO pins to use, separated by ;
    cycle_time: int = 5
    invert_logic: bool = False
    connection_timeout: int = 300 # After N seconds the load value resets to 0 in DecisionMaker
    relay_timeout : int = 300 # relays switch after N seconds after going bellow lower lim
    alarm_on_time : int = 15 # alarm stays on for N seconds
    alarm_timeout : int = 60 # alarm starts again after N seconds
    alarm_delay : int = 40   # turn on the alarm is power is still too high N seconds after relay on time
    limit_diff : int = 4000 # relay switches back when the power goes lower
    limit_1 : int = 5000 # alarm goes up when this limit is passed
    limit_2 : int = 5000 # alarm goes up when this limit is passed
    limit_3 : int = 5000 # alarm goes up when this limit is passed
    limit_4 : int = 5000 # alarm goes up when this limit is passed
    limit_5 : int = 5000 # alarm goes up when this limit is passed


class ModbusConfig(BaseModel):
    ip: str = "192.168.1.45"
    port: int = 1502
    timeout: int = 5
    acq_time: int = 30


class MqttConfig(BaseModel):
    broker_ip: str = "192.168.1.54" # broker ip
    username: str = "username"
    password: str = "password"
    port: int = 1883
    topic: str = "Power"


class Config(BaseModel):
    sys: SysConfig
    modbus: ModbusConfig
    mqtt: MqttConfig


class TransferData(BaseModel):
    """
    One power sample in watts.

    grid: negative when taking from the grid, positive when returning to it.
    online: False when the values are not a real measurement (failed read,
        connection timeout). Old senders don't set it, so it defaults to True.
    """
    grid: int = 0
    PV: int = 0
    load: int = 0
    status: str = "NA"
    time_block: str = "NA"
    online: bool = True


class State(Enum):
    STANDBY = auto()
    RELAY_ON = auto()
    RELAY_TIMEOUT = auto()
    ALARM_ON = auto()
    ALARM_TIMEOUT = auto()


_CONFIG_FILES = {
    SysConfig: "sys_config.json",
    MqttConfig: "mqtt_config.json",
    ModbusConfig: "modbus_config.json",
}


def _load_config(model):
    """
    Load a config file as the given model. If the file doesn't exist or fails
    to load, an instance with default parameters is returned.
    """
    filename = CONFIG_DIR / _CONFIG_FILES[model]
    if filename.exists():
        try:
            with open(filename, "r", encoding="utf-8") as file:
                return model(**json.load(file))
        except Exception as error:
            log.error("Failed to load %s (%s). Using default values.",
                      filename.name, error)

    return model()


def load_sys_config() -> SysConfig:
    return _load_config(SysConfig)


def load_mqtt_config() -> MqttConfig:
    return _load_config(MqttConfig)


def load_modbus_config() -> ModbusConfig:
    return _load_config(ModbusConfig)


def update_config(data: MqttConfig | SysConfig | ModbusConfig) -> None:
    """
    Save the updated config file.

    The file is written to a temporary file first and then swapped in, so a
    power cut in the middle of a save can't leave a half written config.
    """
    name = _CONFIG_FILES.get(type(data))
    if name is None:
        raise TypeError(f"Received unxpected type of {type(data)}!")

    filename = CONFIG_DIR / name
    tmp = filename.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as file:
        file.write(data.model_dump_json(indent=4))
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, filename)
