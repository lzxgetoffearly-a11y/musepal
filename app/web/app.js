"use strict";
const $ = id => document.getElementById(id);
const audio = document.querySelector("audio");
const dialog = $("dialog");
const titles = {queued:"等待处理", processing:"处理中", transcribe:"分析旋律", render:"编配旋律",
  generate:"准备生成", fal_queue:"等待 AI 生成", generating:"正在生成", suno_upload:"上传成人录音",
  suno_download:"下载歌曲", download_approval_required:"等待下载授权", encode:"转换音频", done:"已完成", failed:"生成失败"};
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
  if (current !== session) throw new Error("连接已切换");
  if (response.status === 401) {
    token = "";
    localStorage.removeItem("musepal_app_token");
    configure("令牌不对，请重新输入。");
  }
  if (!response.ok) throw Object.assign(new Error("请求失败（" + response.status + "）"), {status:response.status});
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
    info.append(element("b", song.title), element("small", new Date(song.created_at).toLocaleString("zh-CN")
      + " · " + Math.floor(seconds/60) + ":" + String(seconds%60).padStart(2,"0")));
    const play = element("span","▶");
    play.className = "play";
    button.append(info, play);
    button.setAttribute("aria-label","播放 " + song.title);
    button.onclick = () => playSong(song);
    return button;
  });
  $("songs").replaceChildren(...(rows.length ? rows : [element("p","还没有歌曲。用设备哼唱后，新歌会出现在这里。")]));
}
function safetyText(safety) {
  if (!safety) return "暂无安全检查记录";
  if (safety.lyrics_ok === false || safety.asr_ok === false) return "安全检查未通过";
  if (safety.asr === "error") return "人声识别失败";
  if (safety.lyrics_ok === true && safety.asr_ok === true) return "歌词和人声检查通过";
  return "安全检查记录不完整";
}
async function playSong(song) {
  clearPlayer();
  const selected = selection;
  $("player").hidden = false;
  $("title").textContent = song.title;
  $("playMessage").textContent = "";
  $("music").textContent = [song.key, song.bpm && Math.round(song.bpm) + " BPM"].filter(Boolean).join(" · ");
  $("lyrics").textContent = song.lyrics || "暂无歌词";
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
      ? "请点击播放器的播放键。" : "音频播放失败，请重试。";
  }
}
function renderJobs(items) {
  const rows = items.map(job => {
    const row = element("div","");
    row.className = "task";
    const stage = titles[job.stage] || titles[job.status] || job.status;
    const percent = Math.round(job.progress * 100);
    row.append(element("small", new Date(job.created_at).toLocaleTimeString("zh-CN")
      + " · " + stage + (job.error ? " · " + job.error : "")));
    if (["queued","processing"].includes(job.status)) {
      const bar = element("progress","");
      bar.max = 100; bar.value = percent;
      bar.setAttribute("aria-label",stage + " " + percent + "%");
      row.append(bar);
    }
    return row;
  });
  $("jobs").replaceChildren(...(rows.length ? rows : [element("p","暂无生成任务")]));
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
    $("status").textContent = r.online ? "● 在线" : "○ 离线";
    $("readings").textContent = "电量 " + r.battery + "% · 信号 " + r.rssi + " dBm · 固件 " + r.fw;
    if (!saving && version === settingVersion && !$("controls").contains(document.activeElement)) showSettings(board.desired);
    renderSongs(songs.items);
    renderJobs(jobs.items);
    $("dashboard").hidden = false;
    $("notice").textContent = "";
  } catch (err) {
    if (current === session) $("notice").textContent = err.message + "，稍后自动重试。";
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
    $("saved").textContent = "设置已保存";
  } catch (err) {
    if (current === session) {
      $("saved").textContent = "保存失败，请重试。";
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
  if (!device) { $("authMessage").textContent = "请输入设备 ID。"; return; }
  token = $("token").value.trim();
  localStorage.setItem("musepal_device",device);
  localStorage.setItem("musepal_app_token",token);
  dialog.close();
  saving = false;
  $("controls").disabled = false;
  lastSongs = null;
  $("saved").textContent = "";
  $("notice").textContent = "正在连接…";
  refresh(++session);
};
if (token || localStorage.getItem("musepal_device")) refresh(session);
else configure();
