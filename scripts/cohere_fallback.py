#!/usr/bin/env python3
"""Isolated mlx-audio Cohere runner; called only by the local fallback path."""
import argparse
import math
from pathlib import Path
import re
import wave

MIN_MS = 300
MAX_GAP_MS = 800
MAX_CUE_MS = 8000


def _number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite Cohere timestamp")
    return round(value * 1000)


def _anchors(text, words):
    # Case/whitespace differences are local matching noise, not a reason to
    # discard the entire alignment. Keep offsets into the ORIGINAL transcript.
    positions = [i for i, c in enumerate(text) if not c.isspace()]
    folded = "".join(text[i].lower() for i in positions)
    cursor = 0
    anchors = []
    for word in words:
        token = "".join((word.get("text") or word.get("word", "")).lower().split())
        if not token:
            continue
        pos = folded.find(token, cursor)
        if pos < 0:
            continue
        start, end = _number(word["start"]), _number(word["end"])
        if start < 0 or end < start:
            raise ValueError("invalid Cohere word timestamp")
        anchors.append((positions[pos], positions[pos + len(token) - 1] + 1, start, end))
        cursor = pos + len(token)
    return anchors


def _segment_cues(segment, audio_end):
    text = segment.get("text", "").strip()
    if not text:
        return []
    low, high = _number(segment["start"]), _number(segment["end"])
    if audio_end is not None:
        high = min(high, audio_end)
    if low < 0 or high <= low:
        raise ValueError("invalid Cohere segment bounds")
    anchors = _anchors(text, segment.get("words") or [])
    if not anchors:
        # Short timestamped segments can be used as-is; a failed alignment must
        # not silently produce a 34-second subtitle.
        if high - low > MAX_CUE_MS:
            raise ValueError("Cohere long segment has no usable word alignment")
        return [[low, high, text, low, high]]
    if any(start < low - 100 or end > high + 100 for _, _, start, end in anchors):
        raise ValueError("Cohere word outside segment/audio bounds")

    # Split ORIGINAL text at punctuation, including punctuation adjacent to
    # missing aligned words (e.g. 哦。舉). Missing characters remain in slices.
    boundaries = {0, len(text)}
    boundaries.update(m.end() for m in re.finditer(r"[，,。！？!?；;：:]\s*", text))
    base = 0
    first_time = anchors[0][2]
    for left, right, start, end in anchors:
        if any(base < b <= left for b in boundaries):
            base = max(b for b in boundaries if b <= left)
            first_time = start
        if left > base and (left - base >= 36 or start - first_time >= 6000):
            boundaries.add(left)
            base, first_time = left, start
    boundaries = sorted(boundaries)
    pieces = []
    leading = ""
    for left, right in zip(boundaries, boundaries[1:]):
        chunk = text[left:right]
        matching = [a for a in anchors if a[0] < right and a[1] > left]
        if not matching:
            # An unaligned phrase has no invented timeline: attach its exact
            # text to the neighboring phrase. Never discard missing words.
            if pieces:
                pieces[-1][2] += chunk
            else:
                leading += chunk
            continue
        start = max(low, min(a[2] for a in matching))
        end = min(high, max(a[3] for a in matching))
        pieces.append([start, end, leading + chunk, low, high])
        leading = ""
    return pieces


def sentence_cues(segments, audio_duration=None):
    """Retain every transcript character or reject unusable timing explicitly.

    Merge short neighboring phrases only across <=800ms gaps and within eight
    seconds. Otherwise extend by at most 300ms, inside segment/audio bounds and
    without overlapping another cue. An impossible alignment raises ValueError
    so the caller can retry with Whisper instead of silently losing text.
    """
    audio_end = _number(audio_duration) if audio_duration is not None else None
    cues = [cue for segment in segments for cue in _segment_cues(segment, audio_end)]
    # Preserve transcript order; silently sorting misaligned words/segments can
    # reorder spoken content. Clamp overlap, then resolve short cues losslessly.
    i = 0
    while i < len(cues):
        cue = cues[i]
        previous = cues[i - 1] if i else None
        following = cues[i + 1] if i + 1 < len(cues) else None
        start = max(cue[0], previous[1] if previous else cue[3])
        if cue[1] - start >= MIN_MS:
            cue[0] = start
            if cue[1] - cue[0] > MAX_CUE_MS:
                raise ValueError("Cohere cue exceeds reasonable duration")
            i += 1
            continue
        # Short/overlapped text may merge, but never stretch across long silence.
        if previous and cue[0] - previous[1] <= MAX_GAP_MS and max(previous[1], cue[1]) - previous[0] <= MAX_CUE_MS:
            previous[1] = max(previous[1], cue[1])
            previous[2] += cue[2]
            del cues[i]
            continue
        if following and following[0] - cue[1] <= MAX_GAP_MS and max(cue[1], following[1]) - cue[0] <= MAX_CUE_MS:
            following[0] = min(cue[0], following[0])
            following[1] = max(cue[1], following[1])
            following[2] = cue[2] + following[2]
            following[3] = min(cue[3], following[3])
            del cues[i]
            continue
        # A single very short word can borrow <=300ms of its immediate context.
        end_limit = min(cue[4], following[0] if following else cue[4])
        new_end = min(end_limit, max(cue[1], start + MIN_MS))
        new_start = max(cue[3], previous[1] if previous else cue[3], min(start, new_end - MIN_MS))
        if new_end - new_start < MIN_MS or start - new_start > MIN_MS or new_end - cue[1] > MIN_MS:
            raise ValueError("Cohere short cue cannot retain text within timing bounds")
        cue[0], cue[1] = new_start, new_end
        i += 1
    if any(a[1] > b[0] for a, b in zip(cues, cues[1:])):
        raise ValueError("Cohere cue overlap remains")
    if "".join(c[2] for c in cues) != "".join(s.get("text", "").strip() for s in segments):
        raise ValueError("Cohere transcript content changed during grouping")
    return [(start, end, text) for start, end, text, _, _ in cues]


def timestamp(ms):
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("audio")
    parser.add_argument("output")
    args = parser.parse_args()
    model = Path(args.model)
    if not model.is_dir() or not (model / "config.json").is_file() or not any(model.glob("*.safetensors")):
        parser.error("Cohere model directory must contain config.json and safetensors weights")
    from mlx_audio.stt import load

    result = load(str(model)).generate(args.audio, language="zh", transcript_mode="verbatim", word_timestamps=True)
    with wave.open(args.audio) as audio:
        duration = audio.getnframes() / audio.getframerate()
    cues = sentence_cues(result.segments, duration)
    if result.text.strip() and not cues:
        raise ValueError("Cohere returned text without usable timestamps")
    Path(args.output).write_text("\n\n".join(
        f"{i}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
        for i, (start, end, text) in enumerate(cues, 1)
    ) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
