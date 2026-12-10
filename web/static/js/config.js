// Config: the settings form and the manual pin control of the Simulator mode.
//
// Every setting has a row <div id="PREFIX-NAME"> with one <input> inside,
// where NAME is the name of the value in the config sent by the device.

import * as live from "./live.js";
import { $, api, toast } from "./util.js";

// config part -> [id of its box, id prefix of its rows]
const SECTIONS = {
    sys: ["sys-config", "config-"],
    modbus: ["modbus-config", "modbus-"],
    mqtt: ["mqtt-config", "mqtt-"],
};

// which boxes each mode needs
const MODE_SECTIONS = {
    Simulator: ["sys"],
    Standalone: ["sys", "modbus"],
    Subscriber: ["sys", "mqtt"],
    Publisher: ["modbus", "mqtt"],
};

let runningMode = null;     // the mode the device is in (not the selected one)

function rows(section) {
    const [boxId, prefix] = SECTIONS[section];
    const result = [];
    for (const row of $(boxId).querySelectorAll(".form-row")) {
        const input = row.querySelector("input");
        if (input && row.id.startsWith(prefix)) {
            result.push([row.id.slice(prefix.length), input]);
        }
    }
    return result;
}

function fillSection(section, values) {
    for (const [name, input] of rows(section)) {
        if (!(name in values)) continue;
        if (input.type === "checkbox") {
            input.checked = Boolean(values[name]);
        } else {
            input.value = values[name];
        }
    }
}

function readSection(section) {
    const values = {};
    for (const [name, input] of rows(section)) {
        if (input.type === "checkbox") {
            values[name] = input.checked;
        } else if (input.type === "number") {
            values[name] = input.value === "" ? null : Number(input.value);
        } else {
            values[name] = input.value;
        }
    }
    return values;
}

function setVisibility() {
    const mode = $("RPI-select").value;
    const needed = MODE_SECTIONS[mode] ?? [];
    for (const [section, [boxId]] of Object.entries(SECTIONS)) {
        $(boxId).classList.toggle("hidden", !needed.includes(section));
    }
    // pins can only be switched by hand while the device runs the Simulator
    $("manual-control").classList.toggle(
        "hidden", !(mode === "Simulator" && runningMode === "Simulator"));
}

/** Build one switch per output pin. */
function buildManualControl(sys) {
    const box = $("manual-control");
    box.replaceChildren();

    const title = document.createElement("label");
    title.className = "title";
    title.textContent = "Manual control";
    box.appendChild(title);

    const pins = [[sys.alarm_pin, "Alarm pin"]];
    for (const pin of sys.relay_pins.split(";")) {
        pins.push([pin, "Relay pin"]);
    }

    for (let [pin, description] of pins) {
        pin = pin.trim();
        if (!pin) continue;
        const id = `manual-${pin}`;

        const row = document.createElement("div");
        row.className = "form-row hoverBox";

        const label = document.createElement("label");
        label.htmlFor = id;
        label.textContent = pin;

        const toggle = document.createElement("label");
        toggle.className = "switch";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.className = "switch-input";
        input.id = id;
        input.dataset.pin = pin;
        const slider = document.createElement("span");
        slider.className = "slider round";
        toggle.append(input, slider);

        const tooltip = document.createElement("div");
        tooltip.className = "tooltip";
        tooltip.textContent = description;

        row.append(label, toggle, tooltip);
        box.appendChild(row);
    }
}

function applyConfig(config) {
    for (const section of Object.keys(SECTIONS)) {
        fillSection(section, config[section]);
    }
    $("RPI-select").value = config.sys.mode;
    runningMode = config.sys.mode;
    buildManualControl(config.sys);
    setVisibility();
}

async function loadConfig() {
    try {
        applyConfig(await api("/config"));
    } catch (error) {
        toast(`Loading config failed: ${error.message}`, true);
    }
}

async function sendConfig() {
    const mode = $("RPI-select").value;

    // only the settings that are shown have to be filled in correctly
    for (const section of MODE_SECTIONS[mode] ?? []) {
        for (const [, input] of rows(section)) {
            if (!input.checkValidity()) {
                input.reportValidity();
                return;
            }
        }
    }

    const payload = {};
    for (const section of Object.keys(SECTIONS)) {
        payload[section] = readSection(section);
    }
    payload.sys.mode = mode;

    const button = $("config-update");
    button.disabled = true;
    try {
        await api("/config", { method: "POST", body: payload });
        toast(`Config saved, ${mode} mode started`);
        applyConfig(payload);
    } catch (error) {
        toast(`Config not saved: ${error.message}`, true);
    } finally {
        button.disabled = false;
    }
}

function switchPin(event) {
    const input = event.target;
    if (!input.matches(".switch-input")) return;

    const sent = live.send({ pin: input.dataset.pin, enabled: input.checked });
    if (!sent) {
        input.checked = !input.checked;
        toast("No connection to device", true);
    }
}

export function init() {
    $("RPI-select").addEventListener("change", setVisibility);
    $("config-update").addEventListener("click", sendConfig);
    $("manual-control").addEventListener("change", switchPin);

    // The device switches all pins off when it (re)starts the mode, which
    // also happens when the connection comes back after a device restart.
    live.on("connection", (connected) => {
        if (connected) {
            for (const input of $("manual-control").querySelectorAll("input")) {
                input.checked = false;
            }
        }
    });

    loadConfig();
}
