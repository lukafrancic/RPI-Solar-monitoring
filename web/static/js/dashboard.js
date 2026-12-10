// Dashboard: the power flow diagram and the live status strip below it.

import * as live from "./live.js";
import { $, formatDuration, formatTime, formatWatts } from "./util.js";

const STALE_AFTER = 90;     // s without new values before they are greyed out

let lastStatus = null;      // latest status message
let statusAt = 0;           // when it arrived (ms)
let lastData = null;        // latest data message
let dataAt = 0;

function showData(data) {
    lastData = data;
    dataAt = Date.now();

    const watts = (value) => (data.online ? formatWatts(value) : "–");
    $("house-label").textContent = watts(data.load);
    $("panel-label").textContent = watts(data.PV);
    $("grid-label").textContent = watts(data.grid);
    $("junction-label").textContent = data.status;
    $("block-label").textContent = data.time_block;
    $("status-state").textContent = data.status;
    showOutputs(data.outputs);

    beat();
    render();
}

function showStatus(status) {
    lastStatus = status;
    statusAt = Date.now();
    render();
}

/** One entry per output pin: "Relay J8:11 (dot) On". */
function showOutputs(outputs) {
    const items = [];
    for (const output of outputs ?? []) {
        const item = document.createElement("div");
        item.className = "status-item output";
        item.dataset.on = output.on;
        item.dataset.role = output.role;

        const name = document.createElement("span");
        name.className = "status-name";
        name.textContent =
            `${output.role === "alarm" ? "Alarm" : "Relay"} ${output.pin}`;
        const dot = document.createElement("span");
        dot.className = "output-dot";
        const state = document.createElement("span");
        state.className = "output-state";
        state.textContent = output.on ? "On" : "Off";

        item.append(name, dot, state);
        items.push(item);
    }
    if (items.length === 0) {
        const none = document.createElement("span");
        none.className = "status-name";
        none.textContent = outputs ? "" : "No outputs in this mode";
        items.push(none);
    }
    $("outputs").replaceChildren(...items);
}

/** Blink the indicators, so it is visible that messages keep arriving. */
function beat() {
    for (const id of ["live-dot", "toolbar-live"]) {
        const dot = $(id);
        dot.classList.remove("beat");
        void dot.offsetWidth;       // restart the animation
        dot.classList.add("beat");
    }
}

/** Work out the state shown by the live indicator. */
function liveState() {
    if (!live.isConnected()) {
        return ["offline", "No connection to device"];
    }
    if (lastStatus && !lastStatus.running) {
        return ["waiting", "Mode is not running"];
    }
    if (!lastData) {
        return ["waiting", "Waiting for data"];
    }
    if (!lastData.online) {
        return ["waiting", "No data from inverter"];
    }
    return ["live", "Live"];
}

function render() {
    const [state, text] = liveState();
    for (const id of ["live-dot", "toolbar-live"]) {
        $(id).dataset.state = state;
        $(id).title = text;
    }
    $("live-text").textContent = text;

    const connected = live.isConnected();
    let dataAge = null;
    if (lastData && lastStatus) {
        // both times come from the device clock, so a wrong clock in the
        // browser or on the device doesn't matter
        const deviceNow = lastStatus.time + (Date.now() - statusAt) / 1000;
        dataAge = Math.max(0, deviceNow - lastData.ts);
    } else if (lastData) {
        dataAge = (Date.now() - dataAt) / 1000;
    }
    $("status-data").textContent =
        dataAge === null ? "–" : `${formatDuration(dataAge)} ago`;
    document.querySelector(".diagram").classList.toggle(
        "stale", !connected || dataAge === null || dataAge > STALE_AFTER);

    if (lastStatus) {
        // keep the clock and the uptime running between the messages
        const sinceStatus = connected ? (Date.now() - statusAt) / 1000 : 0;
        $("status-mode").textContent = lastStatus.mode || "–";
        $("status-time").textContent = formatTime(
            new Date((lastStatus.time + sinceStatus) * 1000), true);
        $("status-uptime").textContent =
            formatDuration(lastStatus.uptime + sinceStatus);
    }
}

export function init() {
    live.on("data", showData);
    live.on("status", showStatus);
    live.on("connection", (connected) => {
        if (connected) {
            // values from before the interruption say nothing about now
            lastData = null;
        }
        render();
    });
    setInterval(render, 1000);
    render();
}
