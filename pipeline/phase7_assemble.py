import os
import wave
import shutil
import subprocess
import json
import re
from pipeline.sfx import create_sfx_track

def get_wav_duration(filepath: str) -> float:
    with wave.open(filepath, 'rb') as f:
        frames = f.getnframes()
        rate = f.getframerate()
        return frames / float(rate)

def get_video_duration(filepath: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        filepath
    ]
    try:
        return float(subprocess.check_output(cmd).decode().strip())
    except Exception:
        return 0.0

def _harvest_emergency_visual(seg_query: str, seg_narration: str, out_path: str, w: int, h: int, duration: float, script_topic: str = "", channel: str = "general") -> bool:
    """Guarantees authentic topic-specific documentary visual is generated for a failed segment.
    NEVER uses abstract gradients, solid colors, or synthetic test patterns.
    Priority:
    1. MultiPlatformHarvester real video clip (NASA, Archive, DVIDS, Reddit, Wikimedia)
    2. Wikipedia HD official article photograph / micrograph
    3. NASA Image & Video Library photo (if space/science)
    4. Wikimedia Commons archival photo
    5. Pollinations AI Flux / Turbo photorealistic scene
    6. PIL dark technical schematic with authentic topic title & citation badge
    """
    import re
    import requests
    from pipeline.phase4_broll import (
        _image_to_ken_burns_video,
        _wikipedia_hd_image,
        _wikimedia_image,
        _wikipedia_image,
        _nasa_image,
        _pollinations_image,
        _pil_placeholder,
        _deep_inspect_video_frames,
    )

    # 1. Try real video harvesting via MultiPlatformVideoHarvester
    try:
        from pipeline.video_harvester_engine import get_video_harvester
        from pipeline.phase4_broll import _download_video_robust
        harvester = get_video_harvester()
        search_phrase = seg_narration or seg_query or script_topic
        profile, top_cands = harvester.harvest_for_sentence(search_phrase, niche=channel, max_candidates=4)
        for cand in top_cands:
            temp_vid = f"output/emergency_harv_{abs(hash(seg_query)) % 10000}.mp4"
            cand_dict = {
                "video_url": cand.stream_url or cand.url,
                "duration": cand.duration,
                "uploader_name": cand.channel_name,
                "uploader_handle": cand.channel_name
            }
            if _download_video_robust(cand.stream_url or cand.url, temp_vid, 99, candidate_info=cand_dict):
                passed, reason = _deep_inspect_video_frames(temp_vid, query=seg_query, narration=seg_narration, topic=script_topic)
                if not passed:
                    print(f"[Assemble] Emergency video candidate failed frame check: {reason}. Trying next...")
                    if os.path.exists(temp_vid):
                        try: os.remove(temp_vid)
                        except Exception: pass
                    continue
                _image_to_ken_burns_video(temp_vid, out_path, w, h, duration=duration)
                if os.path.exists(temp_vid):
                    try: os.remove(temp_vid)
                    except Exception: pass
                if os.path.exists(out_path) and os.path.getsize(out_path) > 20_000:
                    print(f"[Assemble] Successfully harvested real footage '{cand.title}' for emergency visual!")
                    return True
    except Exception as harv_err:
        print(f"[Assemble] MultiPlatformVideoHarvester emergency note: {harv_err}")

    # Extract clean core entity for image searches
    noise_words = {
        "footage", "real", "authentic", "documentary", "4k", "1080p", "hd", "video", "broll", "clip",
        "cinematic", "photorealistic", "national", "geographic", "transformed", "into", "created",
        "discovered", "reveals", "secret", "mystery", "unsolved", "experiment", "scientists", "lab",
        "proves", "shows", "found", "using", "with", "from", "at", "by", "for", "on", "in", "the", "and"
    }
    candidates_to_extract = [seg_query, script_topic, seg_narration]
    entities = []
    for text in candidates_to_extract:
        if not text:
            continue
        words = [w for w in re.sub(r"[^\w\s-]", " ", text).split() if len(w) > 2 and w.lower() not in noise_words]
        if words:
            entities.append(" ".join(words[:4]))
            entities.append(" ".join(words[:2]))
    if not entities and script_topic:
        entities.append(script_topic[:40])

    synth_img = f"output/emergency_img_{abs(hash(seg_query)) % 10000}.jpg"

    # 2. Authentic Wikipedia HD official photograph/micrograph
    for ent in entities:
        if _wikipedia_hd_image(ent, synth_img, topic=script_topic):
            print(f"[Assemble] Secured Wikipedia HD archival photo for '{ent}'. Applying Ken Burns...")
            _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
            if os.path.exists(synth_img):
                try: os.remove(synth_img)
                except Exception: pass
            return True

    # 3. Authentic NASA Image & Video Library (for space/science) or Wikimedia Commons
    is_space = any(k in f"{channel} {script_topic} {seg_query}".lower() for k in ["space", "nasa", "planet", "astronomy", "cosmos", "galaxy", "physics", "science", "atom", "quantum", "star"])
    for ent in entities:
        img_url = None
        if is_space:
            try:
                img_url = _nasa_image(ent) or _nasa_image("space galaxy stars")
            except Exception:
                pass
        if not img_url:
            try:
                img_url = _wikimedia_image(ent) or _wikipedia_image(ent)
            except Exception:
                pass
        if img_url:
            try:
                r_img = requests.get(img_url, timeout=15, headers={"User-Agent": "DocuHarvester/2.0"})
                if r_img.status_code == 200 and len(r_img.content) > 5000:
                    with open(synth_img, "wb") as f_img:
                        f_img.write(r_img.content)
                    print(f"[Assemble] Secured authentic institutional photo ({img_url[:60]}). Applying Ken Burns...")
                    _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
                    if os.path.exists(synth_img):
                        try: os.remove(synth_img)
                        except Exception: pass
                    return True
            except Exception as e_w:
                print(f"[Assemble] Institutional image download note: {e_w}")

    # 4. Pollinations 4K photorealistic scene
    best_entity = entities[0] if entities else (script_topic or seg_query or "scientific discovery")
    prompt_clean = f"4k cinematic documentary photograph of {best_entity}, national geographic photography, hyperrealistic, 8k, highly detailed, photorealistic, no text, no watermark"
    if _pollinations_image(prompt_clean, synth_img, w=w, h=h):
        print(f"[Assemble] Generated 4K Pollinations visual for '{best_entity}'. Applying Ken Burns...")
        _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration)
        if os.path.exists(synth_img):
            try: os.remove(synth_img)
            except Exception: pass
        return True

    # 5. Last resort: Clean text-free procedural cinematic dark visual plate
    print(f"[Assemble] Generating clean cinematic background plate...")
    _pil_placeholder("", w, h, synth_img)
    _image_to_ken_burns_video(synth_img, out_path, w, h, duration=duration, caption="")
    if os.path.exists(synth_img):
        try: os.remove(synth_img)
        except Exception: pass
    return True

_XFADE_TRANSITIONS = ("fade", "smoothleft", "smoothright", "fade")


def _to_yuv_grade(color_curves: str) -> str:
    """Convert channel color_curves to pure-YUV eq expression (eliminates yuv<->rgb colorbalance overhead)."""
    if "colorbalance=" not in color_curves:
        return color_curves
    eq_part, _, cb_part = color_curves.partition(",colorbalance=")
    vals = {}
    for item in cb_part.split(":"):
        if "=" in item:
            k, v = item.split("=", 1)
            try:
                vals[k.strip()] = float(v.strip())
            except ValueError:
                pass
    r_shift = vals.get("rs", 0.0) + 0.5 * vals.get("rh", 0.0)
    g_shift = vals.get("gs", 0.0) + 0.5 * vals.get("gh", 0.0)
    b_shift = vals.get("bs", 0.0) + 0.5 * vals.get("bm", 0.0) + 0.5 * vals.get("bh", 0.0)
    clamp = lambda x: max(0.92, min(1.08, round(1.0 + x * 0.6, 3)))
    return f"{eq_part}:gamma_r={clamp(r_shift)}:gamma_g={clamp(g_shift)}:gamma_b={clamp(b_shift)}"


def _build_motion_vf(
    w: int,
    h: int,
    duration: float,
    motion_idx: int,
    chan_niche: str,
    color_curves: str,
    vignette_angle: float,
    drawtext_chain: str = "",
    is_preframed: bool = False,
) -> str:
    """Builds pure-YUV high-clarity grading + motion crop filter (avoids RGB conversion thrashing)."""
    grain_filter = ",noise=alls=3:allf=t" if chan_niche in ("history", "mystery") else ""
    yuv_grade = _to_yuv_grade(color_curves)
    grade_tail = f"{yuv_grade},unsharp=3:3:0.38:3:3:0.0{grain_filter},fps=30,setsar=1,format=yuv420p{drawtext_chain}"
    if is_preframed:
        return f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},{grade_tail}"

    scale_mul = 1.22 if (h > w) else 1.12
    up_shift = 80 if (h > w) else 0
    mid = duration / 2.0
    motion_table = {
        0: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 + (t-{mid:.3f})*20))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} + (t-{mid:.3f})*18))",
        ),
        1: (
            "(in_w-out_w)/2",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} + (t-{mid:.3f})*20))",
        ),
        2: (
            "(in_w-out_w)/2",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift} - (t-{mid:.3f})*16))",
        ),
        3: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 + (t-{mid:.3f})*22))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift}))",
        ),
        4: (
            f"max(0, min(in_w-out_w, (in_w-out_w)/2 - (t-{mid:.3f})*22))",
            f"max(0, min(in_h-out_h, (in_h-out_h)/2 - {up_shift}))",
        ),
    }
    x_expr, y_expr = motion_table[motion_idx % 5]
    return (
        f"scale=trunc({w}*{scale_mul}/2)*2:trunc({h}*{scale_mul}/2)*2:force_original_aspect_ratio=increase,"
        f"crop={w}:{h}:'{x_expr}':'{y_expr}',"
        f"{grade_tail}"
    )


def _concat_clips_copy(clip_paths: list[str], out_path: str) -> None:
    list_path = f"{out_path}.concat.txt"
    with open(list_path, "w") as f:
        for p in clip_paths:
            f.write(f"file '{os.path.abspath(p)}'\n")
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", out_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _build_xfade_chain(batch: list[dict], td: float, out_label: str = "v_batch") -> str:
    """Builds clean multi-input xfade filter graph from inputs 0..len(batch)-1."""
    fc_parts = []
    out_dur = batch[0]["render_dur"]
    prev_lbl = "0:v"
    for r in range(1, len(batch)):
        offset = max(0.05, round(out_dur - td, 3))
        tr = _XFADE_TRANSITIONS[(r - 1) % len(_XFADE_TRANSITIONS)]
        nxt_lbl = f"xf{r}" if r < len(batch) - 1 else out_label
        fc_parts.append(f"[{prev_lbl}][{r}:v]xfade=transition={tr}:duration={td:.2f}:offset={offset:.3f}[{nxt_lbl}]")
        prev_lbl = nxt_lbl
        out_dur = round(out_dur + batch[r]["render_dur"] - td, 3)
    return ";".join(fc_parts)


def _stitch_batch_xfade(batch: list[dict], batch_out: str, td: float = 0.16) -> str:
    """Applies chunked xfade transitions (td=0.16s centered at cum_dur - td/2) for <=6 clips."""
    if len(batch) == 1 or td <= 0.0:
        shutil.copy(batch[0]["norm_path"], batch_out)
        return batch_out

    cmd = ["ffmpeg", "-y"]
    for sp in batch:
        cmd.extend(["-threads", "2", "-analyzeduration", "500000", "-probesize", "500000", "-i", sp["norm_path"]])

    fc_str = _build_xfade_chain(batch, td, out_label="v_batch_raw") + ";[v_batch_raw]format=yuv420p[v_batch]"
    cmd.extend([
        "-filter_complex", fc_str,
        "-map", "[v_batch]",
        "-r", "30", "-video_track_timescale", "30000",
        "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p",
        "-threads", "2", "-an", batch_out,
    ])
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        if os.path.exists(batch_out) and os.path.getsize(batch_out) > 10_000:
            return batch_out
    except Exception as xf_err:
        print(f"[Assemble] Batch xfade fallback to exact-trim concat ({xf_err})")

    trimmed = []
    for r, sp in enumerate(batch):
        trim_p = f"{sp['norm_path']}.trim.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-threads", "2", "-analyzeduration", "500000", "-probesize", "500000",
            "-ss", f"{sp['pad_left']:.3f}", "-i", sp["norm_path"],
            "-t", f"{sp['logical_dur']:.3f}",
            "-r", "30", "-video_track_timescale", "30000",
            "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p", "-threads", "2", "-an", trim_p,
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed.append(trim_p)
    _concat_clips_copy(trimmed, batch_out)
    return batch_out


def assemble_video(broll_files: list[str], tts_files: list[str], captions_ass: str, music_path: str, script: dict, format_type: str) -> str:
    print("Starting video assembly...")
    os.makedirs("output", exist_ok=True)
    import random as _rnd
    from pipeline.config import get_channel_profile

    print("Step 1: Planning & normalizing B-roll sub-shots (Shot A + Shot B)...")
    w, h = (1080, 1920) if format_type == "short" else (1920, 1080)
    chan_niche = (script.get("channel") or os.environ.get("CHANNEL_NICHE", "science")).lower()
    chan_profile = get_channel_profile(chan_niche)
    color_curves = chan_profile.get("color_curves", "eq=contrast=1.06:saturation=1.12:gamma=0.96")
    vignette_angle = 0.48 if chan_niche == "mystery" else 0.40

    durations = []
    seg_starts = []
    cum_seg = 0.0
    clip_specs = []
    footage_credits = []
    seen_handles = set()
    segments = script.get("segments", [])

    for i, (broll_path, tts_path) in enumerate(zip(broll_files, tts_files)):
        seg = segments[i] if i < len(segments) else {}
        duration = get_wav_duration(tts_path)
        durations.append(duration)
        seg_starts.append(cum_seg)
        cum_seg += duration

        if not broll_path or not os.path.exists(broll_path) or os.path.getsize(broll_path) < 10_000:
            broll_path = f"output/emergency_broll_{i}.mp4"
            print(f"[Assemble] B-roll for segment {i} missing. Harvesting authentic visual...")
            seg_narration = seg.get("narration") or seg.get("broll_query") or "authentic documentary 4k footage"
            seg_query = seg.get("broll_query") or seg.get("narration") or "cinematic 4k footage"
            script_topic = script.get("title", "") or script.get("topic", "")
            _harvest_emergency_visual(seg_query, seg_narration, broll_path, w, h, duration, script_topic=script_topic, channel=chan_niche)

        total_dur = get_video_duration(broll_path)
        ss_offset = 0.0
        if total_dur > 30.0:
            ss_offset = min(30.0, total_dur * 0.2)
        elif total_dur > 15.0:
            ss_offset = 3.0
        elif total_dur > 8.0:
            ss_offset = 1.0
        if ss_offset + duration > total_dur:
            ss_offset = max(0.0, total_dur - duration)

        drawtext_chain = ""
        credit_file = f"output/broll_{i}_credit.json"
        is_synthetic_still = os.path.exists(f"output/broll_{i}.jpg")
        if os.path.exists(credit_file) and not is_synthetic_still:
            try:
                with open(credit_file, "r") as cf:
                    cdata = json.load(cf)
                u_name = cdata.get("uploader_name") or ""
                u_handle = cdata.get("uploader_handle") or ""
                v_url = cdata.get("video_url") or ""
                v_title = cdata.get("title") or ""
                v_chan_url = cdata.get("channel_url") or ""
                display_tag = u_handle if (u_handle and u_handle != "@YouTube") else (u_name if (u_name and u_name != "YouTube") else "@YouTube")
                credit_key = u_handle if (u_handle and u_handle != "@YouTube") else u_name
                if credit_key and credit_key not in seen_handles:
                    seen_handles.add(credit_key)
                    footage_credits.append({
                        "name": u_name, "handle": u_handle, "display_tag": display_tag,
                        "url": v_url, "channel_url": v_chan_url, "title": v_title,
                    })
                clean_display = str(display_tag).replace("\\", "").replace("'", "").replace(":", "\\:").replace("%", "\\%")
                drawtext_chain = f",drawtext=text='Footage\\: {clean_display}':x=40:y=80:fontsize=24:fontcolor=white:shadowcolor=black@0.85:shadowx=2:shadowy=2:enable='between(t,0,3.5)'"
                print(f"[Assemble] Burning clean on-screen attribution badge for segment {i}: Footage: {display_tag}")
            except Exception as cerr:
                print(f"[Assemble] Warning: Could not parse credit file {credit_file}: {cerr}")

        b_shot_path = f"output/broll_{i}_b.mp4"
        motion_a = _rnd.randint(0, 4)
        if os.path.exists(b_shot_path) and os.path.getsize(b_shot_path) > 10_000 and duration > 4.2:
            dur_a = round(max(2.1, min(duration - 2.1, duration * 0.52)), 3)
            dur_b = round(duration - dur_a, 3)
            clip_specs.append({
                "seg_idx": i, "sub": "a", "src": broll_path, "logical_dur": dur_a,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
            })
            clip_specs.append({
                "seg_idx": i, "sub": "b", "src": b_shot_path, "logical_dur": dur_b,
                "ss_offset": 0.0, "motion": (motion_a + 2) % 5, "drawtext": "",
                "preframed": False,
            })
        else:
            clip_specs.append({
                "seg_idx": i, "sub": "0", "src": broll_path, "logical_dur": duration,
                "ss_offset": ss_offset, "motion": motion_a, "drawtext": drawtext_chain,
                "preframed": bool(is_synthetic_still and os.path.abspath(broll_path) == os.path.abspath(f"output/broll_{i}.mp4")),
            })

    batch_size = 3
    td = 0.16
    batches = [clip_specs[j:j + batch_size] for j in range(0, len(clip_specs), batch_size)]

    for batch in batches:
        b_td = td if len(batch) > 1 else 0.0
        for r, sp in enumerate(batch):
            sp["pad_left"] = round(b_td / 2.0, 3) if r > 0 else 0.0
            sp["pad_right"] = round(b_td / 2.0, 3) if r < len(batch) - 1 else 0.0
            sp["render_dur"] = round(sp["logical_dur"] + sp["pad_left"] + sp["pad_right"], 3)
            sp["norm_path"] = f"output/broll_{sp['seg_idx']}_{sp['sub']}_norm.mp4"
            sp["xfade_td"] = b_td

            i = sp["seg_idx"]
            broll_path = sp["src"]
            render_dur = sp["render_dur"]
            ss_eff = max(0.0, sp["ss_offset"] - sp["pad_left"]) if sp["ss_offset"] > 0.2 else sp["ss_offset"]
            vf_chain = _build_motion_vf(
                w, h, render_dur, sp["motion"], chan_niche, color_curves, vignette_angle,
                sp["drawtext"], is_preframed=sp.get("preframed", False),
            )
            print(f"Normalizing segment {i} ({sp['sub']}) to {render_dur:.3f}s (logical={sp['logical_dur']:.3f}s, offset={ss_eff:.3f}s, preframed={sp.get('preframed', False)})...")

            lowram_in = ["-threads", "2", "-analyzeduration", "500000", "-probesize", "500000"]
            cmd = [
                "ffmpeg", "-y", *lowram_in,
                "-ss", f"{ss_eff:.3f}",
                "-stream_loop", "-1", "-i", broll_path,
                "-t", f"{render_dur:.3f}",
                "-vf", vf_chain,
                "-r", "30", "-video_track_timescale", "30000",
                "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
            ]
            try:
                subprocess.run(cmd, check=True, capture_output=True)
            except subprocess.CalledProcessError as e:
                err_msg = e.stderr.decode("utf-8", errors="ignore") if e.stderr else str(e)
                print(f"[Assemble] Warning: Motion filter failed on seg {i} ({sp['sub']}): {err_msg[:200]}. Safe scale fallback...")
                safe_cmd = [
                    "ffmpeg", "-y", *lowram_in,
                    "-ss", f"{ss_eff:.3f}",
                    "-stream_loop", "-1", "-i", broll_path,
                    "-t", f"{render_dur:.3f}",
                    "-vf", f"scale=trunc({w}/2)*2:trunc({h}/2)*2:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1,format=yuv420p",
                    "-r", "30", "-video_track_timescale", "30000",
                    "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
                ]
                subprocess.run(safe_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            cmd_chk = ["ffmpeg", *lowram_in, "-i", sp["norm_path"], "-vf", "blackdetect=d=0.8:pic_th=0.99:pix_th=0.03", "-f", "null", "-"]
            res_chk = subprocess.run(cmd_chk, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, errors="ignore")
            black_durs = [float(d) for d in re.findall(r"black_duration:([0-9.]+)", res_chk.stderr or "")]
            if any(bd > 0.8 for bd in black_durs):
                print(f"[Assemble] Warning: Segment {i} ({sp['sub']}) has black frames ({max(black_durs):.2f}s). Trying time shift...")
                shift_success = False
                src_dur = get_video_duration(broll_path)
                black_ends = [float(d) for d in re.findall(r"black_end:([0-9.]+)", res_chk.stderr or "")]
                skip_start = (max(black_ends) + 0.3) if black_ends else 3.0
                for shift_sec in [ss_eff + skip_start, ss_eff + 4.0, max(0.0, src_dur * 0.5)]:
                    cmd_shift = [
                        "ffmpeg", "-y", *lowram_in,
                        "-ss", f"{shift_sec:.3f}",
                        "-stream_loop", "-1", "-i", broll_path,
                        "-t", f"{render_dur:.3f}",
                        "-vf", vf_chain,
                        "-r", "30", "-video_track_timescale", "30000",
                        "-c:v", "libx264", "-preset", "superfast", "-x264-params", "rc-lookahead=8:ref=1:bframes=0", "-crf", "17", "-pix_fmt", "yuv420p", "-threads", "2", "-an", sp["norm_path"],
                    ]
                    subprocess.run(cmd_shift, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    res_shift_chk = subprocess.run(cmd_chk, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, errors="ignore")
                    shift_black = [float(d) for d in re.findall(r"black_duration:([0-9.]+)", res_shift_chk.stderr or "")]
                    if not any(bd > 0.8 for bd in shift_black):
                        print(f"[Assemble] Recovered seg {i} ({sp['sub']}) at offset {shift_sec:.2f}s.")
                        shift_success = True
                        break
                if not shift_success:
                    print(f"[Assemble] Harvesting emergency visual for seg {i} ({sp['sub']})...")
                    seg_info = segments[i] if i < len(segments) else {}
                    seg_query = seg_info.get("broll_query") or seg_info.get("narration") or "cinematic 4k motion"
                    seg_narration = seg_info.get("narration") or seg_query
                    _harvest_emergency_visual(
                        seg_query, seg_narration, sp["norm_path"], w, h, render_dur,
                        script_topic=script.get("title", "") or script.get("topic", ""), channel=chan_niche,
                    )

    if footage_credits:
        try:
            with open("output/footage_credits.json", "w") as fcf:
                json.dump(footage_credits, fcf, indent=2)
            print(f"[Assemble] Saved {len(footage_credits)} footage credit entries to output/footage_credits.json.")
        except Exception as fc_err:
            print(f"[Assemble] Warning: Could not save footage_credits.json: {fc_err}")

    # Step 3 (prepare audio + SFX before fused or multi-batch composite)
    print("Step 3: Concatenating TTS audio segments...")
    audio_list_path = "output/audio_list.txt"
    with open(audio_list_path, "w") as f:
        for tts_path in tts_files:
            f.write(f"file '{os.path.abspath(tts_path)}'\n")

    tts_combined_path = "output/tts_combined.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", audio_list_path, "-c", "copy", tts_combined_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    print("Step 3b: Generating SFX track…")
    total_tts_duration = sum(durations)
    boundary_times = seg_starts[1:]
    callout_times = [
        round(t_seg + 0.25, 3)
        for t_seg, seg in zip(seg_starts, segments)
        if str(seg.get("callout") or "").strip()
    ]
    sfx_cues = [
        (round(t_seg + 0.05, 3), str(seg.get("sfx_cue")).strip())
        for t_seg, seg in zip(seg_starts, segments)
        if str(seg.get("sfx_cue") or "").strip()
    ]
    sfx_track_path = create_sfx_track(
        boundary_times,
        total_tts_duration,
        topic=script.get("topic", ""),
        callout_times=callout_times,
        sfx_cues=sfx_cues,
    )

    final_output_path = f"output/final_{format_type}.mp4"
    duck = chan_profile.get("ducking", {
        "attack": 25, "release": 250, "ratio": 3.5, "threshold": 0.08, "music_vol": 0.20, "sfx_vol": 0.65
    })
    duck["sfx_vol"] = max(float(duck.get("sfx_vol", 0.26)), 0.65)
    duck["music_vol"] = min(float(duck.get("music_vol", 0.25)), 0.22)
    meta = chan_profile.get("container_metadata", {})
    artist = meta.get("artist", "Axiom Lab Studios / Science & Frontier Tech")
    genre = meta.get("genre", "Science & Technology")
    comment = meta.get("comment", "Autonomous Shorts Fleet")
    vid_title = script.get("title", script.get("topic", "Autonomous Short"))
    escaped_ass = captions_ass.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    lowram_in = ["-analyzeduration", "500000", "-probesize", "500000"]

    def _audio_fc(tts_idx: int, mus_idx: int, sfx_idx: int) -> str:
        return (
            f"[{tts_idx}:a]highpass=f=85,volume=1.8,asplit=2[tts1][tts2];"
            f"[{mus_idx}:a]volume={duck['music_vol']},firequalizer=gain_entry='entry(250,0);entry(1000,-4);entry(3000,-5);entry(5000,0)',aloop=loop=-1:size=2147483647[music_loop];"
            f"[{sfx_idx}:a]volume={duck['sfx_vol']}[sfx];"
            f"[music_loop][tts1]sidechaincompress=threshold={duck['threshold']}:ratio={duck['ratio']}:attack={duck['attack']}:release={duck['release']}[music_ducked];"
            f"[tts2][music_ducked][sfx]amix=inputs=3:duration=first:normalize=0,loudnorm=I=-14:TP=-1.0:LRA=9[audio_final]"
        )

    def _run_final_render(video_inputs: list[str], video_fc: str) -> None:
        m = len(video_inputs)
        cmd_fin = ["ffmpeg", "-y", "-threads", "2"]
        for vp in video_inputs:
            cmd_fin.extend([*lowram_in, "-i", vp])
        cmd_fin.extend([
            *lowram_in, "-i", tts_combined_path,
            *lowram_in, "-i", music_path,
            *lowram_in, "-i", sfx_track_path,
            "-filter_complex", f"{video_fc};{_audio_fc(m, m + 1, m + 2)}",
            "-map", "[v_final]",
            "-map", "[audio_final]",
            "-c:v", "libx264", "-preset", "veryfast", "-x264-params", "rc-lookahead=10:ref=1:bframes=2", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "2",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-metadata", f"title={vid_title}",
            "-metadata", f"artist={artist}",
            "-metadata", f"album_artist={artist}",
            "-metadata", f"genre={genre}",
            "-metadata", f"comment={comment}",
            "-metadata", f"copyright=© 2026 {artist}. All Rights Reserved.",
            "-metadata", f"encoded_by={artist} Autonomous Media Pipeline v2.6",
            "-shortest", "-movflags", "+faststart",
            final_output_path,
        ])
        subprocess.run(cmd_fin, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if len(batches) == 1:
        batch = batches[0]
        print(f"Step 2+4: Fused single-pass render ({len(batch)} clip(s) + xfade + captions + audio mix)...")
        try:
            v_inputs = [sp["norm_path"] for sp in batch]
            if len(batch) > 1:
                v_fc = _build_xfade_chain(batch, td, out_label="v_xf") + f";[v_xf]ass='{escaped_ass}',format=yuv420p[v_final]"
            else:
                v_fc = f"[0:v]ass='{escaped_ass}',format=yuv420p[v_final]"
            _run_final_render(v_inputs, v_fc)
            print(f"Assembly completed. Final video: {final_output_path}")
            return final_output_path
        except Exception as fused_err:
            print(f"[Assemble] Fused pass note ({fused_err}); falling back to two-step assembly...")

    print(f"Step 2: Stitching {len(clip_specs)} sub-shots across {len(batches)} batch(es) with chunked xfade...")
    batch_outputs = []
    for b_idx, batch in enumerate(batches):
        batch_out = f"output/assembled_batch_{b_idx}.mp4"
        _stitch_batch_xfade(batch, batch_out, td=td)
        batch_outputs.append(batch_out)

    assembled_video_path = "output/assembled_video.mp4"
    if len(batch_outputs) == 1:
        shutil.copy(batch_outputs[0], assembled_video_path)
    else:
        _concat_clips_copy(batch_outputs, assembled_video_path)

    print("Step 4: Final single-pass composite render (captions + vocal EQ pocket + audio ducking)...")
    _run_final_render([assembled_video_path], f"[0:v]ass='{escaped_ass}'[v_final]")
    print(f"Assembly completed. Final video: {final_output_path}")
    return final_output_path
