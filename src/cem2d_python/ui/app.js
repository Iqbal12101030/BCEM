"use strict";
const $ = id => document.getElementById(id);
const key = new URLSearchParams(location.search).get("key") || "";
const FONT = '"Segoe UI", system-ui, sans-serif';
const PHASES = {
  empty: "Ready", ready: "Ready", running: "Running", pausing: "Pausing",
  choose: "Choose area", paused: "Paused", complete: "Complete", stopped: "Stopped",
};
const FRAME = 9;   // map frame width, px
let config, status, map, plot, waiting = false, lastError = 0;
let chooser = null;   // map for choosing a coast area

/* Settings */

const fields = () => Object.keys(config.settings).filter(name => !RADIOS.includes(name));
const RADIOS = ["wave_mode", "dem_source"];
const picked = name => document.querySelector(`[name=${name}]:checked`).value;
const waveMode = () => picked("wave_mode");

function readSettings() {
  const values = Object.fromEntries(RADIOS.map(name => [name, picked(name)]));
  for (const name of fields()) {
    values[name] = $(name).type === "checkbox" ? $(name).checked : $(name).value;
  }
  return values;
}

function showSettings() {
  const mode = waveMode();
  $("dem-file").hidden = picked("dem_source") !== "file";
  $("wave-values").hidden = mode === "file";
  $("wave-record").hidden = mode !== "file";
  $("wave-values").classList.toggle("three", mode === "manual");
  document.querySelectorAll("[data-mode]").forEach(e => { e.hidden = e.dataset.mode !== mode; });
  document.querySelectorAll("[data-if]").forEach(e => { e.hidden = !$(e.dataset.if).checked; });
}

/* Commands */

function problem(title, text) {
  $("problem").querySelector("h2").textContent = title;
  $("problem").querySelector("p").textContent = text;
  if (!$("problem").open) $("problem").showModal();
}

const TITLES = {
  load: "DEM load failed", run: "Check the settings", save: "Save failed",
  use: "Area not loaded", browse: "Browse failed", "browse-wave": "Browse failed", pause: "Pause failed",
};

async function post(name, values) {
  const reply = await fetch("/" + name, {
    method: "POST", headers: { "X-BCEM-Key": key }, body: JSON.stringify(values),
  });
  return [reply.ok, await reply.json()];
}

async function command(name) {
  waiting = name !== "pause";
  showButtons();
  try {
    const [ok, data] = await post(name, name === "use"
      ? { points: chooser.points, settings: readSettings() } : readSettings());
    if (!ok) problem(TITLES[name], data.error || "Unexpected error");
    else if (data.path) {
      const field = $(name === "browse" ? "dem_path" : "wave_file");
      field.value = field.title = data.path;
      field.scrollLeft = field.scrollWidth;   // show the file name, not the folders
    }
  } catch {
    problem("BCEM is not running", "Close this window and open BCEM again.");
  } finally {
    waiting = false;
    showButtons();
  }
}

function showButtons() {
  const running = Boolean(status && status.running);
  document.querySelectorAll("[data-command]").forEach(button => {
    const name = button.dataset.command;
    button.disabled = name === "pause" ? !running || status.phase === "pausing"
      : running || waiting || (name === "save" && !map)
      || (name === "run" && Boolean(chooser)) || (name === "use" && !(chooser && chooser.outline));
  });
}

/* Status */

function showStatus() {
  const { phase, day, target } = status;
  $("phase").textContent = PHASES[phase];
  $("phase").dataset.phase = phase;
  $("day").textContent = map ? `Day ${day.toLocaleString("en")}` : "";
  if (map && target) {
    const small = document.createElement("small");
    small.textContent = ` of ${target.toLocaleString("en")}`;
    $("day").append(small);
  }
  const percent = target ? Math.min(100, 100 * day / target) : 0;
  $("progress").value = percent;
  $("progress-text").textContent = target
    ? `Day ${day.toLocaleString("en")} of ${target.toLocaleString("en")}` : "Not started";
  $("percent").textContent = target ? `${Math.floor(percent)}%` : "";
  $("message").textContent = status.message;
  $("level").textContent = map ? `Water level ${map.level.toFixed(3)} m` : "";
  showButtons();
  if (status.error && status.error.id > lastError) {
    lastError = status.error.id;
    problem(status.error.title, status.error.text);
  }
}

function receive(data) {
  status = data;
  choose(data.choosing);
  if (data.map) {
    map = data.map;
    const bytes = Uint8Array.from(atob(map.z), c => c.charCodeAt(0));
    map.z = new Float64Array(bytes.buffer);
    if (!chooser) draw();
  }
  showStatus();
}

/* Map */

function blend(stops, fraction) {
  const f = Math.max(0, Math.min(1, fraction));
  for (let i = 1; i < stops.length; i++) {
    const [x0, a] = stops[i - 1], [x1, b] = stops[i];
    if (f <= x1) return a.map((v, k) => Math.round(v + (f - x0) / (x1 - x0) * (b[k] - v)));
  }
  return stops[stops.length - 1][1];
}

/* Blue for cells under water, tan to brown for dry land, split where the model
   splits them: at the current water level plus the wet/dry limit. */
const wet = z => z < map.level + config.land_min;

function color(z, [low, high], sea = wet(z)) {
  const end = sea ? low : high;
  return blend(sea ? config.sea : config.land, end === map.level ? 0 : (z - map.level) / (end - map.level));
}

function canvas(id) {
  const element = $(id), box = element.getBoundingClientRect(), ratio = devicePixelRatio || 1;
  element.width = Math.round(box.width * ratio);
  element.height = Math.round(box.height * ratio);
  const c = element.getContext("2d");
  c.scale(ratio, ratio);
  return [c, box.width, box.height];
}

function step(span, count) {
  const unit = 10 ** Math.floor(Math.log10(span / count));
  return [1, 2, 5, 10].map(m => m * unit).find(v => v >= span / count * 0.999);
}

function terrain(view) {
  const image = document.createElement("canvas");
  const [bottom, top] = view.rows, rows = top - bottom;
  image.width = map.nx;
  image.height = rows;
  const c = image.getContext("2d"), pixels = c.createImageData(map.nx, rows);
  view.min = Infinity;
  view.max = -Infinity;
  for (let x = 0; x < map.nx; x++) {
    for (let y = bottom; y < top; y++) {
      const z = map.z[x * map.ny + y];
      view.min = Math.min(view.min, z);
      view.max = Math.max(view.max, z);
      pixels.data.set([...color(z, view.limits), 255], 4 * ((top - 1 - y) * map.nx + x));
    }
  }
  c.putImageData(pixels, 0, 0);
  return image;
}

function shoreline(c, segments, ink, p) {
  c.beginPath();
  for (const [a, b] of segments) {
    c.moveTo(p.x0 + (a[0] + 0.5) * p.w / map.nx, p.y0 + (p.top - a[1] - 0.5) * p.h / p.rows);
    c.lineTo(p.x0 + (b[0] + 0.5) * p.w / map.nx, p.y0 + (p.top - b[1] - 0.5) * p.h / p.rows);
  }
  c.lineCap = "round";
  for (const [style, width] of [["#fffd", 5.6], [ink, 3]]) {
    c.strokeStyle = style;
    c.lineWidth = width;
    c.stroke();
  }
}

function axes(c, p) {
  const km = map.cell / 1000, right = map.nx * km, low = p.bottom * km, high = p.top * km;
  const decimals = s => Math.max(0, -Math.floor(Math.log10(s) + 1e-9));
  c.fillStyle = "#1b2b36";
  c.font = `13px ${FONT}`;
  c.textAlign = "center";
  c.textBaseline = "top";
  const dx = step(right, Math.min(10, p.w / 110)), dy = step(high - low, Math.min(10, p.h / 55));
  for (let i = 0; i * dx <= right + 1e-9; i++) {
    const x = p.x0 + i * dx / right * p.w;
    c.fillRect(x - 0.5, p.y0 + p.h + FRAME, 1, 5);
    c.fillText((i * dx).toFixed(decimals(dx)), x, p.y0 + p.h + FRAME + 7);
  }
  c.textAlign = "right";
  c.textBaseline = "middle";
  let widest = 0;
  for (let i = Math.ceil(low / dy - 1e-9); i * dy <= high + 1e-9; i++) {
    const y = p.y0 + (high - i * dy) / (high - low) * p.h, text = (i * dy).toFixed(decimals(dy));
    c.fillRect(p.x0 - FRAME - 5, y - 0.5, 5, 1);
    c.fillText(text, p.x0 - FRAME - 8, y);
    widest = Math.max(widest, c.measureText(text).width);
  }
  c.font = `600 13px ${FONT}`;
  c.textAlign = "center";
  c.fillText("Alongshore distance (km)", p.x0 + p.w / 2, p.y0 + p.h + FRAME + 34);
  c.save();
  c.translate(13, p.y0 + p.h / 2);
  c.rotate(-Math.PI / 2);
  c.fillText("Cross-shore distance (km)", 0, 0);
  c.restore();
}

function corners(c, p, labels) {
  c.font = `600 11px ${FONT}`;
  c.textAlign = "left";
  c.textBaseline = "middle";
  for (const [name, place] of Object.entries(labels)) {
    const text = map.compass ? `${name} ${place}` : place, width = c.measureText(text).width + 10;
    const x = name[1] === "W" ? p.x0 + 6 : p.x0 + p.w - width - 6;
    const y = name[0] === "N" ? p.y0 + 6 : p.y0 + p.h - 24;
    c.fillStyle = "#fffe";
    c.fillRect(x, y, width, 18);
    c.fillStyle = "#1b2b36";
    c.fillText(text, x + 5, y + 9.5);
  }
}

function draw() {
  if (chooser) return drawChooser();
  if (!map) return;
  $("empty").hidden = true;
  const name = $("focus").checked ? "focus" : "full";
  const [low, high] = map.limits[name];
  const view = { rows: map.rows[name], limits: [Math.min(low, map.level), Math.max(high, map.level)] };
  const image = terrain(view);
  $("scale").hidden = !$("show-scale").checked;
  if ($("show-scale").checked) scale(view);

  const [c, width, height] = canvas("map");
  const [bottom, top] = view.rows;
  const p = plot = { x0: 67, y0: 11, w: width - 98, h: height - 66, bottom, top, rows: top - bottom };
  if (p.w < 100 || p.h < 80) { plot = null; return; }
  c.fillStyle = "#0f2a3d";
  c.fillRect(p.x0 - FRAME, p.y0 - FRAME, p.w + 2 * FRAME, p.h + 2 * FRAME);
  c.save();
  c.beginPath();
  c.rect(p.x0, p.y0, p.w, p.h);
  c.clip();
  c.imageSmoothingEnabled = false;
  c.drawImage(image, p.x0, p.y0, p.w, p.h);
  if ($("show-initial").checked) shoreline(c, map.initial, "#ed122e", p);
  if ($("show-current").checked) shoreline(c, map.current, "#6326bc", p);
  corners(c, p, map.corners[name]);
  c.restore();
  axes(c, p);
}

function scale({ limits, min, max }) {
  const [c, width] = canvas("scale");
  const [low, high] = limits, left = 22, right = width - 22, y = 20, h = 14;
  const parts = [];
  if (wet(min)) parts.push(["Seabed (m)", low, map.level]);
  if (!wet(max)) parts.push(["Land (m)", map.level, high]);
  const size = (right - left) / parts.length;
  const number = v => {
    const mark = v === low && min < v ? "≤ " : v === high && max > v ? "≥ " : "";
    const text = Math.abs(v).toLocaleString("en", { maximumFractionDigits: 1 });
    return mark + (v < 0 && text !== "0" ? "−" : "") + text;
  };
  c.font = `12px ${FONT}`;
  c.textAlign = "center";
  c.textBaseline = "middle";
  parts.forEach(([title, from, to], i) => {
    const x = left + i * size, sea = title[0] === "S";
    for (let k = 0; k < size; k++) {
      const z = from + (to - from) * k / size;
      c.fillStyle = `rgb(${color(z, limits, sea)})`;
      c.fillRect(x + k, y, Math.min(1.5, size - k), h);
    }
    c.fillStyle = "#51626e";
    c.fillText(title, x + size / 2, 10);
    c.fillStyle = "#1b2b36";
    const ticks = i ? [0.5, 1] : [0, 0.5, 1];
    for (const f of ticks) {
      c.fillRect(x + f * size - 0.5, y + h, 1, 4);
      c.fillText(number(from + (to - from) * f), x + f * size, y + h + 12);
    }
  });
}

function hover(event) {
  $("cursor").textContent = "";
  if (chooser || !plot) return;
  const x = Math.floor((event.offsetX - plot.x0) / plot.w * map.nx);
  const y = Math.ceil(plot.top - (event.offsetY - plot.y0) / plot.h * plot.rows) - 1;
  if (x < 0 || x >= map.nx || y < plot.bottom || y >= plot.top) return;
  const km = i => ((i + 0.5) * map.cell / 1000).toFixed(2);
  $("cursor").textContent = `Cursor  x ${km(x)} km   y ${km(y)} km   z ${map.z[x * map.ny + y].toFixed(2)} m`;
}

/* Choosing a coast area */

const EDGE = 12;   // space around the chooser map, px

function choose(info) {
  if (!info) {
    if (!chooser) return;
    chooser = null;
    $("area").hidden = $("hint").hidden = true;
    $("layers").hidden = false;
    $("map").classList.remove("choosing");
    return requestAnimationFrame(draw);
  }
  if (chooser && chooser.id === info.id) return;
  const [left, bottom, right, top] = info.bounds;
  chooser = { ...info, points: [], outline: null, image: null,
    stretch: info.degrees ? Math.cos((bottom + top) / 2 * Math.PI / 180) : 1 };
  $("cell").value = Math.max(info.cell, 10);
  $("area-text").textContent = info.assumed;
  $("area").hidden = $("hint").hidden = $("layers").hidden = false;
  $("layers").hidden = $("empty").hidden = true;
  $("map").classList.add("choosing");
  requestAnimationFrame(wholeMap);
}

/* x, y = map coordinates in the middle of the window; size = map units per pixel, north-south */
function wholeMap() {
  const [left, bottom, right, top] = chooser.bounds, box = $("map").getBoundingClientRect();
  chooser.x = (left + right) / 2;
  chooser.y = (bottom + top) / 2;
  chooser.size = Math.max((right - left) * chooser.stretch / (box.width - 2 * EDGE),
    (top - bottom) / (box.height - 2 * EDGE));
  chooser.largest = chooser.size * 1.5;
  moved();
}

const toScreen = ([x, y]) => {
  const box = $("map").getBoundingClientRect();
  return [box.width / 2 + (x - chooser.x) * chooser.stretch / chooser.size,
    box.height / 2 - (y - chooser.y) / chooser.size];
};

function toMap(px, py) {
  const box = $("map").getBoundingClientRect();
  return [chooser.x + (px - box.width / 2) * chooser.size / chooser.stretch,
    chooser.y - (py - box.height / 2) * chooser.size];
}

let timer, asked = 0;
function moved() {
  drawChooser();
  clearTimeout(timer);
  timer = setTimeout(loadView, 160);
}

async function loadView() {
  if (!chooser) return;
  const box = $("map").getBoundingClientRect(), turn = ++asked, current = chooser;
  const [left, top] = toMap(0, 0), [right, bottom] = toMap(box.width, box.height);
  const [ok, data] = await post("view", { box: [left, bottom, right, top],
    width: Math.round(box.width), height: Math.round(box.height) });
  if (turn !== asked || chooser !== current) return;
  if (!ok) return problem("Map not drawn", data.error);
  const z = new Float32Array(Uint8Array.from(atob(data.z), c => c.charCodeAt(0)).buffer);
  const image = document.createElement("canvas"), [low, high] = data.limits;
  image.width = data.width;
  image.height = data.height;
  const c = image.getContext("2d"), pixels = c.createImageData(data.width, data.height);
  const shades = [config.sea, config.land].map(stops =>
    Array.from({ length: 256 }, (_, i) => blend(stops, i / 255)));
  for (let i = 0; i < z.length; i++) {
    const v = z[i], sea = v < config.land_min, end = sea ? low : high;
    const rgb = v !== v ? [236, 239, 241]
      : shades[sea ? 0 : 1][end ? Math.max(0, Math.min(255, Math.round(255 * v / end))) : 0];
    pixels.data[4 * i] = rgb[0];
    pixels.data[4 * i + 1] = rgb[1];
    pixels.data[4 * i + 2] = rgb[2];
    pixels.data[4 * i + 3] = 255;
  }
  c.putImageData(pixels, 0, 0);
  chooser.image = image;
  chooser.corners = [[left, top], [right, bottom]];
  drawChooser();
}

function drawChooser() {
  const [c, width, height] = canvas("map");
  c.fillStyle = "#eceff1";
  c.fillRect(0, 0, width, height);
  if (chooser.image) {
    const [x0, y0] = toScreen(chooser.corners[0]), [x1, y1] = toScreen(chooser.corners[1]);
    c.imageSmoothingEnabled = false;
    c.drawImage(chooser.image, x0, y0, x1 - x0, y1 - y0);
  }
  if (chooser.outline) {
    const corners = chooser.outline.map(toScreen);
    c.beginPath();
    corners.forEach(p => c.lineTo(...p));
    c.closePath();
    c.fillStyle = "#ffffff38";
    c.fill();
    c.strokeStyle = "#0f2a3d";
    c.lineWidth = 2;
    c.stroke();
    const middle = [0, 1].map(k => (corners[0][k] + corners[1][k]) / 2);
    c.font = `600 13px ${FONT}`;
    c.textAlign = "center";
    c.textBaseline = "middle";
    c.lineWidth = 4;
    c.strokeStyle = "#fff";
    c.strokeText("Sea side", ...middle);
    c.fillStyle = "#0f2a3d";
    c.fillText("Sea side", ...middle);
  }
  const points = chooser.points.map(toScreen);
  for (const [ink, line] of [["#fff", 6], ["#ed122e", 3]]) {
    c.strokeStyle = c.fillStyle = ink;
    c.lineWidth = line;
    c.beginPath();
    points.forEach(p => c.lineTo(...p));
    c.stroke();
    for (const p of points) {
      c.beginPath();
      c.arc(...p, line === 6 ? 7 : 5, 0, 7);
      c.fill();
    }
  }
  mapScale(c, height);
}

function mapScale(c, height) {
  const metres = chooser.size * chooser.metres;
  const length = step(metres * 480, 4), px = length / metres;
  const text = length >= 1000 ? `${length / 1000} km` : `${length} m`;
  c.fillStyle = "#fffd";
  c.fillRect(14, height - 44, px + 20, 32);
  c.fillStyle = "#1b2b36";
  c.fillRect(24, height - 22, px, 3);
  c.font = `12px ${FONT}`;
  c.textAlign = "center";
  c.textBaseline = "middle";
  c.fillText(text, 24 + px / 2, height - 32);
}

async function outline() {
  if (!chooser || chooser.points.length < 2) return;
  const current = chooser;
  const [ok, data] = await post("outline", { points: chooser.points, settings: readSettings() });
  if (chooser !== current) return;
  chooser.outline = ok ? data.outline : null;
  $("area-text").textContent = ok
    ? `${data.length.toFixed(1)} km of coast, sea toward ${data.bearing}° from north` : data.error;
  showButtons();
  drawChooser();
}

let drag = null;
function press(event) {
  if (chooser && event.button === 0) drag = { x: event.offsetX, y: event.offsetY, far: false };
}

function slide(event) {
  if (!chooser || !drag || !(event.buttons & 1)) return;
  const dx = event.offsetX - drag.x, dy = event.offsetY - drag.y;
  if (!drag.far && Math.hypot(dx, dy) < 4) return;
  chooser.x -= dx * chooser.size / chooser.stretch;
  chooser.y += dy * chooser.size;
  drag = { x: event.offsetX, y: event.offsetY, far: true };
  moved();
}

function release(event) {
  if (chooser && drag && !drag.far) {
    if (chooser.points.length > 1) chooser.points = [];
    chooser.points.push(toMap(event.offsetX, event.offsetY));
    chooser.outline = null;
    showButtons();
    drawChooser();
    outline();
  }
  drag = null;
}

function wheel(event) {
  if (!chooser) return;
  event.preventDefault();
  const [x, y] = toMap(event.offsetX, event.offsetY);
  chooser.size = Math.min(chooser.largest, Math.max(chooser.largest / 5000,
    chooser.size * Math.exp(Math.max(-120, Math.min(120, event.deltaY)) * 0.003)));
  const [u, v] = toMap(event.offsetX, event.offsetY);
  chooser.x += x - u;
  chooser.y += y - v;
  moved();
}

/* Start */

async function start() {
  config = await (await fetch(`/config?key=${encodeURIComponent(key)}`)).json();
  for (const name of fields()) {
    if ($(name).type === "checkbox") $(name).checked = config.settings[name];
    else $(name).value = config.settings[name];
  }
  for (const name of RADIOS) {
    document.querySelector(`[name=${name}][value=${config.settings[name]}]`).checked = true;
  }
  showSettings();
  $("settings").addEventListener("change", showSettings);
  $("settings").addEventListener("submit", event => event.preventDefault());
  document.querySelectorAll("[data-command]").forEach(button =>
    button.addEventListener("click", () => command(button.dataset.command)));
  $("layers").addEventListener("change", draw);
  $("map").addEventListener("mousemove", hover);
  $("map").addEventListener("mouseleave", () => { $("cursor").textContent = ""; });
  $("map").addEventListener("pointerdown", press);
  $("map").addEventListener("pointermove", slide);
  $("map").addEventListener("pointerup", release);
  $("map").addEventListener("wheel", wheel, { passive: false });
  $("whole").addEventListener("click", wholeMap);
  $("area").addEventListener("change", outline);
  new ResizeObserver(draw).observe($("map-area"));
  addEventListener("resize", draw);
  const events = new EventSource(`/events?key=${encodeURIComponent(key)}`);
  events.onmessage = event => receive(JSON.parse(event.data));
  if (config.settings.dem_source === "bangladesh" && !config.started) command("load");
  events.onerror = () => { $("message").textContent = "BCEM is not running"; };
}
start();
