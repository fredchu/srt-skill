"""Exercise main's repair loop with index-shifting replacements."""

import importlib.util
import sys
from pathlib import Path

import pytest


FIXER = Path(__file__).resolve().parents[1] / "srt_correct" / "srt_hallucination_fix.py"


@pytest.mark.parametrize("cap", [None, 1])
def test_main_repairs_multiple_anomalies_without_stale_indices(tmp_path, monkeypatch, cap):
    spec = importlib.util.spec_from_file_location("hallucination_fix_multi", FIXER)
    fixer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixer)
    monkeypatch.delenv("SRT_MAX_ANOMALIES", raising=False)
    if cap is not None:
        monkeypatch.setenv("SRT_MAX_ANOMALIES", str(cap))

    source = tmp_path / "original.srt"
    media = tmp_path / "media.wav"
    output = tmp_path / "fixed.srt"
    clean = tmp_path / "clean.srt"
    media.touch()
    original = [
        {"start_ms": start, "end_ms": start + 2000, "text": text}
        for start, text in [
            (12000, "回" * 30),
            (14000, "這是正常字幕"),
            (18000, "中間的正常內容"),
            (24000, "回" * 30),
            (26000, "後面的正常字幕"),
            (30000, "最後一條正常內容"),
        ]
    ]
    fixer.write_srt(original, source)
    fixer.write_srt([
        {"start_ms": 10000, "end_ms": 10800, "text": "重新辨識的前半句"},
        {"start_ms": 11000, "end_ms": 12000, "text": "重新辨識的後半句"},
    ], clean)
    anomalies = fixer.find_anomalies(fixer.parse_srt(source))
    assert [a["indices"] for a in anomalies] == [[0], [3]]
    assert [a["type"] for a in anomalies] == ["repetition", "repetition"]

    extracted_starts = []

    def extract(media_path, anomaly, buf_s, output_path):
        extracted_starts.append(anomaly["start_ms"])
        return True

    monkeypatch.setattr(fixer, "_extract_with_buffer", extract)
    monkeypatch.setattr(fixer, "run_asr", lambda *args, **kwargs: str(clean))
    monkeypatch.setattr(fixer, "_cleanup", lambda *args: None)
    monkeypatch.setattr(sys, "argv", [str(FIXER), str(source), str(media),
                                      "--output", str(output)])
    try:
        fixer.main()
    except SystemExit as exc:
        assert exc.code in (None, 0)

    result = fixer.parse_srt(output)
    starts = [e["start_ms"] for e in result]
    assert starts == sorted(starts)
    repaired_starts = [12000, 24000] if cap is None else [12000]
    assert extracted_starts == list(reversed(repaired_starts))
    for start in repaired_starts:
        assert [(e["start_ms"], e["text"]) for e in result
                if start <= e["start_ms"] < start + 2000] == [
                    (start, "重新辨識的前半句"),
                    (start + 1000, "重新辨識的後半句"),
                ]
    assert len(result) == len(original) - len(repaired_starts) + 2 * len(repaired_starts)
    for entry in original:
        if "回回回" not in entry["text"]:
            assert any(all(repaired[key] == value for key, value in entry.items())
                       for repaired in result)
    if cap is None:
        assert all("回回回" not in e["text"] for e in result)
    else:
        assert [(e["start_ms"], e["text"]) for e in result
                if "回回回" in e["text"]] == [(24000, "回" * 30)]
