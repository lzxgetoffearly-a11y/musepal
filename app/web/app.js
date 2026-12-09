"use strict";
const $ = id => document.getElementById(id);
const audio = document.querySelector("audio");
const dialog = $("dialog");
const titles = {queued:"Queued", processing:"Processing", transcribe:"Analyzing melody", render:"Arranging melody",
  generate:"Preparing", fal_queue:"Waiting for AI", generating:"Generating song", suno_upload:"Uploading recording",
  suno_download:"Downloading song", download_approval_required:"Waiting for download approval", encode:"Converting audio", done:"Done", failed:"Failed"};
let device = localStorage.getItem("musepal_device") || "musepal-001";
let token = localStorage.getItem("musepal_app_token") || "";
let session = 0, selection = 0, timer, audioUrl, lastSongs, saving = false;

function clearPlayer() {
  selection++;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = null;
  $("player").hidden = true;
}
function configure(message = "") {
  session++;
  clearTimeout(timer);
  clearPlayer();
  $("dashboard").hidden = true;
  $("device").value = device;
  $("token").value = token;
  $("authMessage").textContent = message;
  if (!dialog.open) dialog.showModal();
}
async function request(path, options = {}, current = session) {
  const response = await fetch(path, {...options, headers: {
    ...(token && {"X-App-Token":token}), ...options.headers
  }});
  if (current !== session) throw new Error("Connection changed");
  if (response.status === 401) {
    token = "";
    localStorage.removeItem("musepal_app_token");
    configure("Wrong token. Please try again.");
  }
  if (!response.ok) throw Object.assign(new Error("Request failed (" + response.status + ")"), {status:response.status});
  return response;
}
const devicePath = () => "/v1/devices/" + encodeURIComponent(device);
function element(tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}
function renderSongs(items) {
  const signature = JSON.stringify(items);
  if (signature === lastSongs) return;
  lastSongs = signature;
  const rows = items.map(song => {
    const button = element("button", "");
    button.className = "song";
    const info = element("span", "");
    const seconds = Math.max(0, Math.round(song.duration_s));
    info.append(element("b", song.title), element("small", new Date(song.created_at).toLocaleString("en-US")
      + " · " + Math.floor(seconds/60) + ":" + String(seconds%60).padStart(2,"0")));
    const play = element("span","▶");
    play.className = "play";
    button.append(info, play);
    button.setAttribute("aria-label","Play " + song.title);
    button.onclick = () => playSong(song);
    return button;
  });
  $("songs").replaceChildren(...(rows.length ? rows : [element("p","No songs yet. Hum into the device and new songs will appear here.")]));
}
function safetyText(safety) {
  if (!safety) return "No safety check record";
  if (safety.lyrics_ok === false || safety.asr_ok === false) return "Safety check failed";
  if (safety.asr === "error") return "Vocal recognition failed";
  if (safety.lyrics_ok === true && safety.asr_ok === true) return "Lyrics and vocals passed safety checks";
  return "Safety check record incomplete";
}
async function playSong(song) {
  clearPlayer();
  const selected = selection;
  $("player").hidden = false;
  $("title").textContent = song.title;
  $("playMessage").textContent = "";
  $("music").textContent = [song.key, song.bpm && Math.round(song.bpm) + " BPM"].filter(Boolean).join(" · ");
  $("lyrics").textContent = song.lyrics || "No lyrics";
  $("safety").textContent = safetyText(song.safety);
  const path = "/v1/songs/" + encodeURIComponent(song.song_id) + "/audio?format=";
  try {
    let response;
    try { response = await request(path + "mp3"); }
    catch (err) {
      if (err.status !== 404 || selected !== selection) throw err;
      response = await request(path + "wav");
    }
    const blob = await response.blob();
    if (selected !== selection) return;
    audioUrl = URL.createObjectURL(blob);
    audio.src = audioUrl;
    await audio.play();
  } catch (err) {
    if (selected === selection) $("playMessage").textContent = err.name === "NotAllowedError"
      ? "Press the play button on the player." : "Playback failed. Please try again.";
  }
}
function renderJobs(items) {
  const rows = items.map(job => {
    const row = element("div","");
    row.className = "task";
    const stage = titles[job.stage] || titles[job.status] || job.status;
    const percent = Math.round(job.progress * 100);
    row.append(element("small", new Date(job.created_at).toLocaleTimeString("en-US")
      + " · " + stage + (job.error ? " · " + job.error : "")));
    if (["queued","processing"].includes(job.status)) {
      const bar = element("progress","");
      bar.max = 100; bar.value = percent;
      bar.setAttribute("aria-label",stage + " " + percent + "%");
      row.append(bar);
    }
    return row;
  });
  $("jobs").replaceChildren(...(rows.length ? rows : [element("p","No creation jobs yet")]));
}
function showSettings(desired) {
  $("volume").value = desired.volume;
  $("level").value = desired.volume + "%";
  $("mode").value = desired.mode;
  $("vocalRow").hidden = typeof desired.vocals !== "boolean";
  $("vocals").checked = desired.vocals === true;
}
let settingVersion = 0;
async function refresh(current) {
  const version = settingVersion;
  try {
    const [board, songs, jobs] = await Promise.all([devicePath(), "/v1/songs?device_id="+encodeURIComponent(device),
      devicePath()+"/jobs?limit=10"].map(async path => (await request(path,{},current)).json()));
    if (current !== session) return;
    const r = board.reported;
    $("deviceName").textContent = device;
    $("status").textContent = r.online ? "● Online" : "○ Offline";
    $("readings").textContent = "Battery " + r.battery + "% · Signal " + r.rssi + " dBm · Firmware " + r.fw;
    if (!saving && version === settingVersion && !$("controls").contains(document.activeElement)) showSettings(board.desired);
    renderSongs(songs.items);
    renderJobs(jobs.items);
    $("dashboard").hidden = false;
    $("notice").textContent = "";
  } catch (err) {
    if (current === session) $("notice").textContent = err.message + ". Retrying shortly.";
  } finally {
    if (current === session) timer = setTimeout(() => refresh(current),5000);
  }
}
async function save(field, value) {
  const current = session;
  settingVersion++;
  saving = true;
  $("controls").disabled = true;
  try {
    const response = await request(devicePath(), {method:"PATCH", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({[field]:value})});
    const board = await response.json();
    if (current !== session) return;
    showSettings(board.desired);
    $("saved").textContent = "Settings saved";
  } catch (err) {
    if (current === session) {
      $("saved").textContent = "Save failed. Please try again.";
      const focus = document.activeElement;
      if ($("controls").contains(focus)) focus.blur();
    }
  } finally {
    if (current === session) { saving = false; settingVersion++; $("controls").disabled = false; }
  }
}
$("volume").oninput = e => { $("level").value = e.target.value + "%"; };
$("volume").onchange = e => save("volume", Number(e.target.value));
$("mode").onchange = e => save("mode", e.target.value);
$("vocals").onchange = e => save("vocals", e.target.checked);
$("connect").onclick = () => configure();
dialog.oncancel = e => e.preventDefault();
$("connection").onsubmit = e => {
  e.preventDefault();
  device = $("device").value.trim();
  if (!device) { $("authMessage").textContent = "Please enter the device ID."; return; }
  token = $("token").value.trim();
  localStorage.setItem("musepal_device",device);
  localStorage.setItem("musepal_app_token",token);
  dialog.close();
  saving = false;
  $("controls").disabled = false;
  lastSongs = null;
  $("saved").textContent = "";
  $("notice").textContent = "Connecting…";
  refresh(++session);
};
if (token || localStorage.getItem("musepal_device")) refresh(session);
else configure();
