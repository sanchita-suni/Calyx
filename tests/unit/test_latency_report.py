import importlib.util
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("latency_report", os.path.join(ROOT, "tools", "latency_report.py"))
latency_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(latency_report)

STAGES = ["speech_end", "transcript_final", "llm_first_token", "first_sentence_to_tts",
          "tts_first_byte", "first_audio_sent", "playback_started"]


def turn(session, n, total_ms):
    # Spread total_ms evenly over the six gaps.
    step = total_ms / 6 / 1000
    return {"kind": "turn", "session": session, "turn": n, "first_in_session": n == 1,
            "endpointing_ms": 300, "model": "m", "t": {s: 10 + i * step for i, s in enumerate(STAGES)}}


def test_percentiles_exclude_cold_start(tmp_path):
    log = tmp_path / "latency.jsonl"
    rows = [turn("a", 1, 6000)] + [turn("a", i, ms) for i, ms in enumerate([600, 1200, 1800, 2400, 3000], 2)]
    log.write_text("\n".join(json.dumps(r) for r in rows))
    report = latency_report.main(["--log", str(log), "--out-dir", str(tmp_path / "out")])

    total = report["stages_warm"][-1]
    assert total["n"] == 5 and total["p50_ms"] == 1800 and total["p90_ms"] == 2760
    assert report["cold_start_turns"]["end_of_speech_to_playback_ms"] == [6000]
    assert report["deepgram_endpointing_ms"] == [300]
    assert (tmp_path / "out" / "latency.md").read_text().startswith("# Voice latency")


def test_percentile_interpolates():
    assert latency_report.percentile([1, 2, 3, 4], 50) == 2.5
    assert latency_report.percentile([], 50) is None
