// Power button: a menu to pick reboot or shut down, and a dialog to confirm.

import { $, api, toast } from "./util.js";

const ACTIONS = {
    reboot: {
        title: "Reboot the device?",
        text: "The device restarts. This page reconnects on its own once it is back, which takes about a minute.",
        confirm: "Reboot",
        done: "Device is rebooting",
    },
    shutdown: {
        title: "Shut down the device?",
        text: "The outputs are switched off and the device stops. To start it again its power supply has to be unplugged and plugged back in.",
        confirm: "Shut down",
        done: "Device is shutting down",
    },
};

let pending = null;     // action waiting for the confirmation

function setMenuOpen(open) {
    $("power-menu").classList.toggle("hidden", !open);
    $("power-button").setAttribute("aria-expanded", open);
}

function askConfirmation(action) {
    const texts = ACTIONS[action];
    pending = action;
    $("power-dialog-title").textContent = texts.title;
    $("power-dialog-text").textContent = texts.text;
    $("power-dialog-confirm").textContent = texts.confirm;
    $("power-dialog").showModal();
}

async function run(action) {
    try {
        const result = await api("/api/power", { method: "POST", body: { action } });
        toast(result.simulated
            ? `Not running on a PI, ${action} was only simulated`
            : ACTIONS[action].done);
    } catch (error) {
        toast(`${ACTIONS[action].confirm} failed: ${error.message}`, true);
    }
}

export function init() {
    $("power-button").addEventListener("click", (event) => {
        event.stopPropagation();
        setMenuOpen($("power-menu").classList.contains("hidden"));
    });

    $("power-menu").addEventListener("click", (event) => {
        const action = event.target.dataset.action;
        if (!action) return;
        setMenuOpen(false);
        askConfirmation(action);
    });

    // returnValue is "confirm" only when the confirm button was pressed,
    // not for Cancel or the Escape key
    $("power-dialog").addEventListener("close", () => {
        const action = pending;
        pending = null;
        if ($("power-dialog").returnValue === "confirm" && action) run(action);
        $("power-dialog").returnValue = "";
    });

    document.addEventListener("click", () => setMenuOpen(false));
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") setMenuOpen(false);
    });
}
