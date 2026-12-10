// A small line chart drawn as SVG, without any external library (the PI
// has to work without internet access).
//
//   const chart = createLineChart(element);
//   chart.draw({
//       start, end,            // shown time span, epoch seconds
//       maxGap,                // seconds, longer holes break the line
//       t: [...],              // epoch seconds
//       series: [{ label, color, values: [...] }, ...],
//       formatValue,           // number -> text for the tooltip
//   });

import { formatDate, formatDateTime, formatTime } from "./util.js";

const SVG = "http://www.w3.org/2000/svg";
const MARGIN = { top: 10, right: 14, bottom: 24, left: 48 };
const HOUR = 3600;
const DAY = 86400;
const TIME_STEPS = [300, 600, 900, 1800, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR,
                    12 * HOUR, DAY, 2 * DAY, 7 * DAY];

function svg(tag, attributes = {}, parent = null) {
    const element = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) {
        element.setAttribute(key, value);
    }
    if (parent) parent.appendChild(element);
    return element;
}

/** Round tick values (1, 2, 2.5 or 5 times a power of ten) covering min..max. */
function niceTicks(min, max, count = 5) {
    const raw = (max - min) / count || 1;
    const power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].find((m) => m * power >= raw) * power;
    const ticks = [];
    for (let v = Math.floor(min / step) * step; v < max + step; v += step) {
        ticks.push(Math.round(v * 1e6) / 1e6);
    }
    return ticks;
}

/** Tick times at round local clock times. */
function timeTicks(start, end, count) {
    const step = TIME_STEPS.find((s) => (end - start) / s <= count)
        ?? TIME_STEPS.at(-1);
    const ticks = [];
    const date = new Date(start * 1000);

    if (step >= DAY) {
        date.setHours(0, 0, 0, 0);
        const days = step / DAY;
        for (; date.getTime() / 1000 <= end; date.setDate(date.getDate() + days)) {
            if (date.getTime() / 1000 >= start) ticks.push(date.getTime() / 1000);
        }
    } else {
        // count from local midnight, so the ticks land on round hours
        date.setHours(0, 0, 0, 0);
        const midnight = date.getTime() / 1000;
        let t = midnight + Math.ceil((start - midnight) / step) * step;
        for (; t <= end; t += step) ticks.push(t);
    }
    return { ticks, step };
}

function axisNumber(value, compact) {
    if (!compact) return value.toLocaleString();
    return value === 0 ? "0" : `${value / 1000}K`;
}

/** Index of the entry in the sorted array that is closest to value. */
function nearestIndex(sorted, value) {
    let low = 0;
    let high = sorted.length - 1;
    while (high - low > 1) {
        const middle = (low + high) >> 1;
        if (sorted[middle] < value) low = middle; else high = middle;
    }
    return value - sorted[low] <= sorted[high] - value ? low : high;
}

export function createLineChart(container) {
    let model = null;
    let hover = null;       // function(clientX) or null

    function draw(newModel) {
        model = newModel;
        render();
    }

    function render() {
        container.replaceChildren();
        hover = null;
        if (!model) return;

        const width = container.clientWidth;
        const height = container.clientHeight;
        if (width < 50 || height < 50) return;     // screen is hidden

        const { start, end, t, series } = model;
        const left = MARGIN.left;
        const right = width - MARGIN.right;
        const top = MARGIN.top;
        const bottom = height - MARGIN.bottom;

        // ---- scales ----
        let min = 0;
        let max = 0;
        for (const s of series) {
            for (const v of s.values) {
                if (v < min) min = v;
                if (v > max) max = v;
            }
        }
        if (min === max) max = 100;
        const yTicks = niceTicks(min, max);
        min = yTicks[0];
        max = yTicks.at(-1);
        const x = (time) => left + (time - start) / (end - start) * (right - left);
        const y = (value) => bottom - (value - min) / (max - min) * (bottom - top);

        const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img",
            "aria-label": series.map((s) => s.label).join(", ") + " over time" });

        // ---- grid and axes ----
        const compact = Math.max(Math.abs(min), Math.abs(max)) >= 10000;
        for (const value of yTicks) {
            svg("line", { x1: left, x2: right, y1: y(value), y2: y(value),
                class: value === 0 ? "zero-line" : "grid-line" }, root);
            svg("text", { x: left - 6, y: y(value) + 4, "text-anchor": "end",
                class: "tick" }, root).textContent = axisNumber(value, compact);
        }

        const { ticks, step } = timeTicks(
            start, end, Math.max(2, Math.floor((right - left) / 80)));
        for (const time of ticks) {
            const date = new Date(time * 1000);
            const midnight = date.getHours() === 0 && date.getMinutes() === 0;
            const label = step >= DAY || (midnight && end - start > DAY)
                ? formatDate(date) : formatTime(date);
            svg("text", { x: x(time), y: height - 6, "text-anchor": "middle",
                class: "tick" }, root).textContent = label;
        }

        // ---- lines ----
        for (const s of series) {
            let path = "";
            for (let i = 0; i < t.length; i++) {
                const gap = i === 0 || t[i] - t[i - 1] > model.maxGap;
                const point = `${x(t[i]).toFixed(1)} ${y(s.values[i]).toFixed(1)}`;
                // a lone point between two gaps gets a zero length line,
                // which the round line caps turn into a dot
                path += gap ? `M${point}h0` : `L${point}`;
            }
            svg("path", { d: path, class: "line", stroke: s.color }, root);
        }

        // ---- hover: crosshair, dots and a tooltip with every series ----
        const cross = svg("line", { y1: top, y2: bottom, class: "cross",
            visibility: "hidden" }, root);
        const dots = series.map((s) => svg("circle", { r: 4, class: "dot",
            fill: s.color, visibility: "hidden" }, root));
        container.appendChild(root);

        if (t.length === 0) {
            const empty = document.createElement("div");
            empty.className = "chart-empty";
            empty.textContent = "No data in this period";
            container.appendChild(empty);
            return;
        }

        const tip = document.createElement("div");
        tip.className = "chart-tip hidden";
        container.appendChild(tip);

        const hide = () => {
            tip.classList.add("hidden");
            cross.setAttribute("visibility", "hidden");
            dots.forEach((dot) => dot.setAttribute("visibility", "hidden"));
        };

        hover = (clientX) => {
            const box = container.getBoundingClientRect();
            const time = start + (clientX - box.left - left)
                / (right - left) * (end - start);
            const i = nearestIndex(t, time);
            const px = x(t[i]);

            cross.setAttribute("x1", px);
            cross.setAttribute("x2", px);
            cross.setAttribute("visibility", "visible");
            series.forEach((s, n) => {
                dots[n].setAttribute("cx", px);
                dots[n].setAttribute("cy", y(s.values[i]));
                dots[n].setAttribute("visibility", "visible");
            });

            tip.replaceChildren();
            const head = document.createElement("div");
            head.className = "chart-tip-time";
            head.textContent = formatDateTime(new Date(t[i] * 1000));
            tip.appendChild(head);
            for (const s of series) {
                const row = document.createElement("div");
                row.className = "chart-tip-row";
                const key = document.createElement("span");
                key.className = "key";
                key.style.borderColor = s.color;
                const name = document.createElement("span");
                name.textContent = s.label;
                const value = document.createElement("strong");
                value.textContent = model.formatValue(s.values[i]);
                row.append(key, name, value);
                tip.appendChild(row);
            }
            tip.classList.remove("hidden");
            // next to the crosshair, on the side with more room
            const tipWidth = tip.offsetWidth;
            tip.style.left = px + 12 + tipWidth > width
                ? `${Math.max(0, px - 12 - tipWidth)}px` : `${px + 12}px`;
        };

        root.addEventListener("pointermove", (event) => hover(event.clientX));
        root.addEventListener("pointerdown", (event) => hover(event.clientX));
        root.addEventListener("pointerleave", hide);
    }

    new ResizeObserver(render).observe(container);

    return { draw };
}
