"""V9.39 judge-only resume.

A finished video whose review could not run (Gemini quota / overload: "judge still unavailable") used to be thrown
away with ~85 min of real work on a 1/8-OCPU box. run_generate now leaves output/.judge_pending (the exact review
metadata). The dispatcher calls this script on a later tick, when a full model answers again: the SAME judge reviews
the SAME final video. No regeneration, no repair, no shortcut: anything but a clean PASS fails closed.

Exit codes: 0 = PASSED (thumbnail made, judge_report.json written), 1 = rejected, 3 = judge still unavailable
(pending marker kept for the next tick), 2 = nothing to judge.
"""
import json
import os
import sys

PENDING = "output/.judge_pending"
FINAL = "output/final_short.mp4"


def main() -> int:
    if not (os.path.exists(PENDING) and os.path.exists(FINAL) and os.path.getsize(FINAL) > 100_000):
        print("[JudgeOnly] nothing pending")
        return 2
    with open(PENDING) as f:
        meta = json.load(f)
    from pipeline.judge import JudgeClient
    print(f"[JudgeOnly] reviewing the kept video: {meta.get('title', '')!r}")
    report = JudgeClient().review_video(FINAL, meta)
    if report.get("unavailable"):
        print("[JudgeOnly] judge still unavailable; keeping the video for the next tick")
        return 3
    os.remove(PENDING)
    with open("output/judge_report.json", "w") as rf:
        json.dump(report, rf, indent=2)
    ok = report.get("status") == "PASSED" and int(report.get("score") or 0) >= 85 and not report.get("failed_segments")
    print(f"[JudgeOnly] Score: {report.get('score')}, Status: {report.get('status')} -> {'PASS' if ok else 'REJECTED'}")
    print(f"[JudgeOnly] Reason: {report.get('reason', '')}")
    if not ok:
        return 1
    try:  # same cosmetic step run_generate does after a pass
        import pipeline.phase8_thumbnail as phase8
        with open("output/script.json") as sf:
            script = json.load(sf)
        phase8.generate_thumbnail(FINAL, script.get("thumbnail_text") or script.get("title") or "",
                                  topic_prompt=script.get("title", ""), channel=script.get("channel", ""),
                                  look=script.get("look"))
    except Exception as e:
        print(f"[JudgeOnly] thumbnail skipped: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
