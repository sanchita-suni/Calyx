"""
Summarise backend/logs/latency.jsonl into docs/latency.json and docs/latency.md.

    python tools/latency_report.py [--log backend/logs/latency.jsonl]

Each voice turn in the log carries monotonic timestamps (seconds) for:
  speech_end            end of the user's speech (from Deepgram's word timing,
                        mapped to when that audio reached the server)
  transcript_final      Deepgram's final transcript arrived
  llm_first_token       first token from Groq
  first_sentence_to_tts first complete sentence sent to Murf
  tts_first_byte        first audio byte back from Murf
  first_audio_sent      first audio chunk sent to the browser
  playback_started      browser reported that playback started

The first turn of each session (cold start) is left out of the main table and
reported on its own.
"""

import argparse
import datetime
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STAGES = [
    ("speech_end", "transcript_final", "End of speech -> final transcript (Deepgram, incl. endpointing)"),
    ("transcript_final", "llm_first_token", "Final transcript -> first LLM token (Groq)"),
    ("llm_first_token", "first_sentence_to_tts", "First LLM token -> first sentence sent to Murf"),
    ("first_sentence_to_tts", "tts_first_byte", "Sentence sent -> first audio byte (Murf Falcon)"),
    ("tts_first_byte", "first_audio_sent", "First audio byte -> first chunk sent to browser"),
    ("first_audio_sent", "playback_started", "Chunk sent -> playback started (browser)"),
    ("speech_end", "playback_started", "**End of speech -> playback started (total)**"),
]

RELAY_STAGES = [
    ("triggered", "sms_sent", "Trigger (silence, SOS or AI) -> first SMS sent"),
    ("sms_sent", "call_placed", "SMS sent -> call placed"),
    ("call_placed", "call_answered", "Call placed -> call answered (media stream starts)"),
    ("call_answered", "first_ai_audio_sent", "Call answered -> first AI audio sent to Twilio"),
    ("triggered", "first_ai_audio_sent", "**Trigger -> first AI audio sent (total)**"),
    ("silence_detected", "first_ai_audio_sent", "Silence detected -> first AI audio sent (silence-triggered calls only)"),
]


def percentile(values, p):
    """Linear interpolation between closest ranks (same as numpy's default)."""
    v = sorted(values)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def stage_stats(records, stages):
    out = []
    for a, b, label in stages:
        ms = [(r["t"][b] - r["t"][a]) * 1000 for r in records
              if r["t"].get(a) is not None and r["t"].get(b) is not None]
        out.append({
            "from": a, "to": b, "label": label, "n": len(ms),
            "p50_ms": round(percentile(ms, 50)) if ms else None,
            "p90_ms": round(percentile(ms, 90)) if ms else None,
        })
    return out


def table(rows):
    lines = ["| Stage | n | p50 | p90 |", "|---|---:|---:|---:|"]
    for r in rows:
        fmt = lambda x: "n/a" if x is None else f"{x} ms"  # noqa: E731
        lines.append(f"| {r['label']} | {r['n']} | {fmt(r['p50_ms'])} | {fmt(r['p90_ms'])} |")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=os.path.join(ROOT, "backend", "logs", "latency.jsonl"))
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "docs"))
    args = ap.parse_args(argv)

    turns, relays = [], []
    with open(args.log, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            (relays if rec.get("kind") == "relay" else turns).append(rec)

    warm = [t for t in turns if not t.get("first_in_session")]
    cold = [t for t in turns if t.get("first_in_session")]
    complete = [t for t in warm if t["t"].get("speech_end") and t["t"].get("playback_started")]

    cold_totals = [round((t["t"]["playback_started"] - t["t"]["speech_end"]) * 1000)
                   for t in cold if t["t"].get("speech_end") and t["t"].get("playback_started")]
    endpointing = sorted({t.get("endpointing_ms") for t in turns if t.get("endpointing_ms") is not None})

    report = {
        "generated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "source": os.path.basename(args.log),
        "sessions": len({t["session"] for t in turns}),
        "voice_turns_total": len(turns),
        "warm_turns": len(warm),
        "warm_turns_complete": len(complete),
        "deepgram_endpointing_ms": endpointing,
        "models": sorted({t.get("model") for t in turns if t.get("model")}),
        "stages_warm": stage_stats(warm, STAGES),
        "cold_start_turns": {"n": len(cold), "end_of_speech_to_playback_ms": cold_totals},
        "guardian_relay": {"n": len(relays), "reasons": sorted({r.get("reason", "?") for r in relays}),
                           "stages": stage_stats(relays, RELAY_STAGES)},
    }

    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "latency.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)

    md = [
        "# Voice latency",
        "",
        f"Generated by `tools/latency_report.py` from `{report['source']}` on {report['generated_utc']}.",
        f"{report['sessions']} session(s), {report['voice_turns_total']} voice turns; "
        f"{report['warm_turns']} warm turns (first turn of each session excluded), "
        f"{report['warm_turns_complete']} with every timestamp. "
        f"Deepgram endpointing: {', '.join(str(e) + ' ms' for e in endpointing) or 'n/a'}. "
        f"Model: {', '.join(report['models']) or 'n/a'}.",
        "",
        table(report["stages_warm"]),
        "",
        f"Cold start (first turn of a session), end of speech to playback: "
        f"{', '.join(f'{x} ms' for x in cold_totals) or 'n/a'}.",
        "",
    ]
    if relays:
        md += ["## Guardian Relay", "", table(report["guardian_relay"]["stages"]), ""]
    else:
        md += ["Guardian Relay: no phone call happened during the measured sessions.", ""]
    with open(os.path.join(args.out_dir, "latency.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    print("\n".join(md))
    return report


if __name__ == "__main__":
    main()
