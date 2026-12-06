# 🎬 yt-auto — Master System Architecture & Fleet Specification

> **Single Source of Truth for YouTube Automation Fleet**  
> Read this document before inspecting, modifying, or executing operations across the `yt-auto` codebase or channel fleet.

---

## 1. Executive Summary & System Philosophy

`yt-auto` is an autonomous, headless media generation and multi-platform publishing engine. It operates 5 specialized YouTube channels producing 3 Shorts per day per channel (15 Shorts/day fleet-wide) plus 1 rotating long-form video weekly, with zero human intervention.

### Core Tenets:
1. **Fully Headless & Resilient**: Handles API rate limits, provider outages, and temporary network faults via automatic fallbacks and key rotation.
2. **Quality-Gated Publishing**: Video output must pass two strict automated gates before upload:
   - **FFmpeg Black-Screen Detector** (`blackdetect=d=0.8:pix_th=0.10`): Automatically aborts upload if dead frames > 0.8s exist.
   - **Gemini Multimodal Judge AI** (`pipeline/judge.py`): Scores narrative coherence, visual match, pacing, and subtitle synchronization (threshold: ≥ 85/100).
3. **Synthetic Media Compliance**: Mandates YouTube's `containsSyntheticMedia: True` disclosure on all automated uploads to ensure channel longevity and policy compliance.

---

## 2. Multi-Channel Fleet Matrix

The automation fleet is distributed across 5 repositories and corresponding channel identities:

| Channel | Repository | Primary Niche & Persona | Target Topics & Aesthetics | Daily Slots (IST) |
| :--- | :--- | :--- | :--- | :--- |
| **Ch 1** | [`/root/yt-auto`](file:///root/yt-auto) | **Fun Learning**<br>(Science & Frontier Tech) | Quantum mechanics, astrophysics, biotech, computing, advanced materials. | 10:00 AM, 05:30 PM, 02:30 AM |
| **Ch 2** | [`/root/yt-auto-ch2`](file:///root/yt-auto-ch2) | **Nature Nourisher**<br>(Nature & Extreme Biology) | Ocean abyssal fauna, animal adaptations, survival mechanisms, ecosystems. | 11:30 AM, 07:00 PM, 04:00 AM |
| **Ch 3** | [`/root/yt-auto-ch3`](file:///root/yt-auto-ch3) | **Mystery DeMysters**<br>(Mysteries & Warfare Tactics) | Ancient siege secrets, tactical enigmas, historical paradoxes, tactical engineering. | 07:00 AM, 08:30 PM, 01:00 AM |
| **Ch 4** | [`/root/yt-auto-ch4`](file:///root/yt-auto-ch4) | **Marvel Engeneering**<br>(Engineering Marvels & How It Works) | Colossal machines, mega-structures, how extreme mechanisms work, impossible structural feats. | 05:30 AM, 01:00 PM, 10:00 PM |
| **Ch 5** | [`/root/yt-auto-ch5`](file:///root/yt-auto-ch5) | **Mind Here Business**<br>(Business, Global Trade & Market Secrets) | Global supply chain wars, corporate monopolies, dark commodity cartels, economic psychology. | 08:30 AM, 04:00 PM, 11:30 PM |

---

## 3. End-to-End Pipeline Phases

The video generation workflow is divided into discrete, decoupled phases:

```
[ Trigger (Railway Cron / GHA Schedule / Manual) ]
                      │
                      ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 1: Topic Discovery (Gemini + Google Search)   │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 2: Script Writing (Zero-jargon, Hook-first)   │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 3: Voice Generation (Gemini TTS / Kokoro CPU) │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 4: B-Roll Retrieval (Pexels / Pixabay / yt-dlp│
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 5: Timed Subtitles (Word-level .ass dynamic)  │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 6: Music & Procedural SFX (Numpy/Freesound)   │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 7: FFmpeg Video Assembly (Superfast preset)   │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 8: Thumbnail Generation (1280x720 + Overlay)  │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Quality Gates: Strict Black-screen & Judge AI Check │
 └──────────────────────┬──────────────────────────────┘
                        ▼
 ┌─────────────────────────────────────────────────────┐
 │ Phase 9-13: Multi-Platform Upload                   │
 │ (YouTube, Dailymotion, Rumble, Meta Reels, Threads) │
 └─────────────────────────────────────────────────────┘
```

### Phase Details & Implementation Files:
* **Topic Generation** ([`pipeline/phase1_topics.py`](file:///root/yt-auto/pipeline/phase1_topics.py)): Uses Gemini 2.5 Flash with Google Search Grounding to find viral, verified news and cluster topics. Deduplicates against `published_topics.json`.
* **Script Generation** ([`pipeline/phase2_script.py`](file:///root/yt-auto/pipeline/phase2_script.py)): Generates a 4-5 segment hook-driven script with visceral everyday analogies and zero academic filler.
* **Text-to-Speech** ([`pipeline/phase3_tts.py`](file:///root/yt-auto/pipeline/phase3_tts.py)): Uses Gemini TTS voice models (`Aoede`, `Fenrir`, `Charon`, `Kore`, `Puck`) with Kokoro local CPU fallback.
* **B-roll Engine** ([`pipeline/phase4_broll.py`](file:///root/yt-auto/pipeline/phase4_broll.py)): Multi-tier visual scraper utilizing Pexels 4K API, Pixabay, Internet Archive, and sliced YouTube B-roll with fallback to Pollinations AI image animation.
* **Captions** ([`pipeline/phase5_captions.py`](file:///root/yt-auto/pipeline/phase5_captions.py)): Generates rapid-fire single/double-word animated subtitles using Bebas Neue font via ASS subtitle filters.
* **Audio Layer** ([`pipeline/phase6_music.py`](file:///root/yt-auto/pipeline/phase6_music.py), [`pipeline/sfx.py`](file:///root/yt-auto/pipeline/sfx.py)): Dynamic procedural pad chord generator in Numpy layered with transition whooshes at segment boundaries.
* **Assembly** ([`pipeline/phase7_assemble.py`](file:///root/yt-auto/pipeline/phase7_assemble.py)): Combines audio, normalized video slices, Ken Burns panning, subtitle filters, and color curves into 1080x1920 (9:16) MP4.
* **Quality Assurance** ([`pipeline/judge.py`](file:///root/yt-auto/pipeline/judge.py), [`run_publish.py`](file:///root/yt-auto/run_publish.py)): Evaluates video quality and aborts bad runs before publication.
* **Publishing Suite** ([`pipeline/phase9_upload.py`](file:///root/yt-auto/pipeline/phase9_upload.py) to `phase13_threads.py`): Uploads to YouTube Data API v3 and syndicates to Dailymotion, Rumble, Facebook/Instagram Reels, and Threads.

---

## 4. Scheduling & Cloud Architecture (100% GHA Native)

The fleet runs **exclusively and autonomously in the cloud on GitHub Actions (GHA)** via native workflow `schedule:` cron triggers. No local phone/device crons, daemons, or dispatchers are permitted.

### Master Fleet Skill & Auditing:
Fleet health, schedule adherence, and quality gates are monitored via the [`yt-auto-fleet`](file:///root/.agents/skills/yt-auto-fleet/SKILL.md) skill:
```bash
python3 /root/.agents/skills/yt-auto-fleet/scripts/audit_fleet.py
```
To auto-trigger any missed slots:
```bash
python3 /root/.agents/skills/yt-auto-fleet/scripts/audit_fleet.py --dispatch-missed
```

### 24-Hour Master Slot Schedule:

| Slot | UTC Time | IST Time | Target Repo | Workflow | Content Type |
| :---: | :---: | :---: | :---: | :---: | :---: |
| **01** | `00:00` | `05:30` | `yt-auto-ch4` | `generate_short_ch4.yml` | Ch4 Short #1 |
| **02** | `01:30` | `07:00` | `yt-auto-ch3` | `generate_short.yml` | Ch3 Short #1 |
| **03** | `03:00` | `08:30` | `yt-auto-ch5` | `generate_short.yml` | Ch5 Short #1 |
| **04** | `04:30` | `10:00` | `yt-auto` | `generate_short.yml` | Ch1 Short #1 |
| **05** | `06:00` | `11:30` | `yt-auto-ch2` | `generate_short.yml` | Ch2 Short #1 |
| **06** | `07:30` | `13:00` | `yt-auto-ch4` | `generate_short_ch4.yml` | Ch4 Short #2 |
| **07** | `09:00` | `14:30` | *Rotation* | `generate_long.yml` | Weekly Long Video (M:Ch1, T:Ch2, W:Ch5, Th:Ch3, F:Ch4) |
| **08** | `10:30` | `16:00` | `yt-auto-ch5` | `generate_short.yml` | Ch5 Short #2 |
| **09** | `12:00` | `17:30` | `yt-auto` | `generate_short.yml` | Ch1 Short #2 |
| **10** | `13:30` | `19:00` | `yt-auto-ch2` | `generate_short.yml` | Ch2 Short #2 |
| **11** | `15:00` | `20:30` | `yt-auto-ch3` | `generate_short.yml` | Ch3 Short #2 |
| **12** | `16:30` | `22:00` | `yt-auto-ch4` | `generate_short_ch4.yml` | Ch4 Short #3 |
| **13** | `18:00` | `23:30` | `yt-auto-ch5` | `generate_short.yml` | Ch5 Short #3 |
| **14** | `19:30` | `01:00` | `yt-auto-ch3` | `generate_short.yml` | Ch3 Short #3 |
| **15** | `21:00` | `02:30` | `yt-auto` | `generate_short.yml` | Ch1 Short #3 |
| **16** | `22:30` | `04:00` | `yt-auto-ch2` | `generate_short.yml` | Ch2 Short #3 |

---

## 5. Quality Safeguards & Verification Gates

1. **FFmpeg Black Frame Detection**:
   ```bash
   ffmpeg -i output/final_short.mp4 -vf "blackdetect=d=0.8:pix_th=0.10" -f null -
   ```
   If any continuous black duration exceeds 0.8 seconds, upload is immediately terminated.
2. **Gemini Multimodal Judge AI**:
   - Analyzes video frames + audio track.
   - Evaluates:
     1. Hook strength & retention potential (0-25)
     2. Narrative clarity & zero PhD jargon (0-25)
     3. Visual-auditory alignment (0-25)
     4. Subtitle accuracy & timing (0-25)
   - Passing threshold: ≥ 85. If rejected, triggers targeted segment regeneration.
3. **Footage Credits Compliance**:
   - Automatically parses `footage_credits.json` and appends standard Fair Use attribution lines into YouTube video descriptions.

---

## 6. Secrets & Environment Configuration

| Secret / Env Var | Scope | Purpose |
| :--- | :--- | :--- |
| `GEMINI_API_KEYS` | Fleet-wide | Comma-separated Gemini keys for auto-rotation on 429/503. |
| `GEMINI_API_KEY` | Fleet-wide | Primary fallback Gemini API key. |
| `GEMINI_JUDGE_API_KEY`| Fleet-wide | Dedicated Gemini key for Judge AI review to prevent rate-limit starvation. |
| `PEXELS_API_KEY` | Fleet-wide | Primary 4K stock video provider. |
| `PIXABAY_API_KEY` | Fleet-wide | Secondary stock video provider. |
| `YT_CLIENT_ID` | Per Channel | YouTube OAuth Client ID. |
| `YT_CLIENT_SECRET` | Per Channel | YouTube OAuth Client Secret. |
| `YT_REFRESH_TOKEN` | Per Channel | YouTube OAuth Refresh Token (permanent). |
| `GH_TOKEN` / `GH_ALT_TOKEN` | Dispatcher | GitHub PAT for triggering repository workflows via API. |

---

## 7. Diagnostics & Common Failure Modes

### A. Black Screen Section Detected during Publish
* **Symptom**: `❌ CRITICAL UPLOAD BLOCKED! Black screen section detected (1.03s > 0.8s)`.
* **Root Cause**: B-roll normalization produced empty frames or ffmpeg concat filter experienced PTS drift.
* **Resolution**: Re-run generation with `--resume` to fetch fresh B-roll or rebuild assembly with verified clips.

### B. Generate Attempt Timed Out (Exit Code 124)
* **Symptom**: `Generate attempt 2 timed out`.
* **Root Cause**: YouTube B-roll slicing via `yt-dlp` stalled due to anti-bot challenges or slow archive.org download.
* **Resolution**: The pipeline automatically falls back to Pexels 4K clips and Pollinations AI visual generation.

### C. YouTube OAuth `RefreshError`
* **Symptom**: `google.auth.exceptions.RefreshError: invalid_grant: Token has been expired or revoked`.
* **Root Cause**: Google Cloud project is in "Testing" status (tokens expire in 7 days) or credentials revoked.
* **Resolution**: Ensure OAuth Consent Screen is marked **In Production**, and re-generate `YT_REFRESH_TOKEN` via OAuth Playground.

---

## 8. CLI Commands & Quick Reference

```bash
# Generate short video locally (dry run / test)
python run_generate.py --format short

# Resume interrupted generation from cached artifacts
python run_generate.py --format short --resume

# Run publish step with black-screen and judge verification
python run_publish.py

# Bypass Judge AI for manual verification
python run_publish.py --bypass-judge

# Inspect recent runs across all channels
gh run list -R gurination1/yt-auto --limit 5
gh run list -R gurination1/yt-auto-ch2 --limit 5
gh run list -R gurination1/yt-auto-ch3 --limit 5
gh run list -R gurination1/yt-auto-ch4 --limit 5
gh run list -R gurination1/yt-auto-ch5 --limit 5
```

---

## 9. V6 Studio Upgrade (2026-11-30)

| Area | Change | Files |
| :--- | :--- | :--- |
| **Voice (critical fix)** | Gemini 3.x TTS reads the text field verbatim. The old `"Read naturally in a <style> voice: …"` prefix was being **spoken aloud** (verified by transcription). Style now goes only through the Interactions API `speech_metadata.style`; generateContent fallback sends a clean transcript. | `pipeline/gemini.py` |
| **Voice realism** | Shorts are voiced as **one continuous take** (`SINGLE_TAKE_TTS=1`), then split on Whisper word boundaries, so intonation carries across beats. Take-level tempo trim if < 2.55 words/s. De-esser added to vocal chain. Per-segment synthesis is the automatic fallback. | `pipeline/phase3_tts.py` |
| **Anti-template (YouTube Jul-2026 "inauthentic content")** | Creative Director rotates 10 story formats (never repeats the last 4 per channel), runs a **hook tournament** (6 archetype openers → rubric judge incl. honesty), sets a 2–5 word on-screen hook that adds info, a per-video delivery style, and a performance transcript (`tts_text`: ≤1 CAPS stress word per line, ≤2 `<short pause>` tags). State in `creative_state.json`. | `pipeline/creative_director.py`, `phase2_script.py`, `phase7_assemble.py` |
| **Licensing / channel survival** | YouTube B-roll searched **only via YouTube's Creative Commons filter** (`sp=EgIwAQ%3D%3D`, verified CC-BY results). Reddit/TikTok re-uploads disabled. Licensed stock + PD archives ranked ahead of YouTube. | `pipeline/media_policy.py`, `phase4_broll.py`, `video_harvester_engine.py` |

| **Look engine (colour / captions / motion graphics)** | Neon accents (#00E5FF, #00FF66, #DFFF00) and saturation 1.10–1.18 grades replaced by 15 editorial palettes (3 per channel: ink + paper + one accent) with a YUV-native matte grade (sat ≤ 1.0, lifted blacks, highlight roll-off). Palette + caption style (marker / editorial / pop) rotate per video. ASS motion graphics: kinetic stat cards (accent-rule clip wipe, kicker type-on, eased count-up), rendered in the existing single pass. Camera pans now smoothstep-eased with organic drift. | `pipeline/look_engine.py`, `phase5_captions.py`, `phase7_assemble.py` |
| **Bug fix: green bottom third** | The caption scrim stacked 16 overlapping alpha `drawbox` passes; yuv420 chroma truncation drifted the lower 31% of every frame green. Now non-overlapping bands (one blend per pixel). Verified by render. | `phase7_assemble.py` |

| **Music (licence fix + original score)** | Freesound key returns HTTP 403, so every video fell back to 6 incompetech tracks per niche **with no CC-BY credit** (licence breach). Now: credit auto-written to description (`output/music_credit.json`); Google Lyria original per-video score tried first (`MUSIC_ENGINE=auto|lyria|library`) — currently 429 on free tier, activates automatically when the Gemini project gets Lyria quota/billing. | `phase6_music.py`, `run_generate.py` |
| **B-roll ranking: craft + 9:16 safety** | Vision ranker scored only subject relevance. Now also returns per-candidate craft score (focus, composition, light, watermark/compression, garish colour) and crop-safety; among candidates passing relevance ≥ 70 it picks max(0.7·relevance + 0.3·craft − 8 if not crop-safe). Live-tested. | `vision_match.py` |

Env switches: `V6_LOOK` (default `1`), `SINGLE_TAKE_TTS`, `HOOK_TOURNAMENT`, `TTS_PERFORMANCE_MARKUP` (all default `1`), `YOUTUBE_LICENSE_MODE=cc|any|off` (default `cc`), `ALLOW_REDDIT_BROLL=0|1` (default `0`).

## 10. V7 Real-Footage & Reliability Upgrade (2026-11-30)

**Execution:** Oracle VM only (`/opt/yt-auto-fleet`, cron `dispatch.sh` every 20 min). GitHub Actions is disabled at repo level on the nyxxxtech-ai mirrors (prevents double posting). Every staged deploy (`staging/<repo>/` + `.ready`) forces a no-upload verification run; publishing resumes only after a human/agent review creates `.v6_verified`.

| Area | V7 mechanism (file) |
|---|---|
| B-roll tier 0 | `yt_moments.py`: YouTube **Creative-Commons** search (yt-dlp via WARP + deno) → licence re-verified per video → keyframes → **local MobileCLIP** picks 20/48 (+ most-replayed heatmap bonus) → ONE Gemini contact-sheet call maps every line to a timestamp + subject position → cut (12 % tight crop) → frame inspection. ≤3 lines per source video (reused-content policy); ledger avoids reusing moments. |
| B-roll tier 1 | `precision_broll.py`: Pexels/Pixabay (+NASA, **NASA SVS** for space), subject-literal text score, CGI/animation/simulation titles blocked, CLIP pre-rank → Gemini on top 5 → download + inspection; miss → subject-hold reuse; legacy engine last. |
| Local AI | `clip_rank.py` MobileCLIP-S0 ONNX (fp32 vision 45 MB, int8 text 43 MB; pad id 0). `/opt/yt-auto-fleet/models/mobileclip_s0`. Released before captions. |
| Sync | `word_align.py`: faster-whisper base.en (ffmpeg→numpy decode; PyAV too old) + difflib alignment → `output/word_timings.json` used by captions; ladder: prompt-free whisper → Gemini → proportional. Captions lead 70 ms. |
| Editing | Per-video `edit_signature` (whip beats, hook anim rise/type/slam, hook y, card vs annotation); whip-pan transitions; word-snapped cuts; per-shot white-balance/levels match before the look grade; subject-anchored annotation callouts; no on-screen source badges/credit text/progress bar/generic kickers. |
| Sound | `sfx.py` v7 procedural palette (air whoosh on rendered whips, sub boom on reveal, tick on cards). `phase6_music.py`: fresh CC0/CC-BY Openverse (Jamendo/ccMixter) track per video, credit auto-added. |
| Quota | `gemini.VISION_MODELS`: free quota is per (project, model) → 8-model cascade; strongest models first in the Judge; grounding cascade (gemini-2.5-flash is closed to new projects). |
| Gates | Judge runtime guard never approves; hard final gate (only a passing review of the final cut publishes); deterministic real-footage backstop (≥2 CGI segments → reject); grounded fact check of premise + title + lines. Thumbnail failures are non-fatal. |
| Ops | Dispatcher: yt-dlp `--no-deps` update every 3 days with rollback, WARP probe, `yt_src`/`cache_music` purge, MAX_RUN 450m, failed deploy copies retried. |

## 11. V10 Failure-Chain Breaker (2026-12-03)

**Audit (38 runs, 11-30 → 12-03):** 57 topic attempts, 37 rejected as NOT FEASIBLE after ~11 min each = **7.6 h of 12.4 h** of footage work wasted. In 28 of the 37, the storyboard HAD ≥4 shots; they died afterwards in one-way checks (score < 75: 28, soft at full res: 18, watermark on watch: 14, per-source cap: 14, hi-res fetch failed: 14, same-shot gap: 13, look-alike: 7) and nothing refilled them. The same dead topics came back run after run (no cross-run memory). Wikimedia VP9 sources cost a full decode (ffmpeg ignores `-skip_frame nokey` for VP9: 302–467 s per source).

| Fix | Mechanism (file) |
|---|---|
| Closed-loop storyboard | `footage_first.scout`: when checks leave < 4 shots, RE-PLAN (≤2 rounds) from the still-eligible tiles with the verified shots fixed (`_replan_block`): one vision + one watch call instead of a new 11-min topic. Failed picks, and tiles that break the gap / per-source / look-alike rules against the fixed shots, are removed before the call. |
| Source taint | A source is excluded from spares and re-plans after a hi-res fetch failure, 2 soft-at-full-res shots, or a watermark/logo on watch. |
| Early exits | Storyboard `feasible=false` or < 3 strong shots → stop before hi-res downloads, local checks and the watch call (those outcomes were already final). |
| Crop-aware watch | `shot_index.refine`: for ≥1000p landscape sources the viewer sees a 9:16 strip (~28 % of the width). The model reports burned-in marks as a box (`overlay`); `_overlay_visible` mirrors the real crop/pan math, so a corner watermark is rejected only if it falls inside the strip. Full-frame (sub-1000p band) shots reject any mark. OCR cut inspection + judge still check the final cut. |
| Hi-res retry | `yt_moments.fetch_hires`: one retry (WARP reconnect first if the SOCKS port is down, same identity); yt-dlp runs `--no-quiet` so failures log the real reason. |
| Keyframe-only decode | `shot_index._keyframes_av` (PyAV): VP9/VP8/AV1 keyframe packets only, evenly spaced, 150 s budget (~9× faster than the full decode). H.264 keeps the ffmpeg path. |
| Topic ledger | `topic_ledger.py` → `topic_ledger.json` per channel: footage failures block a topic 30 days (fetch/infra failures 6 h, story-gate failures 3 days); seeded once from the channel's last 10 days of logs; the phase-1 prompt is told which subjects had no usable footage. |
| Observability | `[Footage] time split: gather / index / storyboard / hi-res / checks / watch / re-plan` + drop counters per attempt; `[Timing]` marks at the end of topic selection and each re-plan. |
| Thumbnail probe (V10.1) | `yt_moments.thumb_probe`: before any YouTube download, the top 12 title matches are scored on their free i.ytimg.com auto frames (hq1–hq3) with MobileCLIP vs junk classes, and `maxresdefault` 404 = probably sub-720p (25/26 hit, 3/40 false → soft penalty). The 3 that look most like the subject are downloaded. Validated vs full keyframe scans of 148 sources: r = 0.77. Zero Gemini calls. |
| Hook + value gate (V10.3) | `judge.story_audit(value=True)` in the phase-2 pre-render story gate (same single call): `hook_score` (line 1 opens a question/stake without giving the answer; a shot description ≤ 40) and `value_score` (one non-obvious, concrete takeaway; the last line pays it off, not a restatement). Gate score = min(story, value, hook+20) ≥ 75; weak hook/ending lines go to the repair, whose prompt now defines line 0 = hook, last line = payoff. Calibrated on the 7 latest passed demos: 6 scored hook 35–65 / value 35–52, SPMT 78/92. The final judge is unchanged. |
| Logic review (V10.4) | A failed storyboard call (every model/key) is "API unavailable": the run stops trying topics and the ledger records nothing (it used to read as "weak footage" → 30-day block). An attempt made with the YouTube tier off counts as infra (6 h). Re-plan-tainted spares are filtered out of the plan. Thumbnail probe: one batched CLIP pass, model released before the downloads (650 MB cap), HEAD for maxresdefault. Hi-res retry only for transient failures. Story-gate repair receives weak lines in its own 0-based numbering (was 1-based: "[1, 5]" pointed at line 2 and a non-existent line instead of the hook and the ending). |
| Head-noun confusers (V10.5) | `footage_first.head_confusers`: for a compound subject whose last word is a generic object ("wind **tunnel**", "dry **dock**", "oil **tanker**", "Great **Wall**"), "a tunnel"/"an ordinary tunnel" become CLIP confusers in the thumbnail probe, the stock prescreen and the on-subject gate. Mach 7 run: 3 Pexels "futuristic tunnel"/"train tunnel" clips were planned as wind-tunnel footage (judge 36). On its frames, every stand-in went negative except one borderline frame (+0.008); the real shock tunnel (+0.03–0.04) and NASA wind tunnel (+0.006–0.007) stayed positive. Species names are excluded. |
| Repair fail-fast (V10.6) | `run_generate`: when the first review rejects ≥ 3 segments and ≥ 60 % of them (`JUDGE_FAILFAST_SHARE`), the footage was wrong at the root, so no stock-patch repair loop (Dec: ≥ 4 failed → 0/2 rescued; 3 failed → 1/2, a video the owner rated bad; each try = stock re-fetch + re-render + review, 30–90 min). 1–2 failed segments are still repaired (2/4 rescued). |
| Repair exclusion (V10.7) | `run_generate` repair loop: before re-fetching a rejected segment, its current source (credit `video_url` + stock fingerprint) goes into `used_urls`. Mach 7 run: the repair re-picked the same rejected 'futuristic tunnel' Pexels stand-in (vscore 95), because plan cuts are marked used under a footage-plan id, not the stock fingerprint. |
| Cut-off replies (V10.8) | `gemini.generate_text`: `finishReason == MAX_TOKENS` (or an empty reply) → one retry on the same model with double `maxOutputTokens` and `thinkingBudget` 2048. The script call gets 16384 tokens, temperature 0.5 on retries. The 12-03 business run lost its script to 3 truncated JSON replies (thinking tokens count against the output budget). |
| Re-plan never empty (V10.9) | The re-plan prompt inherited "feasible = false if fewer than 4 strong shots": with 1 verified shot and 19 eligible tiles the model returned nothing (12-03 acoustic-levitation run; round 1 put all 6 picks on ONE video against the ≤ 2-per-video rule). Re-plan now always returns its best picks (honest scores filter them); an empty reply is logged as API failure vs model refusal. |
| Title tier first (V10.10) | Thumbnail ranking: a title naming the WHOLE subject always outranks visual scores and is never skipped as "junk". MobileCLIP does not know rare concepts: the 3 real "Snow Roller" videos scored vis 0–0.33 while cars driving on snow scored 1.0, so the cars were downloaded (12-03). Scene-word confusers were tested and rejected (they push the real footage down too). |
| Whole-subject evidence (V10.11) | `footage_first.subject_hit`: a title names the WHOLE subject (1–2 words: all; 3+: head + one more). Used for the thumbnail tier and the phase-1 census (2 points per whole-subject YouTube title, 1 per partial; the census passed "snow rollers" on car-in-snow videos and "plastron effect" on game videos). Not a hard reject: the one feasible topic of 12-03 (Pele's hair) was found through partial matches. |
| Footage-led topics (V10.11) | `topic_ledger` also remembers `feasible` (storyboard carried) and `made` (judge passed) topics, seeded once from 30 days of logs. `proven_hint()` (excluding currently blocked ones) goes into the phase-1 prompt: ≥ 3 of 6 topics must be a NEW non-school angle on a proven-footage subject. The surprise lives in the angle, on a subject cameras love. |
| Model discovery (V10.12) | `gemini._discover_models`: once a day (fleet cache `gemini_models.json`), the API's model list adds new `gemini-X.Y-flash[-lite]` models (full before lite, newest first) and moves unlisted ladder models last. First run found `gemini-3.1-flash-lite-preview` + `gemini-2.5-flash-lite` (extra free quota); TTS/image/omni variants are excluded. Any failure → the static ladder. |
| Watch call budget (V10.13) | `shot_index.refine` stops walking the model list after `SHOT_FINE_CALL_BUDGET_S` (240 s): under "503 high demand" on every model, one watch took 653 s (12-03). The watch only refines in/out; shots keep their planned windows. |
| Judge-repair re-hunt (V10.14) | `footage_first.rehunt`: when the judge rejects segments, ONE fresh hunt runs over YouTube CC + all open archives (Pexels, Pixabay, Commons, NASA, Archive…) for every rejected line, excluding every source the video already used or the judge rejected (`_gather(exclude=…)`). Same indexing (`_index_sources`, shared with `scout`), ONE vision call with per-line slots that carry the judge's reason (`_repair_block`), the same local checks + hi-res + watch. New shots replace only those lines in `output/yt_moments.json` (un-served), so the normal plan cut path cuts them. Lines it cannot fill fall back to the old repair (stock, with the V10.7 exclusion). The V10.6 early stop now fires only when the hunt re-shot fewer than half of a ≥ 60 % rejection. |
| Story gate vs judge (V10.15) | Pele run 12-03: gate 80 (hook 75), judge 55 after a ~40 min render. Re-testing the same script: gate 50 / judge-test 88 (same model): single LLM story scores swing ~30 points, but the NAMED weak lines were stable (lines 2 and 6, scenery, the lines the judge rejected). The gate now (1) fails a script that never says a distinctive subject word (`_subject_named`); (2) confirms a pass with the judge's exact test (`story_audit(avoid=[first model])`, need 70); (3) repairs weak lines named on the first pass once before render. If that repair does not re-pass, the version that passed is kept, with its footage plan restored (`_snapshot_story`), so it never turns a pass into a fail. |
| Named-thing filter (V10.16) | `_gather`: capitalised words in brackets or italics (Latin species names) no longer count as a named place, and titles not naming the topic's place are dropped only when ≥ 3 results name it (`NAMED_FILTER_MIN`). 12-03 jumping-spider run: "(*Phidippus audax*)" in the topic kept 1 of 14 CC videos (the census found 9 whole-subject ones). |
| Spine numbers (V10.17) | The story audit no longer treats numbers in the idea steps as requirements. 12-03 jumping-spider run: the spine said "40 times its body length", the fact-checked narration said six; three repairs looped at story 55 because the fact gate kept correcting the number. |
| Gate never skipped (V10.18) | When no full model answers (daily quota), the pre-render story audit retries on lite Flash models (`story_audit(allow_lite=True)`); the final judge stays full-only. 12-03 trench run: gate skipped → ~40 min render → judge story 45 ("wanders off into trench art"). |
| Surgical story fix (V10.19) | On a judge STORY rejection, `phase2.repair_story_lines` rewrites ONLY the judge-flagged lines (`script_flags`), same word budgets/rules, fact-checked, and re-tests with the judge's story test (≥ 70) BEFORE any re-render. Then: one-take re-voice, re-cut only changed lines (and lines whose voice grew > 0.35 s) from the cached planned shots, reuse all other footage and the music, re-render, re-judge. Once per video. 12-03: three rendered videos were discarded on story 45–55 although the judge named the failing lines. |

| Subject punch-in (V10.20) | `yt_moments._cut`: when the storyboard says the subject sits low (`subject_y` ≥ 0.62) in a sharp source (≥ 1000p, never the fit band), scale up to 1.3× more and crop around the subject vertically instead of the frame centre; `_subject_canvas` follows the same window so callouts stay on the subject. 12-03 crawler demo: the last two shots were ~75 % empty sky. |
| Colour (V10.21) | `look_engine`: palettes `cobalt_print` and `blueprint` used UI blue (#3D6BF2/#4C8BF5) as the headline accent, which reads as generic AI colour and is low contrast on grey industrial footage (crawler demo hook "BUBBLES VS LASERS"). Headline is now warm amber, secondary a muted cyanotype blue (#5E7FA8/#6F93B8). |
| Card wording (V10.22) | `stat_card_events`: "5 DEG INCLINE" -> "5° INCLINE" (the crawler demo card showed the abbreviation, counting up 2 -> 5 in UI blue; the colour is fixed by V10.21). |
| Fit band (V10.23) | Sub-1000p sources (archival): the blurred fill behind the sharp band was brightness -0.30 / saturation 0.6 and read as black bars (crawler demo Saturn V shot). Now -0.16 / 0.82, band height 0.56 × screen (`FIT_BAND_H`; 720p source ≈ 1.5× upscale). |
| Hook rewrite (V10.24) | Story gate: when `hook_score` < 60, `_hook_rewrite` asks for 3 hooks that open the question WITHOUT the payoff; a local spoiler check (`_spoiler_words`: distinctive idea/mechanism words, never numbers, the first beat or the subject) rejects options that say the most distinctive mechanism word or ≥ 2 mechanism words; the first clean, non yes/no option replaces line 0 and is re-tested. Jumping spider (hook 45 after 2 generic repairs): "uses hydraulic legs" rejected, "jumps fifty times its length with almost no leg muscle" chosen. |
## 12. AGENT HANDOFF — state as of 2026-12-03 16:50 UTC (read this first)

**Where it runs.** Oracle E2.1.Micro VM `ubuntu@129.154.242.55` (1 GB RAM, 1/8 OCPU, ap-mumbai-1), fleet dir `/opt/yt-auto-fleet/`. There is one dir per channel: `yt-auto` (science), `yt-auto-ch2` (nature), `yt-auto-ch3` (history), `yt-auto-ch4` (engineering), `yt-auto-ch5` (business). Cron runs `dispatch.sh` every 20 min (CRON_TZ=UTC). GitHub Actions is disabled. Repos are `github.com/nyxxxtech-ai/<repo>` (ch5 branch `main`, the others `master`). Local working copies live at `/root/yt-auto*`. The SSH key is local only. The same VM hosts other projects (WhatsApp node app, auto-apply job; never touch `auth_info_guri`). `frappe-school-erp-micro` must not be touched. Free tier forever: no PAYG / billing upgrades.

**Deploy procedure (never edit live files in place).**
1. Edit `/root/yt-auto`, then `cp` the changed files to `/root/yt-auto-ch2..5` (code files are identical across channels; PROJECT.md differs, so append, don't overwrite).
2. In each repo, `git commit` (end with the Co-Authored-By / Claude-Session lines), then push with `NYX_GH_TOKEN` from `/root/local_env.sh` as a Basic auth header.
3. Stage: `rm -f staging/<repo>/.ready; mkdir -p staging/<repo>/pipeline`, `scp` the changed files (run_generate.py goes in the staging root), `py_compile`, remove `__pycache__`, then `touch .ready` LAST.
4. The dispatcher applies staging only while the fleet is idle. Every deploy resets verification.
5. `dispatch.sh` itself is deployed atomically: write `.new`, run `bash -n`, then `mv`. The repo copy is `scripts/oracle/dispatch.sh`.

**PUBLISHING APPROVED (owner, 2026-12-03 ~17:20 UTC): automatic YouTube publishing ON for all 5 channels.** `.v6_verified` is created by `/opt/yt-auto-fleet/enable_publish_after_deploy.sh` (one-shot) as soon as the pending staged deploys (V10.20–V10.23) are applied. Every later staged deploy deletes `.v6_verified` by design (`dispatch.sh` line ~89). The owner's approval stands, so after any future deploy, re-create `.v6_verified` once the new code has passed a verification run (or run the same one-shot pattern). Every upload still requires judge PASSED ≥ 85 with no failed segments, plus the black-screen QC.

**Verification / publishing gate.** Every deploy forces no-upload verification runs (round-robin over channels). A PASSED video is archived to `/opt/yt-auto-fleet/demos/` (newest 15 kept). **Publishing stays OFF until the owner explicitly approves** (creating `/opt/yt-auto-fleet/.v6_verified`); never create it without their OK. Never bypass QC (black-screen detector, Judge AI). Do not hand-start or kill runs unless the owner asks.

**Owner preferences (memory).** Natural, conversational narration with ONE connected idea (cause → effect). No school-level topics. No AI slop / generic colours / stand-in footage. Demos must be the pipeline's own passed output. Each demo gets an honest virality/value critique. Fix things surgically, not by rewriting.

**Pipeline flow (one run).**
1. Phase 1 topic: LLM batch → novelty filter → census (`open_sources.footage_census`) → topic ledger (`topic_ledger.py`: blocks dead topics, steers to proven-footage subjects).
2. `footage_first.scout`: `_gather` (YouTube CC search → thumbnail probe `yt_moments.thumb_probe` → analysis downloads; open archives) → `_index_sources` (junk gate, shot index) → Gemini vision storyboard → early exits → hi-res fetch → local checks → watch (`shot_index.refine`, crop-aware overlay check) → spare promotion → closed-loop re-plan (≤ 2 rounds).
3. Phase 2 script: spine, creative director, fact gate, table read, story gate (`_story_gate`: hook/value/story + confirm + named-subject check + weak-line repair).
4. Phase 3 TTS (one take) → Phase 4 cut planned shots (`precision_broll` → `yt_moments.clip_for_segment`) → Phase 5 captions/motion graphics → Phase 6 music → Phase 7 assembly.
5. Judge (`judge.review_video`: per-segment vision + story audit), then repair:
   - STORY rejection → `phase2.repair_story_lines` (V10.19 surgical fix).
   - FOOTAGE rejection → `footage_first.rehunt` (V10.14 fresh hunt), then stock fallback.
   - Fail-fast when most segments failed and the hunt found nothing.
6. `judge_only.py` resumes when the judge was unavailable.

**Today's versions V10–V10.19:** all described in the table rows above. Deployed live: up to V10.17 (applied 15:40). **Staged, not yet live: V10.18 (lite fallback for the pre-render story audit) and V10.19 (surgical story fix + novelty list-reply fix).** They apply when the current engineering run (crawler-transporter, started 15:42) ends. All of these were verified offline with mocks (scratch tests) and by a compile+import integration check of the staged bundle on the VM. The first LIVE exercise of the re-hunt and of the story fix has NOT happened yet: watch the logs for `[Rehunt]` and `[StoryFix]`.

**STATUS SNAPSHOT 2026-12-03 17:41 UTC (latest).**
- LIVE on all 5 channels since 17:40: everything up to V10.24 (re-plan, ledger, thumbnail probe, re-hunt, surgical story fix, hook rewrite, punch-in, amber accents, 5° cards, fit band, model discovery). Nothing staged.
- PUBLISHING ON since 2026-12-03 17:40:25 UTC (`.v6_verified`, owner approval). The 17:40 science run was still picked as a no-upload verification run; uploads start from the next judge-passed run. Any future staged deploy deletes `.v6_verified`: re-create it after the new code passes a verification run.
- Last results: 16:51 crawler (ch4) PASSED 97 (in demos/; "five degree" claim likely wrong, its fact/story checks were skipped by quota). 17:36 Singapore sand (ch5) failed the pre-render story gate (hook 40–50; score noise 70 → 45 → 52; ran before the V10.24 hook rewrite).
- First live checks to do: `[StoryGate] hook ... rewritten`, `[StoryFix]`, `[Rehunt]`, `punch-in` in the next logs; the first real uploads (run_publish logs).
- Remaining work: rare-topic bias; afternoon Gemini quota exhaustion; story-score noise (consider averaging 2 audits); no alerting; watermark-from-thumbnails; storyboard-sprite section downloads; a fuller motion-graphics pass.

**Open issues / next steps (priority order).** (V10.20 subject punch-in staged 17:1x; visual critique of the crawler demo: generic saturated-blue hook title 'BUBBLES VS LASERS' and letterboxed archival bands are next for the motion-graphics/look pass.)
1. Watch the first live `[StoryFix]` / `[Rehunt]` runs. Check that re-voiced durations fit the re-cut shots and that `served` release works (`output/yt_moments.json`).
2. Gemini free-tier quota is exhausted in the afternoon (UTC). Fact gate, story gate and Lyria get skipped and the judge may be unavailable. Daily reset is around 08:00 UTC. Model discovery (`gemini_models.json`) adds new free models daily.
3. Hooks often give the answer away (jumping-spider run: hook 45 after 2 repairs). Consider a dedicated hook rewrite in the gate.
4. Topics still lean to rare phenomena. Monitor whether `proven_hint` steering raises the feasible rate (`grep "storyboard .* FEASIBLE" logs`).
5. Pass rate today: no new passed demo since 01:39 UTC (the most recent demos are science candle 0139 and business Hormuz 0054). Failures moved from footage to story; V10.15/18/19 target that.
6. Not built: alerting (no notification if the fleet stops producing); a deterministic watermark detector from thumbnails; section downloads via storyboard sprites (`open_sources.yt_storyboard_frames` / `yt_download_section` exist, unused).

**Useful commands.**
- `ssh ubuntu@129.154.242.55 'tail -20 /opt/yt-auto-fleet/logs/dispatcher.log'`
- Latest run log: `ls -t /opt/yt-auto-fleet/logs/*_short.log | head -1`
- Grep markers: `[Footage] time split`, `re-plan`, `[StoryGate]`, `[StoryFix]`, `[Rehunt]`, `[Judge AI] Score`, `[Ledger]`, `thumbnail probe`.

---

## 13. V10.25 End-to-End Reliability, Reject-Memory & Upload Fixes (2026-12-04)

### Audit Findings (`2026-12-03 19:20 UTC` -> `2026-12-04 14:23 UTC`)
The fleet WAS enabled (`.v6_verified` active, all 5 YouTube OAuth tokens `ok`) but **6 of 7 completed Dec 4 runs exited `rc=1`** (`ch4 @05:20Z` `5swxkwocRBc` was the only pass at Judge `97/100`):
1. **Reject memory / `topic_ledger.py` & `run_generate.py` blind spots**: `run_generate.py` marked topics `"feasible"` immediately after `scout()` and never wrote `"infeasible"`, `"judge_fail"`, `"story_fail"`, or `"qc_fail"` when downstream Judge/StoryFix/Surgical/QC rejected the finished video. Dead rendered subjects (`gold bars`, `Microwave Toothpick Plasma`) remained `"feasible"` in `proven_hint()`, steering Phase 1 back to failing subjects; adopted `_alternates` were also not appended to `published_topics.json`.
2. **StoryGate & `_plain_ok` deadlocks (`phase2_script.py`)**: `_plain_ok` (`<= 5.9` avg letters, `<= 3` words `>= 8` chars) rejected natural technical rewrites across `TableRead`, `StoryGate`, `FactGate`, and `StoryFix` (`ch1` microwave, `ch2` cuttlefish, `ch3` Masada). `_story_gate` also burned attempts on `_hook_rewrite` + `continue` (skipping body-line repair and introducing ungrounded claims) and failed to deterministically catch mid-script `?` lines (`Line 3` upward inflection on `ch1`).
3. **Generic-subject hijack, `Rehunt` `0/X`, & banned-source recycling (`footage_first.py`, `yt_moments.py`, `vision_match.py`)**: Overly generic subjects (`"water droplets"`) pulled unrelated experiments (`Kelvin Thunderstorm 40kV`); `retarget` ran even at `topic_match=45`; `rehunt()` searched `tg["shows"]` (the rejected clip's description) instead of `tg["line"]`/`broll_query`; `yt_moments.spare_for_segment(..., allow_repeat=True)` recycled Judge-rejected YouTube IDs; `_heuristic_frame_check` rejected sharp shallow-DoF macro stock (`lap=0.81`).
4. **Judge / Best-of / Long-form / Concurrency (`judge.py`, `run_generate.py`, `gemini.py`)**: `_KeyPool` lacked thread locking so parallel Judge threads hit the same key slot simultaneously on `503`/`429`; `main._best` did not restore `_best_video.mp4` and best `report` before `surgical_repair_and_reverify`; long-form `ThreadPoolExecutor` caused duplicate clip races (`pixel diff 0.1`); `vision_match.py` used a static model list instead of `rotate_models()`.
5. **Meta IG Upload (`phase12_meta.py`)**: `uguu.se` DNS failed (`NXDOMAIN`) and `tmpfiles.org/dl` redirected to HTML (`2207085`).

### V10.25 Fixes Applied (All 5 Repos)
| File | V10.25 Fix |
|---|---|
| `pipeline/topic_ledger.py` | Failure outcomes supersede prior speculative `"feasible"` entries; added `judge_fail` (21d) & `qc_fail` (3d); added `blocked_subject()` (`>=2` recent footage/judge fails without `"made"` win); `proven_hint()` prioritizes `"made"` and excludes any subject whose latest failure is newer than its latest win; trailing `\n` on writes. |
| `pipeline/phase1_topics.py` | Filter `_alternates` through `topic_ledger.blocked()`; added `record_published_topic()` called after `scout`/retarget adoption. |
| `pipeline/phase2_script.py` | Relaxed `_plain_ok()` to exempt domain/topic stems and allow everyday 8–9 letter words while still blocking thesaurus bloat; fixed `_story_gate()` so `_hook_rewrite` runs at most once without starving body-line repair, includes `premise_correction`, adds explicit subject-name requirement when `_subject_named` fails, validates facts, and deterministically flags mid-script trailing `?` lines; added retry + `?` guard in `repair_story_lines()` (`[StoryFix]`); synced `FactCheck` `premise_correction` (`premise_ok=False`) into `topic["topic"]`, cleared stale draft `idea`/`spine`, and injected `VERIFIED FACT CORRECTION` into `_ensure_spine`, `regen_prompt`, `rewrite_prompt`, `_table_read`, `_story_gate`, and `repair_story_lines()` (eliminating `FactGate` vs `TableRead`/`StoryGate` loops, e.g. `ch3` `170003Z`); added sha1 `_fact_sig` deduplication in `_final_fact_gate()`, moved `_repeat_repair()` ahead of initial `_final_fact_gate()`, and consolidated `_table_read()` to one post-loop grounded check (eliminates redundant Phase 2 grounding sweeps); separated `_plain_ok` vs `_on_story` reject log reason in `_final_fact_gate`. |
| `pipeline/footage_first.py` | Anchor generic-only subjects (`subj_st <= _GENERIC_STEMS`) with distinctive topic nouns in `_gather()`; drop non-full-subject `vis=0.0` thumbnails whenever better signals exist; lowered `CLIP_SAMPLE_BIG=64` + added 16-frame fast-gate early reject inside `_junk_gate()` (cuts off-topic `0–5%` dud scans from `113–153s` down to `~16s`); calibrated `RETARGET_MIN_MATCH=35` (from `55`, which rejected valid retargetable `topic_match=40-45` wildlife/engineering footage on `ch2`/`ch4`) and added early `< 35` exit right after storyboard before spending hi-res/`watch` time; added `_filter_cgi_shots()` right after `_storyboard()` so topics whose shots explicitly depict CGI/animation/3D renders/diagrams reject pre-download (`ch2 074143` spent 95m rendering 2D/3D animations -> Judge `45/100`); build `rehunt()` queries from `tg["line"]` / `broll_query`, log dropped picks cleanly, `REHUNT_MIN_SCORE=70`. |
| `pipeline/yt_moments.py` | Persist Judge-rejected IDs via `ban_sources()` so `clip_for_segment()` / `spare_for_segment()` never recycle rejected videos; expand `_BAN` to drop WWE/UFC wrestling & RPG/game walkthrough/cutscene false matches (`wwe`, `smackdown`, `roman reigns`, `dawnwalker`, `boss fight`, `cutscene`, etc.); cache `bars_crop()` once per cut; cache `_scene_cuts()` + use `fps=4,scale=160:-2`; defer neighbor-window `_scene_cuts()` checks in `spare_for_segment(..., allow_repeat=True)` until a sorted candidate is selected (eliminates up to 20 synchronous 1080p FFmpeg scans / 5–15 min CPU stalls per fallback segment); add 30-min `_ARCHIVE_DEAD_UNTIL` circuit breaker in `_archive_videos()`. |
| `pipeline/precision_broll.py` | Ban systemic anachronism/re-enactment/watermark sources via `yt_moments.ban_sources()` immediately on cut frame rejection so neighbour offsets of a backyard reenactment clip are never recycled; assign `amin` backup score to `cands[best_idx]` when `vision_rank_broll_detailed` returns `ok=True` with empty `candidate_scores`. |
| `pipeline/phase4_broll.py` | Enforce `seg_hard_deadline` (`max(budget*2, 240)` short / `420` long) across `precision_broll` + legacy fallbacks so `max(deadline, ...)` runway resets never stretch one hopeless segment into 30–47 min (`ch2 074143` `Phase 4` took `2849s`). |
| `pipeline/judge.py` | `JUDGE_SEG_MIN` (`72`) for per-segment threshold while keeping `Mismatch`/`Slop` strict and overall pass bar `>= 85`. |
| `pipeline/vision_match.py` | Added 4x4 cell peak-sharpness check to `_heuristic_frame_check` so crisp shallow-DoF macro stock passes; switched model loops to health-sorted `rotate_models()`; added `_cand_text()` to skip thinking-model `thought` parts and populated `norm_scores[idx]` when `best_index`/`confidence >= 70` arrives with empty `candidate_scores` (so `precision_broll.py` stops discarding accepted matches at score `0`, e.g. `ch3 094002` Seg 3). |
| `pipeline/gemini.py` | Added `threading.RLock()` to `_KeyPool` + immediate `_idx` rotation in `get_available_key()` to eliminate multi-thread key collisions; use `rotate_models()` on `use_grounding=True` (stops hammering dead `gemini-2.5-flash` first); classify empty-`quotaIds` `"billing details"` 429s as per-model daily exhaustion and isolate `tools=[google_search]` 429s into `grounding:<model>` keys (via `_post_with_rotation` + `has_model_capacity()`) so 0-quota Search Grounding never poisons base `gemini-3-flash-preview` / `3.6-flash` / `2.5-flash` or triggers false `gemini pool exhausted` fleet deferrals (`Dec 5 13:20–13:40Z`); skip same-model toolless retry when error is dead/exhausted/overloaded/404; proactively cap default `thinkingBudget` on Gemini 2.5/3.x Attempt 1 (`GEMINI_DEFAULT_THINKING=1536`) to eliminate `MAX_TOKENS` empty-reply retries. |
| `pipeline/shot_index.py` | Lowered default `KF_CAP` from `150` to `80` keyframes (`~47%` less decode + CLIP CPU per long documentary while keeping full `MIN_WIN_S >= 3s` coverage). |
| `pipeline/phase7_assemble.py` | Switched intermediate Step 1/2 temporary encodes (`_norm.mp4`, batch xfade/trim) from `-preset superfast -crf 17` to `-preset ultrafast -crf 15` (`~35–45%` faster on 1/8 OCPU while preserving higher intermediate bitrate before Step 4's `-preset veryfast -crf 18` master). |
| `pipeline/phase12_meta.py` | Switched `_ig_upload_reel()` to Meta native direct binary upload (`upload_type=resumable` -> `rupload.facebook.com/ig-api-upload/v22.0`), keeping temp-host URL only as fallback (removed dead `uguu.se`). |
| `run_generate.py` | Record terminal ledger outcomes (`story_fail`, `infeasible`, `judge_fail`, `qc_fail`, `infra`); guard retarget `angle` via `validate_topic_boundary()` + `is_duplicate()` before ledger `"feasible"`; record adopted alternates in `published_topics.json`; persist corrected `topic.json` + record both original/corrected topics on `story_fail`; call `yt_moments.ban_sources()` on Judge rejections; refresh `_build_review_metadata()` per Judge attempt (ignoring `yt_moments` raw titles); sync `main._best` (`_best_video.mp4` + `report`) before `surgical_repair`; default `BROLL_LONG_WORKERS=1` to eliminate long-form duplicate clip races & OOM. |

### Live Verification & Operational Notes (2026-12-04 -> 2026-12-05)
- **Live V10.25.1 & V10.25.2 verification (`Dec 4 15:40Z` -> `Dec 5 06:34Z`)**:
  - `ch2 @15:40Z` (`rc=1`, `4384s`) & `ch3 @17:00Z` (`rc=1`, `2996s`) surfaced `RETARGET_MIN_MATCH=55` rejecting `topic_match=40` retargets and `FactCheck` vs `Spine`/`StoryGate` premise-correction deadlock; both fixed in **V10.25.2**.
  - `V10.25.2` verification passed across **4/4 completed verification slots**: `ch5 @21:05Z` (`90/100`), `yt-auto @22:55Z` (`85/100`), `ch2 @00:19Z` (`89/100`), `ch3 @06:14Z` (`96/100`), plus `ch4 @19:47Z` (`95/100`). All 5 YouTube OAuth tokens `ok`; `.v6_verified` enabled at `Dec 5 06:34Z`.
- **Live post-switch latency & bottleneck findings -> V10.25.3 (`Dec 5 07:41Z–10:30Z`)**:
  - `ch2 @07:41Z` (*Cone Snail*, `6300s`, `rc=1`): Judge rejected at `45/100` because storyboard chose `"Animation of..."` / 3D CGI shots and `Phase 4` burned `2849s` (`47.5m`) in legacy fallback after `deadline = max(deadline, ...)` repeatedly reset the 110s segment cap.
  - `ch3 @09:40Z` (*Roman Gladius*): `yt_moments.spare_for_segment(..., allow_repeat=True)` burned `5+` minutes spinning synchronous `1080p` `_scene_cuts` FFmpeg scans across all lines x 4 offsets; `gemini-2.5-flash` empty-`quotaIds` 429s + hardcoded grounding-first order caused `71–171` 429 retries per run.
  - Fixed in **V10.25.3** (`gemini.py`, `yt_moments.py`, `footage_first.py`, `phase4_broll.py`).
- Remaining external credential issue (non-blocking for YouTube): `THREADS_ACCESS_TOKEN` / `THREADS_USER_ID` returned OAuth `190` on `ch4 @05:20Z` — refresh Meta Threads env credentials separately when updating social tokens.

## 14. V11 Pre-Render Clip Gate, Diverse Web B-Roll & Narrative Cohesion Redesign (2026-12-05)
- **Root-Cause Architectural Redesign** (after `Dec 4–5` 48h audit: 11/18 runs looping `60–177m` across repeated full FFmpeg renders and single-source YouTube slop):
  1. **Pre-Render Visual & Duplicate Gate (`pipeline/judge.py` `audit_pre_render_clips` + `run_generate.py`)**: Inspects raw `output/broll_{i}.mp4` clips BEFORE Phase 5/6/7 `assemble_video()`, using multi-point filmstrip frames (`pipeline/visual_dedup.py`) and pairwise pixel-diff uniqueness (`diff >= 24.5`), surgically swapping only failing segments in-place (~1–2m) instead of burning 10–20m per failed full composite. Phase 7 visual styling & editing remain untouched.
  2. **Deterministic Cross-Segment Dedup (`pipeline/visual_dedup.py`)**: Enforces pixel-diff uniqueness (`>= 25.0`) at cut/accept time across `footage_first.rehunt` (`>= 18s` spacing), `precision_broll.fetch`, `phase4_broll._fetch_broll_core`, and `surgical_repair.replace_single_segment`.
  3. **Diverse Web B-Roll Scan & Semantic Stock Rescue (`pipeline/open_sources.py`, `footage_first.py`, `precision_broll.py`, `phase4_broll.py`, `surgical_repair.py`)**:
     - Added `coverr_videos()`, `expand_web_angles()`, and `diverse_web_broll_scan()` fanning multi-angle queries across Pexels, Pixabay, Coverr, Wikimedia Commons, NASA, DVIDS, Europeana, ESO/ESA, YouTube CC, and archival HD photos.
     - Fixed `footage_first._gather` discarding non-stem commercial/archival stock (`77+ Pexels / 45+ Pixabay -> 0`); now retains CLIP-verified semantic matches via `osrc.prescreen()`.
     - Cleared stale rejected `shot_plan.shows` constraints when `BROLL_REPAIR_MODE=1`, relaxed rigid `-45` stock penalty (`phase4_broll.py`), balanced top-12 vision batching (`<= 3` per source), and eliminated `4x` duplicate `_youtube_candidates` waterfall searches.
  4. **Feasibility & Continuous Hooking Scripts (`pipeline/visual_feasibility.py`, `pipeline/phase2_script.py`)**: Added Wikimedia Commons hit check in `shot_hits()`, raised `TOPIC_CENSUS_N=5`, enforced causal noun-bridging & eye-hooking open loops, persisted fact corrections into `_show_tell_gate`, and fixed `_story_gate` `att == 3` trailing-repair blind spot with soft-pass protection (`>= 68` when named & question-free).

  5. **V11.3–V11.4 Latency & Parity Hardening (`phase1_topics.py`, `yt_moments.py`, `shot_index.py`, `footage_first.py`, `judge.py`, `run_generate.py`)**: Expanded glue stopwords in `is_duplicate()`, banned audio/gear/non-space-nebula homonyms before download, halved `KF_CAP=42` & max YT `2` (`<=420s`), fixed `1080p` marine/wildlife softness false-drops + 3-shot hybrid plan, aligned Pre-Render Clip Gate to exact single mid-frame parity with Judge Attempt 1, and added `Surgical-First` post-render fast swap (`<=2` failed clips skips 10m rehunt).
  6. **V11.5 Live-Probed Web Search & Batch Open-Image Acquisition (`open_sources.py`, `precision_broll.py`, `phase4_broll.py`, `surgical_repair.py`, `visual_feasibility.py`, `video_harvester_engine.py`, `yt_moments.py`, `judge.py`, `run_generate.py`)**: Audited live VM HTTP endpoints (`DVIDS_API_KEY`/`EUROPEANA_API_KEY`/`SMITHSONIAN_API_KEY` unset): added zero-key DVIDS RSS video resolver (`dvids_videos`), soft-cooldown `archive_videos()`, removed Coverr `sort="popular"` relevance bug (plus noun relaxation), added query sanitization + 2-word anchor fallback & `720p` tier in Pexels/Pixabay, sped `commons_videos` sleep `1.0s->0.15s` with 90s retry backoff, added parallel `search_open_images()` across Wikimedia Bitmaps + Openverse + iNaturalist Research Grade (with `cc-by` regex fix) + Pexels/Pixabay Photos, added shared CLIP + single-batch Vision `fetch_best_open_image_batch()`, eliminated `precision_broll` `_hold()` blocking web archival search, fixed `phase4_broll` FIFO `yt-dlp` task starvation via fast-API round-robin ordering, banned `remaster`/`sound stage`/`album` music false hits in `yt_moments._BAN`, fixed `surgical_repair` Step 1 `budget*0.55` aborting Vision `92-95` winners before download, eliminated 2/3 redundant Judge `ffmpeg`/`ffprobe` spawns in `judge.py`, guaranteed Pre-Render re-audit of swapped clips + `word_align.release()`/`malloc_trim(0)` memory cleanup before Phase 7, and unified Wikimedia `licence_ok` + contact `UA`.
  7. **V12 Deep End-to-End 1/8-OCPU Speedup, Search Hygiene & Render Overhaul (`open_sources.py`, `visual_feasibility.py`, `footage_first.py`, `yt_moments.py`, `shot_index.py`, `phase1_topics.py`, `phase2_script.py`, `phase3_tts.py`, `vision_match.py`, `gemini.py`, `precision_broll.py`, `phase4_broll.py`, `surgical_repair.py`, `look_engine.py`, `phase5_captions.py`, `phase6_music.py`, `sfx.py`, `phase7_assemble.py`, `phase8_thumbnail.py`, `qc_report.py`, `run_generate.py`)**: Eliminated triple Phase 1 search discard via census `_prefetch` handoff + persistent `cache_broll/wd_terms.json` + pooled HTTP/CLIP prescreen (no 6x MobileCLIP reload thrashing); pre-filtered storyboard picks before hi-res fetches + added targeted `yt_download_section()` range pulls; fixed 1080p rocket/plume false softness drops via 4x4 cell-peak Laplacian (`_viewer_softness`); eliminated double `_junk_gate()` CLIP pass; aligned `vision_match.py` with `judge.py` (subject anchor, candidate titles, 9:16 crop-before-scoring, CGI ban); enforced creator/author diversity (`author:<name>` dedup blocking repeated Pexels creators across a Short); stripped conversational/question fluff (`why`/`does`/`hitting`/`toy`/`test`) + NSFW bans in Wikipedia/Commons/Openverse queries & compacted `720px` uint8 OCR (cutting 160 MB RAM spikes); fixed `StoryGate` `_best` rollback snapshot desync with `footage_plan.json` and raised Shorts word budget (`TARGET_WORDS=76`) + real multi-cut splitting; freed leaked `whisper_model`/`MobileCLIP` + module caches under `650M MemoryMax`; eliminated `24x drawbox`, temporal `noise`, `vignette`, per-word `\blur6` `libass` cache misses, dual Step 3+4 audio graphs (single `output/audio_mix.wav` + static cached `scrim_vignette.png` + `-preset superfast` Step 4), vectorized `sfx._v7_biquad_bp` & `phase8_thumbnail` gradient, and fused `qc_report` single-pass scan.
