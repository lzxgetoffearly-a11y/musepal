# AGENTS.md — instructions for AI coding agents (Codex, Claude, etc.)

Read this whole file before changing anything. The human-facing version of the same plan is `docs/TEAM.md` (Chinese). Rules updated 2026-12-08 for the "sing or hum" product change.

## 1. What this project is

MusePal is a kids' toy built on an ESP32-S3 board.

1. A child holds the knob and either **hums** or **sings a melody with words**. The board uploads the WAV to our server.
2. On **our own server**, the server:
   - extracts the melody (notes, tempo, key);
   - recognises any sung lyrics with a self-hosted ASR model (faster-whisper);
   - safety- and privacy-checks those lyrics;
   - renders a clean melody;
   - asks ACE-Step 1.5 (hosted on fal.ai) to "cover" it as a sung children's song.
3. The server pushes an MQTT message; the board downloads the WAV and plays it.
4. Parents see, play and manage the songs in a web app.

Product requirements (2026-12-08):

1. Input may be pure humming or a sung melody with lyrics.
2. The server extracts **both** the melody and the lyrics.
3. If the recording contains **reliably recognised** lyrics, keep them as the song's core lyrics. Light, safe expansion (repeat, chorus, filler syllables, short continuations) is allowed to fill the song.
4. If the input is pure humming, or the lyrics cannot be recognised reliably, use safe system lyrics (the curated bank).
5. Songs have **clear vocals by default**. Parents can choose instrumental.
6. The default song title is based on the **creation time** (e.g. `12月8日 晚上9:41 的歌`), not a fixed name like "小星星之歌".
7. Parents can view, play and manage (rename, delete) their child's songs in the parent web app.
8. Shilin may develop, test and deploy the backend within the authorised scope (§7).

```
firmware/   ESP32-S3 (PlatformIO, Arduino). Owner: Zhixiang. Do not edit unless the task says so.
cloud/
  musepal/transcribe.py   hum WAV -> notes/tempo/key (librosa pYIN). _clean() pre-filters.
  musepal/render.py       notes -> clean melody WAV (currently sine-ish additive synth: _tone)
  musepal/lyrics.py       notes/phrases -> Chinese lyrics from a hand-written kid-safe BANK (fallback lyrics)
  musepal/generators.py   SongRequest -> fal "fal-ai/ace-step-1.5/cover" (FalAceStepCover) or FakeGenerator
  musepal/pipeline.py     prepare() (transcribe -> render -> lyrics) + generate_song() (AI -> 16 kHz device WAV);
                          hum_to_song() = both, used by the CLI
  musepal/quick.py        no-AI piano+chords "quick version"; OFF by default (QUICK_AFTER_S=0, owner wants AI only)
  musepal/warm.py         keep-warm: fal ping at LOW priority, skipped/cancelled while a real job runs
  server/app.py           real FastAPI server (jobs, songs, devices, MQTT push, token auth)
  mock_server/app.py      fake server with the SAME pydantic models (server imports them from here)
  make_song.py            CLI: run the pipeline on one file
  tests/                  pytest; tests/fake_hum.wav is a synthetic hum you can always use
app/web/                  parent web app (static files, served by both servers at /app/)
eval/                     transcription benchmark (python eval/run_eval.py)
docs/API.md               HTTP + MQTT contract (Chinese). docs/openapi.json is generated from server/app.py
docs/DEPLOY.md            how authorised developers deploy to staging / release to production
deploy/                   deploy scripts (see §7 for who may run what)
```

## 2. Setup (works with no AWS account and no board)

```bash
cd cloud
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q tests                                  # must pass before and after your change
.venv/bin/python make_song.py tests/fake_hum.wav --generator fake     # full pipeline, no key, no cost
cp .env.example .env   # then the human pastes their own FAL_KEY into .env for real generation
.venv/bin/python make_song.py tests/fake_hum.wav --seed 7 --tag try1  # real generation (costs a few cents)
.venv/bin/uvicorn server.app:app --port 8000   # local real server; with no tokens set, auth is off,
                                               # files go to cloud/data/, no AWS, no MQTT (IOT_ENDPOINT unset)
```

- `GENERATOR=fake` in `.env` makes the server skip fal (offline).
- Swagger UI is at `http://localhost:8000/docs`.
- If `FAL_KEY` is missing, `FalAceStepCover` raises "FAL_KEY is empty". Use `--generator fake` or ask the human for a key. Never invent one.

Current behaviour worth knowing (2026-12-08):
- `FalAceStepCover.generate(..., on_status=, priority=, cancel=)` uses `fal_client.submit` + polling.
  - It reports `fal_queue` / `generating`; the server pushes these to the board on MQTT `musepal/<device>/job_status` (purple LED while queued).
  - It records `4_fal_queue_s` / `4_fal_run_s` in the song meta.
- API fields added recently: `Job.stage`, `Job.preview_song_id`, `Song.kind` (`full` | `quick`), `Song.job_id`. MQTT `song_ready` carries `kind`.
- Board firmware 0.3.0:
  - chime on song arrival;
  - purple light while queued;
  - a short knob press (<0.4 s) replays the last song;
  - `play end: finished / CUT OFF / stopped` log lines.
  - The board streams the song while playing, so a weak 2.4 GHz Wi-Fi link can cut playback.
- Latency is dominated by fal's shared queue (40 s to 3 min on busy evenings). Self-hosting on an AWS GPU is blocked on a quota request. Do not try to "fix" latency by adding parallel fal requests.

## 3. Hard rules (CI and review will reject violations)

1. **Never commit secrets or private data.**
   - Already in `.gitignore`, and do not weaken it: `.env`, `firmware/include/secrets.h`, `certs.h`, `*.pem`, `*.key`, `deploy/*.env`, `docs/infra.local.md`, hum recordings (`cloud/hums/`) and outputs (`cloud/out/`, `cloud/data/`).
   - Never commit server IPs, AWS account IDs, ARNs with account IDs, tokens or keys either.
   - Never print secrets in logs, test output, PR text or chat.
2. **Privacy of raw recordings.**
   - The child's raw recording is processed **only on our own server**: melody extraction, and ASR with a self-hosted model (faster-whisper / Whisper).
   - Sending the raw recording to any external service (fal, OpenAI, any hosted ASR) is a **separate privacy decision**. It is **off by default** and needs explicit written approval from Zhixiang plus a config flag that defaults to off (e.g. `ALLOW_EXTERNAL_RAW_AUDIO=false`).
   - Only the re-rendered melody (`render.py` output) and checked lyric text may go to fal.
   - Raw recordings and transcripts are never logged in full; log lengths and scores instead.
3. **Text that reaches the music model.** The old rule "no user text ever reaches the model" is replaced by:
   - `prompt` / style still comes **only from server-side presets or enums**. No API field is ever forwarded verbatim into `prompt`.
   - **Recognised lyrics** (ASR output from the child's own recording) **may** become `lyrics`, but only after **all** of the following:
     - (a) **normalisation**: full/half width, whitespace, punctuation;
     - (b) **content safety**: `safety.check_text` must pass for every line;
     - (c) **privacy filter**: remove or replace names, phone numbers, addresses, school names, URLs, emails, ID-like digit runs;
     - (d) **length limits**: ≤ 20 characters per line, ≤ 8 lines, ≤ 160 characters total before expansion;
     - (e) **reliability gate**: ASR confidence and CJK-character thresholds; otherwise fall back to system lyrics.
   - Expansion of kept lyrics must also pass (b)–(d). Any future LLM-written expansion counts as untrusted text and goes through the same checks.
   - Parent-entered text (e.g. renaming a song) is **never** sent to the music model. It still passes `check_text` and length limits before it is stored or shown.
   - Record where the lyrics came from in the song meta: `lyrics_source: "sung" | "sung_expanded" | "system"`.
4. **Child-content safety is mandatory.**
   - Every song's lyrics are checked before generation.
   - What the model actually sings is checked after generation, by ASR on the generated song (see T3).
   - Unsafe output is never stored or pushed to the board.
5. **Keep the public API backward compatible.**
   - The board firmware (0.3.0, and 0.2.0 boards may still exist) parses the existing fields.
   - Add optional fields with defaults only. Do not rename or remove fields, and do not change default behaviour that the board relies on.
6. **Model changes go in `cloud/mock_server/app.py`.** `server/app.py` imports its pydantic models from there. After an API change, regenerate the spec:
   `cd cloud && .venv/bin/python -c "import json,server.app as a;open('../docs/openapi.json','w').write(json.dumps(a.app.openapi(),ensure_ascii=False,indent=1))"`
   Then update `docs/API.md`.
7. **Branches and PRs.** Work on a branch and open a PR. Do not push to `main` directly. Production deploys only come from `main` (see §7).
8. **Tests.** Add or extend pytest tests for every behaviour you add. Tests must not call fal, AWS or the network. Mock the generator and the ASR, or use `GENERATOR=fake` / `FakeGenerator`.

## 4. fal ACE-Step 1.5 cover — known inputs

Endpoint: `fal-ai/ace-step-1.5/cover`. Before using any other parameter, verify names and ranges on its API page: https://fal.ai/models/fal-ai/ace-step-1.5/cover/api

| input | we send now | notes |
|---|---|---|
| `source_audio_url` | uploaded rendered melody | from `fal_client.upload_file` |
| `prompt` | `DEFAULT_STYLE` in pipeline.py | style caption |
| `lyrics` | from lyrics.py, with `[Verse]` / `[Chorus]` tags | will become sung lyrics when T2 lands |
| `cover_strength` | 0.8 (pipeline default) | 1.0 = follow source closely (including its timbre); ~0.2 = loose style transfer |
| `vocal_language` | `"zh"` | without it the model treats lyrics as "unknown" and barely sings |
| `bpm`, `key_scale` | estimated from the hum | the BPM estimate may be wrong, which is a suspect for "weird drums" |
| `seed` | optional | fix it for A/B tests |
| `guidance_scale`, `num_inference_steps`, `infer_method` | fal defaults (7, 8, …) | not tuned yet |

## 5. Tasks

| ID | Task | Owner |
|---|---|---|
| T1 | Sound quality and vocals by default (instrumental opt-out) | Shilin |
| T2 | Sung-lyrics recognition (self-hosted faster-whisper), keep or expand, fallback | Shilin |
| T3 | Child-safety guardrails (`safety.py`, post-generation check) | Simiao |
| T4 | Parent web app: frontend (Simiao) + backend endpoints for management (Shilin) | Simiao + Shilin |
| T5 | Time-based default song titles | Shilin |
| T6 | Backend tests, staging deploys and reviewed production releases | Shilin |
| T7 | Final deliverables | everyone |

### T1 — sound quality and vocals by default (owner: Shilin)

**Problem 1:** songs sound electronic, the drums are odd, and the voice sounds unnatural.

**Known cause:** `render.py::_tone` is a sine plus harmonics, so the melody sent to ACE-Step sounds like an electronic keyboard. With a high `cover_strength` the model copies that timbre.

**Problem 2:** songs are often instrumental. Requirement: **vocals ON by default**. Instrumental only when a parent explicitly turns vocals off.

Experiments already run (same hum, seed 7):
- Strengths 0.8 / 0.5 / 0.3 / 0.2 with the sine melody.
- 0.3 with a legato, vibrato "hum-like" synth.
- A real-piano melody rendered with fluidsynth + FluidR3_GM at 0.8 and 0.6.

The real-piano render is already used by `quick.py::render_quick` (fluidsynth CLI + `MUSEPAL_SF2`).

Implement:

1. **`render.py`**
   - Add `render_wav_sf2(tr, path, sf2=None) -> float`. The soundfont path comes from env `MUSEPAL_SF2`, defaulting to `/usr/share/sounds/sf2/FluidR3_GM.sf2` (installed on the server).
   - `render_wav` uses it when fluidsynth and the sf2 exist, and **falls back to the current synth** otherwise. Log which renderer was used.
   - CI has no fluidsynth, so tests must cover the fallback.
2. **Vocals setting**
   - In `mock_server/app.py`, add `vocals: bool = True` to `DeviceDesired` and `vocals: Optional[bool] = None` to `DevicePatch`.
   - Handle it in both servers' `patch_device`.
   - In `server/app.py::_run`, read `_device(job["device_id"]).desired.vocals` and pass it into `generate_song`.
   - Record `vocals` in the song meta.
3. **`pipeline.py` / `generators.py`**
   - When `vocals` is False: send `lyrics="[Instrumental]"`, add "instrumental, no vocals" to the prompt, and skip lyric work.
   - When True: make the prompt explicitly ask for a clear lead vocal singing the lyrics in Mandarin, and keep `vocal_language="zh"`.
   - Move tunables (strength, steps, guidance, whether to send bpm) into one preset dict that `make_song.py` flags can override for A/B tests.
4. **Tuning**
   - Grid over `cover_strength`, `num_inference_steps`, `guidance_scale`, bpm on/off, and prompt variants (e.g. drop "drums", add "no synth, no electronic", "acoustic").
   - Fix the seed. Keep a results table in `docs/final/listening_tests.md` with the params and blind 1–5 scores from ≥3 listeners for musicality, melody match, vocal clarity and electronic-ness.
   - Pick defaults. Keep each generation under ~60 s.
5. **Acceptance**
   - pytest covers:
     - the vocals default is True;
     - PATCH `{"vocals": false}` persists;
     - instrumental sends `[Instrumental]` (mock the generator and assert on `SongRequest`);
     - the renderer falls back without fluidsynth.
   - Manual: 5 generations from one hum all have clearly audible Mandarin vocals. With `vocals=false`, none do.

### T2 — sung-lyrics recognition (owner: Shilin)

1. **New `cloud/musepal/asr.py`**
   - Interface: `recognise(wav_path) -> AsrResult(text, segments, avg_logprob, no_speech_prob, language)`.
   - Default backend: **faster-whisper running on our EC2 server** (CPU, int8). The model size comes from env `ASR_MODEL` (start with `base`; benchmark `small`; see §8).
   - Load the model once, lazily. Warm it at server start next to `warm_transcriber()`.
   - Put the backend behind an interface so tests can mock it. No external ASR for raw child audio (rule 3.2).
2. **Reliability gate.** `lyrics_from_recording(asr, hummed) -> Optional[list[str]]` returns lines only if all of these hold:
   - language is zh (or the text is ≥ 60% CJK);
   - `no_speech_prob` < 0.5;
   - `avg_logprob` > −1.0;
   - at least 4 CJK characters;
   - the character count is plausible against the number of hummed notes (e.g. 0.3×–2× notes).
   Tune the thresholds on real recordings and record them in `docs/final/lyrics_eval.md`.
3. **Pipeline**
   - Run ASR in `prepare()` in parallel with or after pYIN.
   - If the gate passes, apply the rule 3.3 checks: normalise → privacy filter → `safety.check_text` → length limits.
     - Keep the result as the verse.
     - Expand to fill verse/chorus/verse by repeating, using a chorus built from the child's own line, and adding filler syllables (啦/呀) to match note counts.
     - Expanded text goes through the same checks.
   - Otherwise use `write_lyrics` (bank).
   - Store `lyrics_source`, `asr_text_len`, the ASR scores and the gate decision in the song meta. Do not store the raw transcript of rejected text.
4. **Melody extraction with words.** pYIN must still work when the child sings words (consonants create unvoiced gaps). Check `transcribe()` on sung-word recordings and adjust note merging if needed.
5. **Acceptance**
   - pytest with a mocked ASR covers:
     - a reliable Chinese text is kept;
     - low confidence → system lyrics;
     - a phone number / name is filtered;
     - unsafe text → system lyrics;
     - over-long text is trimmed.
   - Manual: 5 sung recordings keep the words; 5 pure hums use system lyrics.

### T3 — child-safety guardrails (owner: Simiao)

Implement `cloud/musepal/safety.py` (T2 depends on `check_text`; agree on its signature early, and a stub that passes clean text is fine for T2 to start):

1. `check_text(text: str) -> SafetyResult(ok: bool, reasons: list[str])`
   - Normalise the text: full/half width, case, whitespace and punctuation stripped, traditional→simplified if feasible, pinyin/homophone variants for the Chinese list.
   - Match against a blocklist in `cloud/musepal/safety_words/` (zh and en files).
   - Categories: violence, sexual, self-harm, drugs/alcohol/tobacco, profanity/insults, horror/scary, hate, and personal-info patterns (phone numbers, addresses, URLs).
   - Also reject text that is too long or contains characters outside CJK, ASCII letters and basic punctuation.
2. **`privacy_filter(text) -> str`**
   - Replace personal info (names from a common-surname heuristic, phone/ID digit runs, addresses, school names, URLs, emails) with neutral words or drop the line.
   - Used by T2.
3. **Pre-generation:** every lyric line and the title pass `check_text`. On failure, fall back to bank lines and log the category (not the text).
4. **Post-generation (main gap):** transcribe the generated song with the **same self-hosted ASR** (`asr.py`) and run `check_text` on the transcript.
   - On failure: regenerate once with a new seed. If it fails again, mark the job `failed` with `error="unsafe_output"`, do **not** store or push the song, and publish `job_failed`.
   - If ASR itself errors, fail open but record `safety.asr="error"` in the meta.
5. **Meta:** store `{"safety": {"lyrics_ok", "lyrics_source", "asr_ok", "retries", "categories"}}` in the song meta JSON.
6. **Privacy test:** assert that only the rendered melody is passed to `fal_client.upload_file`, never the raw recording.
7. **Acceptance**
   - `cloud/tests/test_safety.py` has ≥ 25 cases, including obfuscated bad words, phone numbers, URLs and names.
   - A mocked-ASR pipeline test ends in `unsafe_output` after one retry.
   - `docs/SAFETY.md` is a one-page design summary.

### T4 — parent web app (frontend: Simiao, backend: Shilin)

**Frontend (Simiao)**
- **Location:** static files in `app/web/`. Both servers mount this folder at `/app/` (same origin as the API, so no CORS). `deploy/deploy.sh` ships `app/web` too.
- **Tech:** plain HTML/CSS/JS, or any framework whose **built output** is committed into `app/web/`. Mobile-first.
- **Auth:** the parent pastes the App token once; keep it in `localStorage` and send it as the `X-App-Token` header. Never hard-code a token. On 401, show "token wrong" and ask again.
- **P0 screens:**
  - **Song list:** `GET /v1/songs?device_id=…` → `{"items":[...]}`, newest first. Show title, time and duration, and mark `lyrics_source` (sung / system) once T2 lands.
  - **Playback:** `GET /v1/songs/{id}/audio?format=mp3`. `<audio src>` cannot send headers, so `fetch` with the header, then `URL.createObjectURL(blob)`.
  - **Manage:** rename and delete (endpoints below).
  - **Device status:** `GET /v1/devices/{device_id}` → `.reported` (fw, rssi, online). The default device id is `musepal-001`; make it configurable.
  - **Settings:** `PATCH /v1/devices/{device_id}` with only the changed fields: `volume`, `mode`, `vocals` (hide the toggle until T1 lands).
- **P1:** job progress and song detail (lyrics, key, bpm, safety).

**Backend (Shilin)**
- Endpoints, added to both servers (models in `mock_server/app.py`, `v1` auth = device or app token, with tests):
  - `GET /v1/devices/{device_id}/jobs?limit=10`
  - `PATCH /v1/songs/{song_id}` with `{"title"}`: checked by `check_text`, ≤ 30 characters, stored in the meta.
  - `DELETE /v1/songs/{song_id}`: soft delete, i.e. set `deleted_at` in the meta, hide it from lists, and keep the S3 objects for 30 days.
  - Optional `Song` fields `lyrics`, `lyrics_source`, `key`, `bpm`, `created_at_local`.
- Update `docs/API.md` and `docs/openapi.json`.

### T5 — time-based default titles (owner: Shilin)

- Default title: `{M}月{D}日 {时段}{h}:{mm} 的歌` in `MUSEPAL_TZ` (default `America/New_York`). 时段 is one of 早上 / 上午 / 中午 / 下午 / 晚上 / 深夜.
- Existing songs keep their old titles. Do not rewrite history.
- Titles are not sent to the music model.
- Tests cover each 时段 boundary and the time zone.

### T6 — backend tests and deploys (owner: Shilin, after access is set up)

- Keep CI green.
- Add an integration test that runs a fake-generator job end to end through the HTTP API.
- Deploy to **staging** freely, and verify there with the board-free test device `test-001`.
- Release to **production** only from `main` after PR review (§7). Check the board afterwards with Zhixiang, or with the `test-001` script.

### T7 — final deliverables (docs only)

- Shilin is the lead writer: `docs/final/report.pdf`, `docs/final/slides.pdf`, `docs/final/speech.md`, and the demo video script.
- Simiao writes the safety and parent-app sections. Zhixiang writes the hardware and cloud sections.

Out of scope now: the 3D-printed enclosure and firmware changes (firmware is Zhixiang's).

## 6. Things you will NOT find in the repo (ask the human, who asks Zhixiang privately)

- The production server address, `X-App-Token`, device token, AWS account details, IoT endpoint and fal key.
- Real board recordings. Use `cloud/tests/fake_hum.wav`, or have the human record one and convert it: `ffmpeg -i in.m4a -ac 1 -ar 16000 cloud/hums/x.wav`. For sung-lyrics tests, record yourself singing a line.

## 7. Deploy and AWS access (who may do what)

Details and commands are in `docs/DEPLOY.md`. AWS access for developers is the `MusePalDeveloper` role, which gives short-lived credentials and no AdministratorAccess.

| Action | Zhixiang | Shilin (MusePalDeveloper) | Others / AI agents |
|---|---|---|---|
| Run tests, local server | yes | yes | yes |
| Deploy any branch to **staging** | yes | yes | no |
| Release `main` to **production** (after PR review + CI green) | yes | yes | no |
| Roll production back to the previous release | yes | yes | no |
| Read service status / logs, S3 songs + meta, IoT config | yes | yes (read-only) | no |
| Write experiment results | yes | yes, only under the S3 `dev/` prefix | no |
| Change IAM, security groups, SSM secrets, IoT policies/certs, instance type | yes | **no** | no |
| Root shell on the server | yes | **no** | no |
| Flash firmware | yes | no | no |

AI agents never run deploy commands or AWS CLI commands that change resources unless the human explicitly asks in that session, and never print credentials.

## 8. Infrastructure notes for ASR (T2)

- The production server is a small ARM CPU instance (2 vCPU, ~2 GB RAM, no GPU). faster-whisper `base` int8 fits; `small` int8 is slower and tight on memory.
- Benchmark latency on the server before choosing. Do not change the instance type yourself: ask Zhixiang (cost).
