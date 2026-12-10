// The WebSocket connection to the device.
//
// The device sends two kinds of messages:
//   {type: "status", ...}  every few seconds, shows that the program runs
//   {type: "data", ...}    the power values, whenever there are new ones
//
// The connection is opened again automatically when it gets lost, and it is
// considered dead when nothing arrived for SILENCE_LIMIT.

const SILENCE_LIMIT = 12_000;       // ms, the device sends every 3 s
const RETRY_MIN = 1_000;
const RETRY_MAX = 15_000;

const listeners = { data: [], status: [], connection: [] };

let socket = null;
let retryDelay = RETRY_MIN;
let lastMessage = 0;
let connected = false;

/** Call `callback` for every "data" / "status" message or "connection" change. */
export function on(event, callback) {
    listeners[event].push(callback);
}

export function isConnected() {
    return connected;
}

/** Send an object to the device. Returns false when not connected. */
export function send(message) {
    if (!connected) return false;
    socket.send(JSON.stringify(message));
    return true;
}

function emit(event, payload) {
    for (const callback of listeners[event]) {
        try {
            callback(payload);
        } catch (error) {
            console.error(`Error in ${event} listener`, error);
        }
    }
}

function setConnected(value) {
    if (connected === value) return;
    connected = value;
    emit("connection", value);
}

function connect() {
    const protocol = location.protocol === "https:" ? "wss://" : "ws://";
    const ws = new WebSocket(`${protocol}${location.host}/ws`);
    socket = ws;

    ws.onopen = () => {
        retryDelay = RETRY_MIN;
        lastMessage = Date.now();
        setConnected(true);
    };

    ws.onmessage = (event) => {
        lastMessage = Date.now();
        let message;
        try {
            message = JSON.parse(event.data);
        } catch {
            return;
        }
        if (message.type in listeners) emit(message.type, message);
    };

    ws.onclose = () => {
        if (socket !== ws) return;      // an old socket that was replaced
        socket = null;
        setConnected(false);
        setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, RETRY_MAX);
    };
}

export function start() {
    connect();

    // A connection can die without the browser noticing (device powered
    // off, wifi gone). Close it ourselves then, which starts the retries.
    setInterval(() => {
        if (connected && Date.now() - lastMessage > SILENCE_LIMIT) {
            socket.close();
            socket.onclose();
        }
    }, 2_000);
}
