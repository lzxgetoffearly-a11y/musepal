# AGENTS.md — instructions for AI coding agents (Codex, Claude Code, Cursor…)

Read this whole file before changing anything. Humans: the readable task list is the shared doc
"MusePal 期末冲刺分工（Shilin · Simiao）"; this file is the same plan, written for agents.

## 1. What this project is

MusePal: a child holds a knob on an ESP32-S3 board and hums; the board uploads the WAV to a FastAPI
server on AWS; the server turns the hum into notes, writes kid-safe lyrics, asks fal.ai
(`fal-ai/ace-step-1.5/cover`) to generate a full song, converts it to 16 kHz WAV, stores it, and pushes
"song ready" to the board over AWS IoT MQTT. End to end is about 17 s when fal is warm.

```
cloud/musepal/transcribe.py  hum WAV -> notes, bpm, key, phrases   (pYIN, 80 Hz high-pass)
cloud/musepal/render.py      notes -> clean reference melody WAV (+ MIDI)   <- source of the "electronic" sound
cloud/musepal/lyrics.py      phrases -> lyrics from a hand-written kid-safe bank (themes: star, animal)
cloud/musepal/generators.py  SongRequest -> fal ACE-Step cover (or "fake" = offline copy of the melody)
cloud/musepal/pipeline.py    hum_to_song(): runs all of the above; DEFAULT_STYLE lives here
cloud/make_song.py           CLI wrapper around hum_to_song() for local experiments
cloud/server/app.py          real API (auth, jobs, S3, MQTT, keep-warm). Owner: Zhixiang
cloud/mock_server/app.py     fake API with the same routes, for app development
cloud/tests/                 pytest; CI runs these on every PR
docs/API.md, docs/openapi.json   the API contract (human / machine)
app/                         parent web app (Simiao)
hardware/                    listening tests, interaction spec (Shilin)
eval/                        transcription eval; add safety eval here
firmware/, selftest/, deploy/    board firmware and AWS deploy. DO NOT EDIT (Zhixiang only)
```

## 2. Setup and commands

Python 3.12 (same as CI). Run everything from `cloud/`.

```bash
cd cloud
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests                                   # must stay green
.venv/bin/python make_song.py tests/fake_hum.wav --generator fake    # offline, free
.venv/bin/python make_song.py my_hum.wav --strength 0.6 --seed 1     # real fal call, needs FAL_KEY
```

- `make_song.py` flags: `--theme` (star|animal), `--style`, `--strength` (cover_strength 0..1),
  `--seed`, `--repeat` (default 3), `--generator` (fal_acestep|fake), `--out`, `--tag`.
- Real generation needs the developer's OWN fal key in `cloud/.env` as `FAL_KEY=...`
  (template: `cloud/.env.example`). About $0.0003 per output second (~1 cent per song).
  fal can take minutes when cold or queued; that is not a bug in our code.
- Reading phone recordings (.m4a) needs ffmpeg (`brew install ffmpeg`).
- Mock API for the web app: `.venv/bin/uvicorn mock_server.app:app --reload --port 8000`,
  then open `http://localhost:8000/docs`.

## 3. Hard rules

1. Never commit secrets: fal keys, tokens, passwords, certificates, `.env`, `secrets.h`.
   Never print them in logs. Use `*.example` templates with empty values.
2. Never commit voice recordings or generated songs (they are personal data). `cloud/hums/`,
   `cloud/out/`, `cloud/data/` are gitignored; keep it that way.
3. The child's raw voice never leaves our server. Only the synthesized reference melody may be
   sent to fal. Do not change that.
4. No AWS access is needed or allowed for this work. Do not add AWS credentials, do not call AWS.
5. Do not edit `firmware/`, `selftest/`, `deploy/`, `.github/`, or the auth/token logic in
   `cloud/server/app.py`. Adding a request field or setting is OK if you also update the docs (rule 6).
6. If you change the API, update in the same PR: `cloud/server/app.py`, `cloud/mock_server/app.py`,
   `docs/API.md`, and regenerate `docs/openapi.json`. Keep old clients working (new fields optional).
7. Work on a branch, open a PR, keep `pytest` green, add tests for new behaviour.
8. Before using any fal parameter other than the ones already in `generators.py`, confirm its name
   and range in fal's docs for `fal-ai/ace-step-1.5/cover` (https://fal.ai/models/fal-ai/ace-step-1.5/cover/api).
   Do not guess parameter names.

## 4. Known state and gaps (check before you start)

- The deployed server may be ahead of GitHub: Zhixiang tested a real-piano reference melody
  (MIDI -> FluidSynth + piano SoundFont) and a new acoustic style on the server. If `render.py` in your
  checkout still synthesizes sine waves, that change has not been pushed yet; ask before re-implementing.
- `generators.py` already sends `vocal_language="zh"`; without it fal barely sings.
- There is no safety module yet. `lyrics.py` uses a fixed bank; any future LLM lyric writer must pass
  the safety check.
- `cloud/server/app.py` has no CORS middleware and the server is plain HTTP for now
  (HTTPS domain pending). A browser app must be tested from `http://localhost`.

## 5. Tasks

### Track S — Shilin: songs sound good, vocals on by default

S1 (P0) Remove the "electronic" sound and odd drums.
- Make the reference melody sound like a real instrument: write MIDI (`render.write_midi` exists),
  render with FluidSynth + a General MIDI SoundFont; legato (no gaps between notes), snap to the beat.
  Keep the sine renderer as a fallback when FluidSynth is missing (CI has no FluidSynth).
- Style presets in `pipeline.py` (3-5, e.g. gentle lullaby / happy kids song / bedtime), acoustic
  instruments, soft or no drums; nothing that implies synth/electronic.
- Tune `cover_strength` (try 0.3-0.8) and, after checking fal docs, guidance/steps.
- Optional post-processing on the final song: fades, loudness normalisation, gentle low-pass before
  16 kHz conversion (`to_device_wav`).
- Acceptance: blind listening test, >=5 hums x (current vs new) x >=3 listeners, 1-5 scores for
  pleasantness / melody match / electronic feel / drum naturalness, in `hardware/listening_tests.md`.
  New version: pleasantness +1 on average, melody match not lower.

S2 (P0) Vocals on by default; off only when asked.
- Add `vocals: bool = True` to `hum_to_song()`, `SongRequest`, and `make_song.py --no-vocals`.
- API: optional form field `vocals` on `POST /v1/hums` (missing = true) and a `vocals` setting in the
  device `desired` settings (default true). Follow rule 6.
- With vocals: style text must ask for a clear (female/child) Chinese vocal; lyrics in the
  `[Verse]/[Chorus]` format `lyrics.py` already produces.
- Without vocals: use fal's documented way to get an instrumental (check docs; ACE-Step convention is
  lyrics `[Instrumental]`) and drop vocal words from the style.
- Acceptance: 10 default songs in a row all have audible vocals; ASR on the output (shared with track M,
  M1) recovers >=50% of the lyric characters on average; `vocals=false` gives no vocals;
  a pytest asserts the default is vocals on.

S3 (P1) Final PPT; S4 (P1) your part of the talk script (music generation and listening tests).

### Track M — Simiao: content safety, parent web app, report

M1 (P0) Safety layer. Nothing unsuitable for children may be sung or shown.
- New `cloud/musepal/safety.py` with:
  - `check_lyrics(text) -> SafetyResult` (allowed: bool, reasons: list[str]); blocklist in a separate
    data file (violence, horror, profanity, sexual, self-harm, dangerous acts, drugs, personal info…),
    handle simple evasions (spaces/punctuation between characters, homophones you list, traditional chars).
  - `check_song_audio(path, expected_lyrics) -> SafetyResult`: transcribe the generated song with a
    local ASR (faster-whisper, CPU, Chinese); reject if any blocked term appears, or if the transcript
    overlaps the expected lyrics too little (model sang its own words). Make the threshold a constant.
  - Inputs are whitelisted: theme and style come only from fixed lists, never free text.
- Wire into `pipeline.py`: check lyrics before generating, check audio after; on failure retry with a new
  seed (max 2), then fall back to a pre-approved safe lyric set, else raise a clear error. Log every block
  (reason only, never audio).
- Make the ASR check skippable in CI (no model download in CI), but on by default in the real pipeline.
- Tests in `cloud/tests/test_safety.py`.

M2 (P0) Safety eval: `eval/safety_cases.json` with >=100 cases (>=60 must-block incl. evasions and
bad words hidden in normal lines, >=40 normal kids' lyrics) and a script printing block rate and
false-positive rate. Acceptance: block rate >=95%, false positives <=5%, 10 normal songs pass the audio
check, and a deliberately injected bad line never produces a song.

M3 (P1) Parent web app in `app/` (mobile-friendly web page).
- Song list (`GET /v1/songs?device_id=`), playback (`GET /v1/songs/{id}/audio?format=mp3`),
  job progress (`GET /v1/jobs/{id}`, `progress` 0..1), device status, volume, and the `vocals`
  switch from S2 (`GET/PATCH /v1/devices/{id}`). Contract: `docs/API.md`.
- Develop against `cloud/mock_server` on localhost. Real server uses header `X-App-Token`
  (read + settings only). The token is given privately by Zhixiang; read it from local config,
  never commit it. Audio requests also need the header (fetch -> blob URL; a bare `<audio src>` can't send headers).
- Acceptance: on a phone browser against the mock server, list / play / progress / volume / vocals switch
  all work.

M4 (P1) Final report, and merge the three talk scripts.

### Track Z — Zhixiang (owner): integration, deploy, board tests, review. Agents: do not do these.

## 6. Definition of done for any PR

- `pytest -q tests` green locally and in CI; new behaviour has tests.
- No secrets, recordings, or generated audio in the diff.
- API changes follow rule 6.
- PR description: what changed, how you tested, listening/eval numbers if relevant.
