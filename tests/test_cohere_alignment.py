"""Regression for lossless grouping and isolated local conversion lifecycle."""
import importlib.util
from pathlib import Path
import subprocess

import pytest

from tests.test_cohere_fallback import setup_local, run_local

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cohere_alignment", ROOT / "scripts/cohere_fallback.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def word(text, start, end):
    return {"text": text, "start": start, "end": end}


def segment(text, words, end=4, start=0):
    return {"text": text, "words": words, "start": start, "end": end}


def assert_valid(cues, text):
    assert "".join(c[2] for c in cues) == text
    assert all(e - s >= 300 for s, e, _ in cues)
    assert all(a[1] <= b[0] for a, b in zip(cues, cues[1:]))
    assert all(e - s <= 8000 for s, e, _ in cues)


def test_single_word_extremely_short_speech_uses_immediate_context():
    cues = helper.sentence_cues([segment("好", [word("好", 1, 1.16)], end=2)], 2)
    assert_valid(cues, "好")
    assert cues == [(1000, 1300, "好")]


def test_audio_too_short_explicitly_rejects_instead_of_dropping_text():
    with pytest.raises(ValueError, match="short cue"):
        helper.sentence_cues([segment("好", [word("好", 0, .16)], end=.16)], .16)


def test_short_word_after_twenty_seconds_silence_does_not_extend_previous():
    cues = helper.sentence_cues([
        segment("前句。", [word("前句", 1, 3)], end=3),
        segment("好", [word("好", 23, 23.2)], start=23, end=23.4),
    ], 24)
    assert_valid(cues, "前句。好")
    assert cues[0][1] == 3000
    assert cues[1][0] >= 23000
    assert cues[1][1] <= 23400


def test_missing_characters_and_punctuation_are_preserved_at_sentence_boundary():
    text = "一直頂在黑色區域,拖拖拖拖拖拖拖哦。舉例來說,碰到跌不穩,擺檔。"
    cues = helper.sentence_cues([segment(text, [
        word("一直", 0, .5), word("在", .8, 1), word("色區域", 1.2, 2),
        word("哦", 3, 3.5), word("例來說", 4, 5), word("到", 5.5, 6),
    ], end=7)])
    assert_valid(cues, text)
    assert any(c[2].endswith("哦。") for c in cues)
    assert any(c[2].startswith("舉例") for c in cues)


def test_case_and_whitespace_mismatch_does_not_degrade_long_segment():
    text = "開頭,one million,後面繼續。"
    cues = helper.sentence_cues([segment(text, [
        word("開頭", 0, 1), word("One", 2, 2.5), word(" million ", 2.5, 3),
        word("後面繼續", 4, 5),
    ], end=34)])
    assert_valid(cues, text)
    assert len(cues) == 3
    assert cues[-1][1] == 5000


def test_local_unmatched_word_does_not_discard_other_anchors():
    text = "第一句。第二句。"
    cues = helper.sentence_cues([segment(text, [
        word("第一句", 0, 1), word("unmatched", 2, 3), word("第二句", 4, 5),
    ], end=34)])
    assert_valid(cues, text)
    assert len(cues) == 2


def test_unusable_alignment_on_long_segment_explicitly_rejects():
    with pytest.raises(ValueError, match="no usable word alignment"):
        helper.sentence_cues([segment("一整段", [word("no match", 0, 1)], end=34)])


def test_nonmonotonic_word_end_never_shortens_cue():
    cues = helper.sentence_cues([segment("甲乙。", [word("甲", 0, 2), word("乙", .8, 1)], end=3)])
    assert_valid(cues, "甲乙。")
    assert cues[0][1] == 2000


def test_nonfinite_timestamp_explicitly_rejects():
    with pytest.raises(ValueError, match="non-finite"):
        helper.sentence_cues([segment("甲", [word("甲", float("nan"), 1)])])


@pytest.mark.parametrize("failure", ["missing", "preflight", "conversion"])
def test_local_opencc_failure_never_patches_and_cleans_intermediates(tmp_path, monkeypatch, failure):
    srt, media = setup_local(tmp_path, monkeypatch)
    original = srt.read_bytes()
    if failure == "missing":
        # Keep other executables available while command -v opencc genuinely fails.
        tools = tmp_path / "tools"
        tools.mkdir()
        import shutil
        for name in ["bash", "dirname", "rm"]:
            (tools / name).symlink_to(shutil.which(name))
        monkeypatch.setenv("PATH", str(tools))
    else:
        opencc = tmp_path / "bin/opencc"
        opencc.write_text("#!/bin/bash\n" + (
            "exit 9\n" if failure == "preflight" else
            "if [ \"$1\" = -c ]; then exit 0; fi\n"
            "printf partial > \"$4\"\nexit 9\n"
        ))
        opencc.chmod(0o755)
    result = run_local(srt, media)
    assert result.returncode != 0
    assert srt.read_bytes() == original
    assert not any((tmp_path / n).exists() for n in ["_fix_segment.wav", "_fix_segment.srt", "_fix_segment.srt.tw"])
    if failure != "conversion":
        assert not (tmp_path / "trace").exists(), "No model should run before OpenCC preflight"
    else:
        assert (tmp_path / "trace").read_text() == "cohere"


def test_short_unusable_timestamps_trigger_whisper_recovery(tmp_path, monkeypatch):
    srt, media = setup_local(tmp_path, monkeypatch)
    package = tmp_path / "mlx_audio/stt.py"
    package.write_text(
        "from types import SimpleNamespace\n"
        "def load(model):\n"
        "    return SimpleNamespace(generate=lambda *a, **k: SimpleNamespace("
        "text='好', segments=[{'text':'好','start':0,'end':0.16,"
        "'words':[{'text':'好','start':0,'end':0.16}]}]))\n"
    )
    result = run_local(srt, media)
    assert result.returncode == 0, result.stderr
    assert "自動退回" in result.stderr
    assert (tmp_path / "trace").read_text() == "whisper"
    assert "軟體修復" in srt.read_text()
