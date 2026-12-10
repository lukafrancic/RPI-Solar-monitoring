// History: energy sums and the power plot for a selected period.

import { createLineChart } from "./chart.js";
import { $, api, formatDateTime, formatEnergy, formatWatts, toast } from "./util.js";

const REFRESH = 60_000;     // ms, while looking at the current period

const SERIES = [
    { key: "pv", label: "Solar", color: "var(--series-pv)" },
    { key: "load", label: "House", color: "var(--series-load)" },
    { key: "grid", label: "Grid", color: "var(--series-grid)" },
];

let chart;
let hours = 24;
let end = null;             // epoch seconds, null = now
let visible = false;
let requestId = 0;

function drawLegend() {
    const legend = $("history-legend");
    for (const s of SERIES) {
        const item = document.createElement("span");
        item.className = "legend-item";
        const key = document.createElement("span");
        key.className = "key";
        key.style.borderColor = s.color;
        item.append(key, s.label);
        legend.appendChild(item);
    }
}

function drawTable(data) {
    const table = document.createElement("table");
    const head = table.createTHead().insertRow();
    for (const name of ["Time", ...SERIES.map((s) => `${s.label} [W]`)]) {
        const cell = document.createElement("th");
        cell.textContent = name;
        head.appendChild(cell);
    }
    const body = table.createTBody();
    for (let i = data.t.length - 1; i >= 0; i--) {     // newest first
        const row = body.insertRow();
        row.insertCell().textContent = formatDateTime(new Date(data.t[i] * 1000));
        for (const s of SERIES) {
            row.insertCell().textContent = data[s.key][i].toLocaleString();
        }
    }
    $("history-table").replaceChildren(table);
}

async function load() {
    const id = ++requestId;
    const element = $("history-chart");
    element.classList.add("loading");   // keep the old plot while loading

    let data;
    try {
        const query = end === null ? "" : `&end=${end}`;
        data = await api(`/api/history?hours=${hours}${query}`);
    } catch (error) {
        if (id === requestId) toast(`Loading history failed: ${error.message}`, true);
        return;
    } finally {
        if (id === requestId) element.classList.remove("loading");
    }
    if (id !== requestId) return;       // a newer request is on its way

    for (const key of ["pv", "load", "imported", "exported"]) {
        $(`energy-${key}`).textContent = formatEnergy(data.energy_wh[key]);
    }
    $("history-period").textContent =
        `${formatDateTime(new Date(data.start * 1000))} – ` +
        `${formatDateTime(new Date(data.end * 1000))}`;

    chart.draw({
        start: data.start,
        end: data.end,
        // values come once per `bucket`; allow a few missing ones
        maxGap: Math.max(3 * data.bucket, 600),
        t: data.t,
        series: SERIES.map((s) => ({ ...s, values: data[s.key] })),
        formatValue: formatWatts,
    });
    drawTable(data);
}

function updateButtons() {
    for (const button of $("history-range").children) {
        button.classList.toggle("selected", Number(button.dataset.hours) === hours);
    }
    $("history-next").disabled = end === null;
    $("history-now").disabled = end === null;
}

/** Move the period by `direction` times its own length. */
function shift(direction) {
    const now = Math.floor(Date.now() / 1000);
    end = (end ?? now) + direction * hours * 3600;
    if (end >= now) end = null;
    updateButtons();
    load();
}

export function init() {
    chart = createLineChart($("history-chart"));
    drawLegend();

    $("history-range").addEventListener("click", (event) => {
        const value = Number(event.target.dataset.hours);
        if (!value) return;
        hours = value;
        updateButtons();
        load();
    });
    $("history-prev").addEventListener("click", () => shift(-1));
    $("history-next").addEventListener("click", () => shift(1));
    $("history-now").addEventListener("click", () => {
        end = null;
        updateButtons();
        load();
    });

    setInterval(() => {
        if (visible && end === null && !document.hidden) load();
    }, REFRESH);
}

/** Called when the screen is opened or left. */
export function show(isVisible) {
    visible = isVisible;
    if (visible) load();
}
