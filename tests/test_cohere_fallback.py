"""Local fallback integration with isolated fake mlx-audio; no GPU required."""
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/cohere_fallback.py"
SCRIPT = ROOT / "scripts/hallucination_fallback.sh"
spec = importlib.util.spec_from_file_location("cohere_fallback", HELPER)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def segments(text="这个软件很好。这里继续说明。"):
    # Real Cohere shape: Chinese word/character alignment much shorter than 300ms.
    words = [{"text": c, "start": i * .20, "end": (i + 1) * .20}
             for i, c in enumerate(text) if c not in "。"]
    return [{"text": text, "start": 0, "end": len(text) * .20, "words": words}]


def test_groups_short_chinese_words_into_sentences():
    cues = helper.sentence_cues(segments())
    assert len(cues) == 2
    assert "".join(c[2] for c in cues) == "这个软件很好。这里继续说明。"
    assert all(end - start >= 300 for start, end, _ in cues)
    assert all(a[1] <= b[0] for a, b in zip(cues, cues[1:]))


def test_unaligned_segments_and_overlaps_are_monotonic():
    cues = helper.sentence_cues([
        {"start": 0, "end": 2, "text": "一整句。"},
        {"start": 1, "end": 3, "text": "下一句。"},
        {"start": 2, "end": 2.1, "text": "短"},
    ])
    assert cues == [(0, 2000, "一整句。"), (2000, 3000, "下一句。短")]
    assert helper.sentence_cues([]) == []


def setup_local(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("opencc"):
        pytest.skip("ffmpeg and OpenCC CLI required")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    whisper = bin_dir / "mlx_whisper"
    whisper.write_text(
        "#!/bin/bash\nprintf whisper >> \"$TRACE\"\n"
        "while [ $# -gt 0 ]; do\n"
        "case \"$1\" in --output-dir) out=\"$2\"; shift 2;; *) shift;; esac\ndone\n"
        "printf '1\\n00:00:00,000 --> 00:00:02,000\\n软件修复\\n' > \"$out/_fix_segment.srt\"\n"
    )
    whisper.chmod(0o755)
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.json").write_text("{}")
    (model / "weights.safetensors").touch()
    package = tmp_path / "mlx_audio"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "stt.py").write_text(
        "import os\nfrom types import SimpleNamespace\n"
        "def load(model):\n"
        "    with open(os.environ['TRACE'], 'a') as f: f.write('cohere')\n"
        "    if os.environ.get('BROKEN'): raise ImportError('incompatible mlx-audio')\n"
        "    return SimpleNamespace(generate=lambda *a, **k: SimpleNamespace("
        f"text='这个软件很好。这里继续说明。', segments={segments()!r}))\n"
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("TRACE", str(tmp_path / "trace"))
    monkeypatch.setenv("SRT_ASR_ENGINE", "mlx")
    monkeypatch.setenv("SRT_COHERE_PYTHON", sys.executable)
    monkeypatch.setenv("SRT_COHERE_MODEL", str(model))
    srt = tmp_path / "final.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n哈哈哈哈哈哈哈哈哈哈哈哈\n\n2\n00:00:03,000 --> 00:00:04,000\n正常句\n")
    media = tmp_path / "clip.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "4", str(media)], check=True)
    return srt, media


def run_local(srt, media):
    return subprocess.run(["bash", str(SCRIPT), str(srt), str(media), "00:00:00", "00:00:03"], capture_output=True, text=True)


def test_available_cohere_traditional_and_monotonic(tmp_path, monkeypatch):
    srt, media = setup_local(tmp_path, monkeypatch)
    result = run_local(srt, media)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "trace").read_text() == "cohere"
    output = srt.read_text()
    assert "這個軟體很好。" in output
    assert "這裡繼續說明。" in output
    assert "哈哈" not in output
    times = re.findall(r"(\d\d:\d\d:\d\d,\d{3}) --> (\d\d:\d\d:\d\d,\d{3})", output)
    assert len(times) == 3
    assert all(a[1] <= b[0] for a, b in zip(times, times[1:]))


@pytest.mark.parametrize("unavailable", ["unset", "bad_python", "bad_model", "missing_weights", "import_error"])
def test_unavailable_cohere_automatically_uses_whisper(tmp_path, monkeypatch, unavailable):
    srt, media = setup_local(tmp_path, monkeypatch)
    if unavailable == "unset":
        monkeypatch.delenv("SRT_COHERE_PYTHON")
    elif unavailable == "bad_python":
        monkeypatch.setenv("SRT_COHERE_PYTHON", str(tmp_path / "missing-python"))
    elif unavailable == "bad_model":
        monkeypatch.setenv("SRT_COHERE_MODEL", str(tmp_path / "missing-model"))
    elif unavailable == "missing_weights":
        (tmp_path / "model/weights.safetensors").unlink()
    else:
        monkeypatch.setenv("BROKEN", "1")
    result = run_local(srt, media)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "trace").read_text().endswith("whisper")
    assert "自動退回 mlx Whisper large-v3" in result.stderr
    assert "軟體修復" in srt.read_text()
