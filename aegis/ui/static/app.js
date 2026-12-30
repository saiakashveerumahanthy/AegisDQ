"use strict";
// The page asks the API what is happening once a second and redraws only what changed.
// All text from the API is set with textContent, never as HTML.

const $ = id => document.getElementById(id);
const PROBLEMS = {SCHEMA_DRIFT: "A column was renamed or removed", TYPE_MISMATCH: "A column changed its type",
  NULL_SPIKE: "Too many values are empty", DUPLICATE_PK: "Some rows were delivered twice"};
const ENDINGS = {OPEN: ["Being repaired", "busy"], DIAGNOSING: ["Being repaired", "busy"], AWAITING_APPROVAL: ["Waiting for you", "wait"],
  APPROVED: ["Being repaired", "busy"], RESOLVED: ["Healed", "good"], REJECTED: ["Closed without a repair", "quiet"],
  NEEDS_HUMAN: ["Needs a person", "bad"], HEAL_FAILED: ["Repair failed", "bad"]};
const BREAKS = {
  rename: ["Rename a column", "The shop's developers call it something else now.", "amount", "order_total"],
  type: ["Turn dates into numbers", "Sign-up dates arrive in a new format.", "2026-01-31", "20260131"],
  nulls: ["Lose payment amounts", "Three in ten payments arrive with no amount.", "499.00", "(empty)"],
  duplicates: ["Send orders twice", "One order in twenty arrives again.", "#1042", "#1042 #1042"]};
const EXAMPLES = {TYPE_MISMATCH: BREAKS.type, NULL_SPIKE: BREAKS.nulls, DUPLICATE_PK: BREAKS.duplicates};

// phase -> what each part of the pipeline says: [tone, text]. A missing part shows its row count.
const LINE = {
  calm: {}, healed: {},
  refreshing: {raw: ["busy", "Copying"], clean: ["busy", "Building"]},
  resetting: {shop: ["busy", "Getting clean data"], raw: ["quiet", "Waiting"], clean: ["quiet", "Waiting"]},
  breaking: {shop: ["bad", "Changing the data"]},
  running: {shop: ["bad", "Sends broken data"], raw: ["busy", "Copying"], clean: ["busy", "Checking"]},
  writing: {shop: ["bad", "Sends broken data"], raw: ["bad", "Has broken data"], clean: ["bad", "Stopped"], bench: ["busy", "Writing a repair"]},
  testing: {shop: ["bad", "Sends broken data"], raw: ["bad", "Has broken data"], clean: ["bad", "Stopped"], bench: ["busy", "Testing the repair"]},
  deciding: {shop: ["bad", "Sends broken data"], raw: ["bad", "Has broken data"], clean: ["bad", "Stopped"], bench: ["good", "Repair works here"]},
  repairing: {clean: ["busy", "Being repaired"], reports: ["busy", "Being rebuilt"], bench: ["good", "Repair goes live"]},
  closed: {}, stuck: {},
  broken: {shop: ["bad", "Sends broken data"], raw: ["bad", "Has broken data"], clean: ["bad", "Not up to date"]},
};

let pinned = null, lastLive = null, busy = false, shown = "", cardsShown = "", state = null, pipeline = null, available = null, online = true;

async function call(path, body) {
  const reply = await fetch("/api/v1" + path, body && {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(typeof data.detail === "string" ? data.detail : `AegisDQ answered with an error (${reply.status}). The details are in its log.`);
  return data;
}

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

const number = value => value.toLocaleString("en");
const plural = (count, one, many) => `${number(count)} ${count === 1 ? one : many}`;
function duration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  return `${Math.floor(seconds / 3600)} h ${Math.floor(seconds % 3600 / 60)} min`;
}
const moment = value => new Date(value).toLocaleString("en-GB", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const between = (from, to) => (new Date(to) - new Date(from)) / 1000;

function say(message) {
  $("notice").textContent = message || "";
  $("notice").hidden = !message;
}

function change(target, before, after, label) {
  target.replaceChildren(...(label ? [make("span", "label", label)] : []), make("code", "", before), make("span", "arrow", "→"), make("code", "new", after));
}

function drawLine(phase) {
  const tables = pipeline?.tables || {}, total = prefix => Object.entries(tables).filter(([name]) => name.startsWith(prefix)).reduce((sum, [, n]) => sum + n, 0);
  const rows = {shop: "Live database", raw: `${number(total("raw."))} rows`, clean: `${number(total("staging."))} rows`,
    reports: `${number(tables["marts.fct_orders"] || 0)} orders`, bench: ""};
  const ran = "marts.fct_orders" in tables;
  if ((phase === "calm" && pipeline && !pipeline.healthy && ran && !pipeline.note) || phase === "closed" || phase === "stuck") phase = pipeline?.healthy ? "calm" : "broken";
  $("line").dataset.phase = phase;
  for (const at of Object.keys(rows)) {
    const [tone, text] = LINE[phase][at] || [ran || at === "shop" ? "good" : "quiet", rows[at]];
    const box = at === "bench" ? $("bench") : document.querySelector(`[data-at=${at}]`);
    box.dataset.tone = tone;
    $(`at-${at}`).textContent = text;
  }
  $("bench").classList.toggle("on", Boolean(LINE[phase].bench));
}

function drawStory(story) {
  $("story").hidden = !story;
  if (!story) return;
  $("steps").replaceChildren(...story.steps.map(step => {
    const item = make("li"), words = {done: "Done", active: "Happening now", waiting: "Waiting for you", failed: "Stopped here", todo: "Not started"};
    item.dataset.state = step.state;
    if (["active", "waiting"].includes(step.state)) item.setAttribute("aria-current", "step");
    const title = make("h3", "", step.title);
    title.append(make("span", "hidden", ` (${words[step.state]})`));
    if (step.finished_at && step.key !== "notice") title.append(make("time", "", `+${duration(between(story.started_at, step.finished_at))}`));
    item.append(title);
    if (step.text) item.append(make("p", "", step.text));
    return item;
  }));

  const {incident, fix} = story;
  $("decide").hidden = story.phase !== "deciding";
  if (fix) $("decide-text").textContent = `It passed ${plural(fix.tests_passed, "check", "checks")} on a private copy. `
    + (fix.rows_left_out ? `${plural(fix.rows_left_out, "unusable row", "unusable rows")} will be set aside, not deleted.` : "No rows are left out.");

  $("results").hidden = story.phase !== "healed" || !fix;
  if (story.phase === "healed" && fix) {
    const facts = [[story.work_seconds === null ? "–" : duration(story.work_seconds), "AegisDQ's own work"], [story.waited_seconds === null ? "–" : duration(story.waited_seconds), "waiting for your yes"],
      [number(fix.tests_passed), "checks passed"], [number(fix.rows_left_out), "rows set aside"]];
    $("results").replaceChildren(...facts.map(([value, label]) => {
      const fact = make("div");
      fact.append(make("dt", "", label), make("dd", "", value));
      return fact;
    }));
  }

  $("technical").hidden = !incident;
  $("code").hidden = !fix;
  if (!incident) {
    const [title, text, before, after] = BREAKS[state.demo.mode];
    $("wrong-title").textContent = `You chose: ${title.toLowerCase()}`;
    $("cause").textContent = text;
    $("example").hidden = false;
    change($("example"), before, after);
    $("failure").hidden = true;
    return;
  }
  $("wrong-title").textContent = "What went wrong";
  $("cause").textContent = incident.root_cause || `${PROBLEMS[incident.error_type]}. AegisDQ is still working out the details.`;
  if (!incident.root_cause && ["closed", "stuck"].includes(story.phase)) $("cause").textContent = `${PROBLEMS[incident.error_type]}.`;
  const names = incident.failed_check_yaml.match(/missing columns \['([^']+)'\], new columns \['([^']+)'\]/);
  const example = EXAMPLES[incident.error_type];
  $("example").hidden = !names && !example;
  if (names) change($("example"), names[1], names[2]);
  else if (example) change($("example"), example[2], example[3], "For example");
  $("failure").hidden = !incident.failure_reason;
  $("failure").textContent = incident.failure_reason || "";
  $("error").textContent = incident.error_log;
  $("check").textContent = incident.failed_check_yaml;
  $("diff").replaceChildren(...(fix ? fix.code : []).map(([before, after, changed]) => {
    const row = make("tr");
    row.append(make("td", changed && before !== null ? "removed" : "", before ?? ""), make("td", changed && after !== null ? "added" : "", after ?? ""));
    return row;
  }));
}

function drawPast(history) {
  $("past").hidden = !history.length;
  $("past-rows").replaceChildren(...history.map(i => {
    const row = make("tr"), [ending, tone] = ENDINGS[i.status], end = make("td"), open = make("td"), button = make("button", "plain", "See the story");
    end.append(make("span", "tag", ending));
    end.firstChild.dataset.tone = tone;
    button.type = "button";
    button.setAttribute("aria-label", `See the story of ${PROBLEMS[i.error_type]}`);
    button.onclick = () => { pinned = i.incident_id; refresh(); scrollTo({top: 0, behavior: "smooth"}); };
    open.append(button);
    const worked = i.status === "RESOLVED" && i.ready_at ? duration(between(i.created_at, i.ready_at) + between(i.approved_at, i.resolved_at)) : "–";
    row.append(make("td", "", moment(i.created_at)),
      make("td", "", PROBLEMS[i.error_type]), end, make("td", "number", worked), open);
    return row;
  }));
}

function drawCards() {
  const working = busy || !state || state.demo.phase !== "idle" || Boolean(state.live_id), ran = pipeline && (pipeline.note !== "The pipeline has not run yet");
  const broken = ran && pipeline && !pipeline.healthy && !pipeline.note && !state?.live_id;
  const now = JSON.stringify([working, available, ran, broken]);
  if (now === cardsShown) return;
  cardsShown = now;
  $("cards").replaceChildren(...Object.entries(BREAKS).map(([mode, [title, text, before, after]]) => {
    const card = make("button", "card"), example = make("span", "change"), used = available && !available[mode];
    card.type = "button";
    card.disabled = working || used || !ran || broken;
    card.onclick = () => act({action: "break", mode});
    change(example, before, after);
    card.append(make("strong", "", title), make("span", "", used ? "Already used. Press Start fresh to use it again." : text), example);
    return card;
  }));
  $("reset").disabled = busy || !state || state.demo.phase !== "idle" || ["OPEN", "DIAGNOSING", "APPROVED"].includes(state.history.find(i => i.incident_id === state.live_id)?.status);
}

function draw() {
  if (!state) return;
  const {demo, story, history} = state, ran = pipeline && pipeline.note !== "The pipeline has not run yet";
  let phase = story?.phase || "calm", headline = story?.headline, summary = story?.summary;
  if (demo.phase === "resetting") [phase, headline, summary] = ["resetting", "Starting fresh", "Clean data and the original pipeline are being put back. This takes about half a minute."];
  else if (demo.phase === "refreshing") [phase, headline, summary] = ["refreshing", "The pipeline is running", "It copies the shop's data, cleans it, checks it and builds the reports."];
  else if (!story) {
    [headline, summary] = !pipeline ? ["Loading", ""]
      : !ran ? ["Nothing has run yet", "Press Start fresh to send the shop's data through the pipeline for the first time."]
      : pipeline.healthy ? ["The shop's data is healthy", "Break it below and watch AegisDQ find the cause, write a repair and test it."]
      : pipeline.note ? ["The pipeline is running", "The numbers will be back in a moment."]
      : ["The shop's data is still broken", "The last problem was closed without a repair. Press Start fresh to put clean data back."];
  }
  // An older story must not sound like news. The pipeline picture then shows how things are now.
  const seen = story?.incident, latest = seen && seen.incident_id === history[0].incident_id;
  const past = seen && demo.phase === "idle" && (!latest || (["closed", "stuck"].includes(phase) && pipeline?.healthy));
  if (past) [phase, headline, summary] = ["calm", `Past problem: ${ENDINGS[history.find(i => i.incident_id === seen.incident_id)?.status || "RESOLVED"][0].toLowerCase()}`,
    `This happened on ${moment(story.started_at)}. The picture below shows the pipeline as it is now.`];
  drawLine(phase);
  drawCards();
  $("breaks").hidden = Boolean(state.live_id) || demo.phase !== "idle";
  $("breaks-text").textContent = pipeline && !pipeline.healthy && !pipeline.note && ran ? "The data is still broken from last time. Press Start fresh first."
    : "Pick a problem that happens in real companies. AegisDQ gets no hint about which one you chose.";
  $("breaks-title").textContent = story ? "Break something else" : "Break something";

  const now = JSON.stringify([story, demo, history, headline, summary]);
  if (now !== shown) {
    shown = now;
    if ($("headline").textContent !== headline) $("headline").textContent = headline;
    $("summary").textContent = summary;
    document.body.dataset.phase = phase;
    drawStory(["resetting", "refreshing"].includes(phase) ? null : story);
    drawPast(history);
  }
  const [text, tone] = !pipeline ? ["Connecting", "quiet"] : state.live_id ? ["Repair in progress", "wait"] : demo.phase !== "idle" ? ["Working", "busy"]
    : pipeline.healthy ? ["Healthy", "good"] : pipeline.note ? ["Working", "busy"] : ["Broken", "bad"];
  $("health").textContent = text;
  $("health").dataset.tone = tone;
  tick();
}

function tick() {
  const story = state?.story, running = story && ["breaking", "running", "writing", "testing", "repairing"].includes(story.phase) || state && state.demo.phase !== "idle";
  $("clock").hidden = !running;
  if (!running) return;
  const alarm = Boolean(story?.incident);
  $("seconds").textContent = duration(between(alarm ? story.started_at : state.demo.started_at, Date.now()));
  $("since").textContent = alarm ? "since the alarm" : "since you clicked";
}

function lost(error) {
  online = false;
  $("health").textContent = "Not reachable";
  $("health").dataset.tone = "bad";
  say(error instanceof TypeError ? "AegisDQ is not reachable. Is it running? Start it with .\\make up. This page reconnects by itself." : error.message);
}

let asking = 0;
async function refresh() {
  const mine = ++asking;
  try {
    const next = await call("/story" + (pinned ? `?incident_id=${pinned}` : ""));
    if (mine !== asking) return;  // a newer question is already on its way
    if (!online) { online = true; say(""); checkUp(); }
    if (next.live_id && next.live_id !== lastLive && next.live_id !== pinned) {  // a new problem always takes the stage
      pinned = lastLive = next.live_id;
      return refresh();
    }
    lastLive = next.live_id;
    const finished = state && state.demo.phase !== "idle" && next.demo.phase === "idle", moved = state?.story?.phase !== next.story?.phase;
    state = next;
    if (finished && next.demo.message) say(next.demo.message);
    if (finished || moved) checkUp();
    draw();
  } catch (error) { if (mine === asking) lost(error); }
}

async function checkUp() {
  try {
    const [status, choices] = await Promise.all([call("/pipeline"), call("/demo")]);
    // While the pipeline writes, the row counts cannot be read. Keep the last ones.
    if (status.note && !Object.keys(status.tables).length && pipeline) status.tables = pipeline.tables;
    pipeline = status;
    available = choices.available;
    draw();
  } catch (error) { lost(error); }
}

async function send(path, body) {
  busy = true;
  say("");
  drawCards();
  document.querySelectorAll("#decide button").forEach(b => { b.disabled = true; });
  try { await call(path, body); } catch (error) { say(error instanceof TypeError ? "AegisDQ is not reachable." : error.message); }
  busy = false;
  document.querySelectorAll("#decide button").forEach(b => { b.disabled = false; });
  await refresh();
}

function act(body) {
  pinned = null;
  scrollTo({top: 0, behavior: "smooth"});
  return send("/demo", body);
}

function decide(action) {
  const name = $("name").value.trim();
  localStorage.setItem("aegis-name", name);
  return send(`/incidents/${state.story.incident.incident_id}/${action}`, {approved_by: name || "local user"});
}

$("name").value = localStorage.getItem("aegis-name") || "";
$("decide").onsubmit = event => { event.preventDefault(); decide("approve"); };
$("reject").onclick = () => decide("reject");
$("reset").onclick = () => act({action: "reset"});
$("home").onclick = () => { pinned = null; refresh(); };
refresh();
checkUp();
setInterval(refresh, 1000);
setInterval(checkUp, 5000);
