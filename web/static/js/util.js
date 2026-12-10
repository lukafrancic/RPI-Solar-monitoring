// Small helpers shared by all the screens.

export const $ = (id) => document.getElementById(id);

/**
 * fetch() that returns the parsed JSON and throws an Error with a readable
 * message when the request fails.
 */
export async function api(url, { method = "GET", body } = {}) {
    const options = { method };
    if (body !== undefined) {
        options.headers = { "Content-Type": "application/json" };
        options.body = JSON.stringify(body);
    }

    let response;
    try {
        response = await fetch(url, options);
    } catch {
        throw new Error("Device is not reachable");
    }

    if (!response.ok) {
        let detail = `${response.status} ${response.statusText}`;
        try {
            const data = await response.json();
            if (typeof data.detail === "string") {
                detail = data.detail;
            } else if (Array.isArray(data.detail)) {
                // FastAPI validation errors: name the fields that are wrong
                detail = data.detail
                    .map((e) => `${e.loc.slice(1).join(".")}: ${e.msg}`)
                    .join("; ");
            }
        } catch { /* no JSON body, keep the status text */ }
        throw new Error(detail);
    }
    return response.json();
}

let toastTimer;

export function toast(message, isError = false) {
    const element = $("toast");
    element.textContent = message;
    element.classList.toggle("error", isError);
    element.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(
        () => element.classList.add("hidden"), isError ? 8000 : 3000);
}

export function formatWatts(value) {
    return `${Math.round(value).toLocaleString()} W`;
}

export function formatEnergy(wattHours) {
    const kwh = wattHours / 1000;
    const digits = kwh < 10 ? 2 : kwh < 100 ? 1 : 0;
    return `${kwh.toLocaleString(undefined, {
        minimumFractionDigits: digits, maximumFractionDigits: digits })} kWh`;
}

/** 75 -> "1 min", 7300 -> "2 h 1 min", 200000 -> "2 d 7 h" */
export function formatDuration(seconds) {
    seconds = Math.max(0, Math.round(seconds));
    if (seconds < 60) return `${seconds} s`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} h ${minutes % 60} min`;
    return `${Math.floor(hours / 24)} d ${hours % 24} h`;
}

const pad = (n) => String(n).padStart(2, "0");

export function formatTime(date, withSeconds = false) {
    const text = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
    return withSeconds ? `${text}:${pad(date.getSeconds())}` : text;
}

export function formatDate(date) {
    return `${date.getDate()}. ${date.getMonth() + 1}.`;
}

export function formatDateTime(date) {
    return `${formatDate(date)} ${formatTime(date)}`;
}
