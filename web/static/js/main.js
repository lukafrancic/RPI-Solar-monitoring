// Entry point: starts every part of the page and switches between the
// screens. The shown screen follows the address (#dashboard, #history, ...),
// so the browser's back button and a page reload keep working.

import * as config from "./config.js";
import * as dashboard from "./dashboard.js";
import * as history from "./history.js";
import * as live from "./live.js";
import * as logs from "./logs.js";
import * as power from "./power.js";
import { $ } from "./util.js";

const SCREENS = ["dashboard", "history", "logs", "config"];

// screens that load data when they are opened
const LOADERS = { history, logs };

function setMenuOpen(open) {
    $("side-menu").classList.toggle("open", open);
    $("menu-button").setAttribute("aria-expanded", open);
}

function showScreen() {
    const name = location.hash.slice(1);
    const current = SCREENS.includes(name) ? name : "dashboard";

    for (const screen of SCREENS) {
        $(`screen-${screen}`).classList.toggle("hidden", screen !== current);
        LOADERS[screen]?.show(screen === current);
    }
    for (const link of $("side-menu").children) {
        link.classList.toggle("current", link.hash === `#${current}`);
    }
    setMenuOpen(false);
}

$("menu-button").addEventListener("click", (event) => {
    event.stopPropagation();
    setMenuOpen(!$("side-menu").classList.contains("open"));
});
document.addEventListener("click", () => setMenuOpen(false));
window.addEventListener("hashchange", showScreen);

dashboard.init();
history.init();
logs.init();
config.init();
power.init();
live.start();
showScreen();
