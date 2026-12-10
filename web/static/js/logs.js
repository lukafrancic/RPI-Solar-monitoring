// Logs: the newest entries of the device's log file.

import { $, api } from "./util.js";

const REFRESH = 5_000;      // ms
const LEVEL_NAMES = { D: "Debug", I: "Info", W: "Warning", E: "Error", C: "Fatal" };

let visible = false;
let requestId = 0;
let searchTimer;

function cell(className, text) {
    const element = document.createElement("span");
    element.className = className;
    element.textContent = text;
    return element;
}

function draw(entries) {
    const list = $("logs-list");
    if (entries.length === 0) {
        const empty = document.createElement("div");
        empty.className = "log-empty";
        empty.textContent = "No log entries";
        list.replaceChildren(empty);
        return;
    }

    const rows = [];
    for (let i = entries.length - 1; i >= 0; i--) {     // newest first
        const entry = entries[i];
        const row = document.createElement("div");
        row.className = "log-row";
        row.dataset.level = entry.level;
        row.append(
            // "2026-11-14 12:00:05" -> "14.11. 12:00:05"
            cell("log-time", entry.time.replace(
                /^\d+-(\d+)-(\d+) /, (_, month, day) => `${day}.${month}. `)),
            cell("log-level", LEVEL_NAMES[entry.level] ?? entry.level),
            cell("log-source", entry.source),
            cell("log-msg", entry.msg));
        rows.push(row);
    }
    list.replaceChildren(...rows);
}

async function load() {
    const id = ++requestId;
    const query = new URLSearchParams({
        level: $("logs-level").value,
        search: $("logs-search").value.trim(),
        limit: "300",
    });
    try {
        const entries = await api(`/api/logs?${query}`);
        if (id === requestId) draw(entries);
    } catch (error) {
        // keep showing the old entries, the live indicator shows the problem
        console.warn("Loading logs failed:", error.message);
    }
}

export function init() {
    $("logs-level").addEventListener("change", load);
    $("logs-refresh").addEventListener("click", load);
    $("logs-search").addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(load, 300);
    });

    setInterval(() => {
        if (visible && $("logs-auto").checked && !document.hidden) load();
    }, REFRESH);
}

/** Called when the screen is opened or left. */
export function show(isVisible) {
    visible = isVisible;
    if (visible) load();
}
