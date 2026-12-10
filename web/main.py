import asyncio
import logging
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import lib

STATIC_DIR = Path(__file__).resolve().parent / "static"
SEND_TIMEOUT = 10   # seconds a web page gets to take a message

log = logging.getLogger("solar.web")
task = lib.TaskManager()
background: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    lib.setup_logging()
    log.info("Program started")
    await task.do_new_task(lib.load_sys_config().mode)

    yield

    await task.shutdown()
    log.info("Program stopped")


class NoCacheStaticFiles(StaticFiles):
    """Make the browser check for new files, so an update shows up at once."""
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(lifespan=lifespan)
app.mount("/static", NoCacheStaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html",
                        headers={"Cache-Control": "no-cache"})


# ---- config ---------------------------------------------------------------

@app.get("/config")
async def get_config() -> lib.Config:
    return lib.Config(
        sys=lib.load_sys_config(),
        mqtt=lib.load_mqtt_config(),
        modbus=lib.load_modbus_config())


@app.post("/config")
async def update_config(data: lib.Config) -> dict:
    """
    Update config upon POST request and restart the running mode.

    Only the configs that the selected mode uses get saved. The system
    config is always saved, because it holds the mode itself.
    """
    mode = data.sys.mode
    try:
        lib.update_config(data.sys)
        if mode in ("Standalone", "Publisher"):
            lib.update_config(data.modbus)
        if mode in ("Subscriber", "Publisher"):
            lib.update_config(data.mqtt)
    except OSError as err:
        log.error("Failed to save config: %s", err)
        raise HTTPException(500, f"Failed to save config: {err}")

    log.info("Config updated from web page, mode %s", mode)
    await task.do_new_task(mode)
    return {"ok": True}


# ---- live data ------------------------------------------------------------

async def _send_loop(websocket: WebSocket, queue: asyncio.Queue):
    while True:
        text = await queue.get()
        await asyncio.wait_for(websocket.send_text(text), SEND_TIMEOUT)


async def _receive_loop(websocket: WebSocket):
    while True:
        task.manage_msg(await websocket.receive_text())


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    Every page gets its own queue and its own send loop, so a page that
    stops responding only affects itself: it is dropped after SEND_TIMEOUT.
    """
    await websocket.accept()
    queue = task.add_client()
    loops = [asyncio.create_task(_send_loop(websocket, queue)),
             asyncio.create_task(_receive_loop(websocket))]
    try:
        # runs until the page disconnects or sending to it fails
        await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
    finally:
        task.remove_client(queue)
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)


@app.get("/api/status")
async def get_status() -> dict:
    return task.status()


# ---- history and logs -----------------------------------------------------

@app.get("/api/history")
async def get_history(
        hours: float = Query(24, gt=0, le=24 * 400),
        end: int | None = None) -> dict:
    """
    Averaged power values and energy sums for the `hours` before `end`
    (epoch seconds, default now).
    """
    if task.store is None:
        raise HTTPException(503, "History storage is not available")
    end = end or int(time.time()) + 1
    start = end - int(hours * 3600)
    return await asyncio.to_thread(task.store.query, start, end)


@app.get("/api/logs")
async def get_logs(
        limit: int = Query(300, ge=1, le=5000),
        level: Literal["D", "I", "W", "E"] = "I",
        search: str = "") -> list[dict]:
    return await asyncio.to_thread(lib.read_logs, limit, level, search)


@app.get("/api/logs/download")
async def download_logs():
    if not lib.APP_LOG.exists():
        raise HTTPException(404, "No log file yet")
    return FileResponse(lib.APP_LOG, media_type="text/plain",
                        filename="solar-app.log")


# ---- power ----------------------------------------------------------------

class PowerRequest(BaseModel):
    action: Literal["shutdown", "reboot"]


POWER_COMMANDS = {
    "shutdown": ["sudo", "shutdown", "-h", "now"],
    "reboot": ["sudo", "shutdown", "-r", "now"],
}


async def _run_power_command(action: str):
    # give the response time to reach the page first
    await asyncio.sleep(1)
    await task.shutdown()   # outputs off, history written to disk
    try:
        subprocess.Popen(POWER_COMMANDS[action])
    except OSError as err:
        log.error("Failed to %s the device: %s", action, err)


@app.post("/api/power")
async def power(request: PowerRequest) -> dict:
    log.warning("Device %s requested from web page", request.action)

    if not sys.platform.startswith("linux"):
        log.warning("Not running on a PI, %s ignored", request.action)
        return {"ok": True, "simulated": True}

    job = asyncio.create_task(_run_power_command(request.action))
    background.add(job)
    job.add_done_callback(background.discard)
    return {"ok": True, "simulated": False}
