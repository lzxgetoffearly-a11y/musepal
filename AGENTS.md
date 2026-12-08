# AGENTS.md — instructions for AI coding agents (Codex, Claude, etc.)

Read this whole file before changing anything. The human-facing version of the same plan is `docs/TEAM.md` (Chinese).

## 1. What this project is

MusePal is a kids' toy: an ESP32-S3 board. A child holds the knob and hums; the board uploads the WAV to our server. The server transcribes the notes, renders a clean melody, and asks ACE-Step 1.5 (hosted on fal.ai) to "cover" it as a sung children's song. The server then pushes an MQTT message to the board, which downloads the WAV and plays it.

```
firmware/   ESP32-S3 (PlatformIO, Arduino). Owner: Zhixiang. Do not edit unless the task says so.
cloud/
  musepal/transcribe.py   hum WAV -> notes/tempo/key (librosa pYIN). _clean() pre-filters.
  musepal/render.py       notes -> clean melody WAV (currently sine-ish additive synth: _tone)
  musepal/lyrics.py       notes/phrases -> Chinese lyrics from a hand-written kid-safe BANK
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
deploy/                   deploy scripts — only Zhixiang runs these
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
- `FalAceStepCover.generate(..., on_status=, priority=, cancel=)` uses `fal_client.submit` + polling. It reports `fal_queue` / `generating`, which the server pushes to the board on MQTT `musepal/<device>/job_status` (purple LED while queued). It records `4_fal_queue_s` / `4_fal_run_s` in the song meta.
- API fields added: `Job.stage`, `Job.preview_song_id`, `Song.kind` (`full` | `quick`), `Song.job_id`. MQTT `song_ready` carries `kind`.
- Board firmware 0.3.0: chime on song arrival, purple queue light, short knob press (<0.4 s) replays the last song, "play end: finished / CUT OFF / stopped" log lines.
- Latency is dominated by fal's shared queue (40 s to 3 min on busy evenings). Self-hosting on an AWS GPU is blocked on a quota request. Do not try to "fix" latency by adding parallel fal requests.

## 3. Hard rules (CI and review will reject violations)

1. **Never commit secrets or private data:** `.env`, `firmware/include/secrets.h`, `certs.h`, `*.pem`, `*.key`, `deploy/*.env`, `docs/infra.local.md`, hum recordings (`cloud/hums/`), outputs (`cloud/out/`, `cloud/data/`), and server IPs. These are already in `.gitignore`; do not weaken it.
2. **Privacy invariant:** the child's raw hum must never be sent to any third party (fal or anything else). Only the re-rendered melody (`render.py` output) may leave the server.
3. **No free text from users to the AI.** Style and theme come only from server-side presets or enums. Never add an API field that is forwarded verbatim into `prompt` or `lyrics`.
4. **Keep the public API backward compatible.** The board firmware (v0.2.0) parses the existing fields. You may add optional fields with defaults; do not rename or remove fields.
5. **Model changes go in `cloud/mock_server/app.py`.** `server/app.py` imports its pydantic models from there. After an API change, regenerate the spec:
   `cd cloud && .venv/bin/python -c "import json,server.app as a;open('../docs/openapi.json','w').write(json.dumps(a.app.openapi(),ensure_ascii=False,indent=1))"`
   Then update `docs/API.md`.
6. Work on a branch and open a PR. Do not push to `main`. Do not deploy; Zhixiang deploys.
7. Add or extend pytest tests for every behaviour you add. Tests must not call fal or the network. Mock the generator, or use `GENERATOR=fake` / `FakeGenerator`.

## 4. fal ACE-Step 1.5 cover — known inputs

Endpoint: `fal-ai/ace-step-1.5/cover`. Before using any other parameter, verify names and ranges on its API page: https://fal.ai/models/fal-ai/ace-step-1.5/cover/api

| input | we send now | notes |
|---|---|---|
| `source_audio_url` | uploaded rendered melody | from `fal_client.upload_file` |
| `prompt` | `DEFAULT_STYLE` in pipeline.py | style caption |
| `lyrics` | from lyrics.py, with `[Verse]` / `[Chorus]` tags | |
| `cover_strength` | 0.8 (pipeline default) | 1.0 = follow source closely (including its timbre); ~0.2 = loose style transfer |
| `vocal_language` | `"zh"` | without it the model treats lyrics as "unknown" and barely sings |
| `bpm`, `key_scale` | estimated from the hum | the BPM estimate may be wrong, which is a suspect for "weird drums" |
| `seed` | optional | fix it for A/B tests |
| `guidance_scale`, `num_inference_steps`, `infer_method` | fal defaults (7, 8, …) | not tuned yet |

## 5. Tasks

### T1 + T2 — sound quality and vocals by default (owner: Shilin)

**Problem 1:** songs sound electronic, the drums are odd, and the voice sounds unnatural.
**Known cause:** `render.py::_tone` is a sine plus harmonics, so the melody sent to ACE-Step sounds like an electronic keyboard. With a high `cover_strength` the model copies that timbre.

**Problem 2:** songs are often instrumental. Requirement: **vocals ON by default**. Instrumental only when a parent explicitly turns vocals off.

Experiments already run (same hum, seed 7):
- Strengths 0.8 / 0.5 / 0.3 / 0.2 with the sine melody.
- 0.3 with a legato, vibrato "hum-like" synth.
- A real-piano melody rendered with fluidsynth + FluidR3_GM at 0.8 and 0.6.

The audio is on Zhixiang's machine; the human can request it. The real-piano test used:
`write_midi(tr, mid)` then `fluidsynth -ni -q -g 0.8 -r 44100 -F out.wav /usr/share/sounds/sf2/FluidR3_GM.sf2 mid`.

Implement:

1. **`render.py`**
   - Add `render_wav_sf2(tr, path, sf2=None) -> float`. The soundfont path comes from env `MUSEPAL_SF2`, defaulting to `/usr/share/sounds/sf2/FluidR3_GM.sf2`.
   - `render_wav` uses it when fluidsynth and the sf2 exist, and **falls back to the current synth** otherwise. Log which renderer was used.
   - The server already has fluidsynth and `/usr/share/sounds/sf2/FluidR3_GM.sf2`. CI does not, so tests must cover the fallback.
2. **Vocals setting**
   - In `mock_server/app.py`, add `vocals: bool = True` to `DeviceDesired` and `vocals: Optional[bool] = None` to `DevicePatch`.
   - Handle it in both servers' `patch_device`.
   - In `server/app.py::_run`, read `_device(job["device_id"]).desired.vocals` and pass `vocals=` to `hum_to_song`.
   - Record `vocals` in the song meta.
   - The MQTT `settings` payload will then include `vocals`; the firmware ignores unknown keys, which is fine.
3. **`pipeline.py` / `generators.py`**
   - `hum_to_song(..., vocals: bool = True)`.
   - When `vocals` is False: send `lyrics="[Instrumental]"`, add "instrumental, no vocals" to the prompt, and skip lyric generation.
   - When True: make the prompt explicitly ask for a clear lead vocal singing the lyrics in Mandarin, and keep `vocal_language="zh"`.
   - Move tunables (strength, steps, guidance, whether to send bpm) into one preset dict so they can be A/B tested from `make_song.py` flags.
4. **Tuning**
   - Grid over `cover_strength`, `num_inference_steps`, `guidance_scale`, bpm on/off, and prompt variants (e.g. drop "drums", add "no synth, no electronic", "acoustic").
   - Fix the seed and keep a results table in `docs/final/listening_tests.md`: params, then 1–5 scores for musicality, melody match, vocal clarity and electronic-ness, from ≥3 listeners, blind.
   - Pick defaults. Keep each generation under ~60 s.
5. **Acceptance**
   - pytest covers: the vocals default is True; PATCH `{"vocals": false}` persists; `hum_to_song(vocals=False)` sends `[Instrumental]` (mock the generator and assert on `SongRequest`); the renderer falls back without fluidsynth.
   - Manual check: 5 generations from one hum all have clearly audible Mandarin vocals. With `vocals=false`, none do.

### T3 — child-safety guardrails (owner: Simiao)

There is no content moderation today. Lyrics come from a curated bank, which is safe, but nothing checks what the model actually sings, and nothing stops a future LLM lyric writer or style field from producing unsafe text.

Implement `cloud/musepal/safety.py`:

1. `check_text(text: str) -> SafetyResult(ok: bool, reasons: list[str])`
   - Normalise the text: full/half width, case, whitespace and punctuation stripped, traditional→simplified if feasible, pinyin/homophone variants for the Chinese list.
   - Match against a blocklist in `cloud/musepal/safety_words/` (zh and en files).
   - Categories: violence, sexual, self-harm, drugs/alcohol/tobacco, profanity/insults, horror/scary, hate, personal-info patterns (phone numbers, addresses, URLs).
   - Also reject text that is too long or contains characters outside CJK, ASCII letters and basic punctuation.
2. **Pre-generation:** in `pipeline.py`, run every lyric line and the title through `check_text`. On failure, fall back to a known-safe bank line and log it. The prompt must come only from presets; assert this in a test.
3. **Post-generation (the main gap):** transcribe the generated song's vocals with ASR and run `check_text` on the transcript.
   - Suggested ASR: a Whisper endpoint on fal (check the exact endpoint name and params on fal.ai before coding; use the same `FAL_KEY`). Put it behind an interface so tests can mock it.
   - On failure: regenerate once with a new seed. If it fails again, mark the job `failed` with `error="unsafe_output"`, do **not** store or push the song, and publish `job_failed` (the firmware already handles `job_failed`).
   - If ASR itself errors, fail open but record `safety.asr="error"` in the meta.
4. **Meta:** store `{"safety": {"lyrics_ok":…, "asr_text":…, "asr_ok":…, "retries":…}}` in the song meta JSON (`store.put_json(f"meta/songs/{song_id}.json", …)` in `server/app.py::_run`).
5. **Privacy test:** assert that the path passed to the generator / `fal_client.upload_file` is the rendered melody, never the raw hum.
6. **Acceptance**
   - `cloud/tests/test_safety.py` has ≥20 cases: clean bank lines pass; obvious and obfuscated bad words (spacing, punctuation inserted, full-width, pinyin, mixed language) are blocked; phone numbers and URLs are blocked.
   - A pipeline test with a mocked ASR returning a bad transcript ends in `unsafe_output` after one retry.
   - `docs/SAFETY.md` is a one-page design summary.
   - The `pipeline.py` edits are limited to the two hook calls, to avoid conflicts with T1/T2. T1/T2 merges first; rebase onto it.
- `mock_server/app.py` is touched by both T2 (`vocals`) and T4 (jobs list): keep PRs small.

### T4 — parent web app (owner: Simiao, REQUIRED)

- **Location:** static files in `app/web/`. Both `server/app.py` and `mock_server/app.py` already mount this folder at `/app/` (same origin as the API, so no CORS). Open `http://localhost:8000/app/` after starting either server. `deploy/deploy.sh` ships `app/web` too.
- **Tech:** plain HTML/CSS/JS, or any framework whose **built output** is committed into `app/web/`. Mobile-first. No server-side code outside `cloud/`.
- **Auth:** the parent pastes the App token once; keep it in `localStorage`; send it as the `X-App-Token` header. Never hard-code a token. On 401, show "token wrong" and ask again. The local servers with no tokens configured accept requests without a token.
- **P0 screens:**
  - **Song list:** `GET /v1/songs` → `{"items":[...]}`, newest first.
  - **Playback:** `GET /v1/songs/{id}/audio?format=mp3`. `<audio src>` cannot send headers, so `fetch` with the header, then `URL.createObjectURL(blob)`.
  - **Device status:** `GET /v1/devices/{device_id}` → `.reported` (fw, battery, rssi, online). The default device id is `musepal-001`; make it configurable.
  - **Settings:** `PATCH /v1/devices/{device_id}` with only the changed fields: `volume` 0–100 and `mode` (`play` | `hum` | `sleep`). Add the `vocals` toggle once T2 lands; hide it if the field is absent.
- **P1:**
  - **Job progress:** add `GET /v1/devices/{device_id}/jobs?limit=10` to both servers (models in `mock_server/app.py`, `v1` auth), returning recent jobs with status, progress and stage.
  - **Song detail:** add optional fields to `Song` (`lyrics`, `key`, `bpm`, `safety`) from the meta JSON the real server already writes.
  - Update `docs/API.md` and `docs/openapi.json`, and add tests.
- **Acceptance:** everything works against the mock server and the local real server; the pytest file `tests/test_web.py` still passes; new endpoints have tests.

### T5 — final deliverables (docs only)

- Shilin is the lead writer: `docs/final/report.pdf`, `docs/final/slides.pdf`, `docs/final/speech.md`, and the demo video script (hum → LEDs → board plays → the song appears in the parent web app).
- Simiao writes the safety and parent-app sections. Zhixiang writes the hardware and cloud sections.
- Sources: `README.md`, `docs/architecture.html`, `docs/API.md`, `docs/WORKLOG.md`, `eval/results.json`, `docs/SAFETY.md`, `docs/final/listening_tests.md`. Timing and cost numbers come from Zhixiang.

Out of scope now: the 3D-printed enclosure.

## 6. Things you will NOT find in the repo (ask the human, who asks Zhixiang privately)

- The production server URL/IP, `X-App-Token`, device token, AWS credentials, IoT endpoint and fal key. None are needed for T1–T5 development; everything runs locally. The parent app gets the real URL and App token from Zhixiang only for the final on-server test.
- Real board hum recordings. Use `cloud/tests/fake_hum.wav`, or have the human record one and convert it: `ffmpeg -i in.m4a -ac 1 -ar 16000 cloud/hums/x.wav`.
- Server access and deployment. After merge, Zhixiang runs `deploy/deploy.sh` and tests on the board.
