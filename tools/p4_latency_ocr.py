import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    return text.replace("：", ":").replace("﹕", ":").replace("·", ".").replace("．", ".")


def recognize(image, region, root, label, white_text=False):
    left = max(0, int(round(region["x"])) - 3)
    top = max(0, int(round(region["y"])) - 3)
    right = min(image.width, int(round(region["x"] + region["width"])) + 3)
    bottom = min(image.height, int(round(region["y"] + region["height"])) + 3)
    crop = image.crop((left, top, right, bottom))
    crop = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
    variants = [ImageOps.autocontrast(ImageOps.grayscale(crop))]
    if white_text:
        array = np.asarray(crop.convert("RGB"))
        low = array.min(axis=2)
        high = array.max(axis=2)
        mask = (low > 145) & ((high - low) < 55)
        binary = np.full(low.shape, 255, dtype=np.uint8)
        binary[mask] = 0
        variants.append(Image.fromarray(binary))
    script = root / "windows_ocr.ps1"
    readings = []
    for index, variant in enumerate(variants):
        with tempfile.NamedTemporaryFile(prefix=f"p4-{label}-{index}-", suffix=".png", dir=root, delete=False) as handle:
            temporary = Path(handle.name)
        variant.save(temporary)
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-ImagePath", str(temporary)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or f"OCR exit {result.returncode}")
            readings.append(normalize(result.stdout))
        finally:
            temporary.unlink(missing_ok=True)
    return readings


def parse_clock(text, pattern):
    match = re.search(pattern, text)
    if not match:
        return None
    return [int(value) for value in match.groups()]


def crop_region(image, region):
    left = max(0, int(round(region["x"])))
    top = max(0, int(round(region["y"])))
    right = min(image.width, int(round(region["x"] + region["width"])))
    bottom = min(image.height, int(round(region["y"] + region["height"])))
    return np.asarray(image.crop((left, top, right, bottom)).convert("RGB"))


def normalized_glyph(mask):
    rows, columns = np.where(mask)
    if len(rows) < 4:
        return None
    glyph = mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    height, width = glyph.shape
    scaled_width = max(1, round(width * 44 / height))
    resized = Image.fromarray((glyph * 255).astype(np.uint8)).resize((scaled_width, 44), Image.Resampling.NEAREST)
    resized = resized.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
    canvas = Image.new("L", (64, 48), 0)
    canvas.paste(resized, ((64 - scaled_width) // 2, 2))
    return np.asarray(canvas) > 127


def scaled_glyph(mask, factor):
    rows, columns = np.where(mask)
    glyph = mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    height, width = glyph.shape
    resized = Image.fromarray((glyph * 255).astype(np.uint8)).resize((max(1, round(width * factor)), height), Image.Resampling.NEAREST)
    canvas = Image.new("L", (64, 48), 0)
    canvas.paste(resized, ((64 - resized.width) // 2, 2))
    return np.asarray(canvas) > 127


FFMPEG_PATH = "G:/ComfyUI-aki(1)/ComfyUI-aki-v3.2/ComfyUI-aki-v3.2/python/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe"
_FFMPEG_TEMPLATES = {}


def ffmpeg_templates(font_size):
    if font_size in _FFMPEG_TEMPLATES:
        return _FFMPEG_TEMPLATES[font_size]
    chars = "0123456789:.-"
    text = " ".join(chars).replace(":", "\\:")
    with tempfile.TemporaryDirectory(prefix="p4-font-", dir=Path(__file__).resolve().parent) as directory:
        output = Path(directory) / "glyphs.png"
        subprocess.run([
            FFMPEG_PATH, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=1200x120",
            "-vf", f"drawtext=font='Arial':text='{text}':fontsize={font_size}:fontcolor=white:x=20:y=20", "-frames:v", "1", str(output),
        ], check=True, capture_output=True, timeout=30)
        array = np.asarray(Image.open(output).convert("RGB"))
    mask = (array.min(axis=2) > 135) & ((array.max(axis=2) - array.min(axis=2)) < 65)
    occupied = np.flatnonzero(mask.sum(axis=0) > 1)
    splits = np.split(occupied, np.flatnonzero(np.diff(occupied) > 1) + 1)
    templates = {}
    for char, columns in zip(chars, splits):
        part = mask[:, columns[0]:columns[-1] + 1]
        rows = np.flatnonzero(part.sum(axis=1) > 0)
        template = normalized_glyph(part[rows[0]:rows[-1] + 1])
        templates[char] = [template, scaled_glyph(template, 0.85), scaled_glyph(template, 1.15)]
    _FFMPEG_TEMPLATES[font_size] = templates
    return templates


def glyph_clock(image, region, font_size, bold=False, prefix_length=0, pattern="00:00:00.000"):
    array = crop_region(image, region)
    low = array.min(axis=2)
    high = array.max(axis=2)
    mask = (low > 135) & ((high - low) < 65)
    occupied = np.flatnonzero(mask.sum(axis=0) > 1)
    if not len(occupied):
        return None
    splits = np.split(occupied, np.flatnonzero(np.diff(occupied) > 1) + 1)
    glyphs = []
    dimensions = []
    for columns in splits:
        if len(columns) < 2:
            continue
        part = mask[:, columns[0]:columns[-1] + 1]
        rows = np.flatnonzero(part.sum(axis=1) > 0)
        if not len(rows) or rows[-1] - rows[0] < 1:
            continue
        normalized = normalized_glyph(part[rows[0]:rows[-1] + 1])
        if normalized is not None:
            glyphs.append(normalized)
            dimensions.append((len(columns), rows[-1] - rows[0] + 1))
    if len(glyphs) <= prefix_length:
        return None
    if not bold:
        templates = ffmpeg_templates(font_size)
    else:
        font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", font_size)
        templates = {}
        for char in "0123456789:.":
            canvas = Image.new("L", (font_size * 2, font_size * 2), 0)
            ImageDraw.Draw(canvas).text((4, 0), char, fill=255, font=font)
            template = normalized_glyph(np.asarray(canvas) > 127)
            if template is not None:
                templates[char] = [template, scaled_glyph(template, 0.85), scaled_glyph(template, 1.15)]
    result = []
    scores = []
    rankings = []
    for position, glyph in enumerate(glyphs[prefix_length:]):
        ranked = sorted(((char, min(float(np.mean(glyph != variant)) for variant in variants)) for char, variants in templates.items()), key=lambda item: item[1])
        if len(glyphs) - prefix_length == len(pattern):
            allowed = "0123456789" if pattern[position] == "0" else pattern[position]
            ranked = [item for item in ranked if item[0] in allowed]
        char, score = ranked[0]
        result.append(char)
        scores.append(round(score, 4))
        rankings.append([(char, round(value, 4)) for char, value in ranked[:4]])
    text = "".join(result)
    expected = "".join(r"\d" if char == "0" else re.escape(char) for char in pattern)
    return {"text": text, "scores": scores, "rankings": rankings, "valid": bool(re.fullmatch(expected, text))}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("metadata")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    metadata = json.loads(args.metadata)
    image = Image.open(args.image).convert("RGB")
    source_readings = recognize(image, metadata["source"], root, "source", white_text=True)
    reference_readings = recognize(image, metadata["reference"], root, "reference", white_text=True)
    source_text = "\n".join(source_readings)
    reference_text = "\n".join(reference_readings)
    source_template = glyph_clock(image, metadata["sourcePts"], 42)
    time_template = glyph_clock(image, metadata["sourceTime"], 42, pattern="00:00:00")
    source_text += "\nTEMPLATE " + (source_template["text"] if source_template else "unrecognized")
    if not source_template or not source_template["valid"] or not time_template or not time_template["valid"]:
        print(json.dumps({"ok": False, "sourceText": source_text, "referenceText": reference_text, "sourceTemplate": source_template, "timeTemplate": time_template, "error": "source clock template not recognized"}, ensure_ascii=False))
        return 2

    date_time = None
    time_match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})", time_template["text"])
    if time_match:
        date_time = [int(value) for value in time_match.groups()]
    if not date_time:
        print(json.dumps({"ok": False, "sourceText": source_text, "referenceText": reference_text, "error": "source clock template not recognized"}, ensure_ascii=False))
        return 2

    ready_value = re.sub(r"(\.\d{6})\d+", r"\1", metadata["readyTime"].replace("Z", "+00:00"))
    ready = dt.datetime.fromisoformat(ready_value)
    reference_at = float(metadata["referenceAt"])
    reference_date = dt.datetime.fromtimestamp(reference_at / 1000, ready.tzinfo)
    reference_match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})\.(\d{3})", normalize(metadata["referenceClockText"]))
    if not reference_match:
        print(json.dumps({"ok": False, "sourceText": source_text, "referenceText": reference_text, "error": "reference DOM clock not recognized"}, ensure_ascii=False))
        return 2
    reference_clock = [int(value) for value in reference_match.groups()]
    reference_display = reference_date.replace(hour=reference_clock[0], minute=reference_clock[1], second=reference_clock[2], microsecond=reference_clock[3] * 1000).timestamp() * 1000
    recognized_reference_ms = max(reference_at, reference_display)
    hour, minute, second = date_time
    source_second = reference_date.replace(hour=hour, minute=minute, second=second, microsecond=0)
    if (source_second - reference_date).total_seconds() > 43200:
        source_second -= dt.timedelta(days=1)
    elif (reference_date - source_second).total_seconds() > 43200:
        source_second += dt.timedelta(days=1)
    source_at = source_second.timestamp() * 1000
    latency_ms = round(recognized_reference_ms - source_at)
    if latency_ms < 0:
        print(json.dumps({"ok": False, "sourceText": source_text, "referenceText": reference_text, "error": "reference clock precedes source wall-clock second"}, ensure_ascii=False))
        return 2
    result = {
        "ok": True,
        "sourceText": source_text,
        "referenceText": reference_text,
        "sourceAt": source_at,
        "referenceAt": reference_at,
        "recognizedReferenceAt": recognized_reference_ms,
        "latencyMs": latency_ms,
        "latencyLowerBoundMs": max(0, latency_ms - 1000),
        "latencyUpperBoundMs": latency_ms,
        "sourceTemplate": source_template,
        "timeTemplate": time_template,
        "method": "Arial glyph-template recognition reads the burned-in source wall-clock second/PTS from the viewport screenshot. The browser-generated REF time is read directly from the DOM after capture, together with the host post-capture timestamp. The later REF value minus the source wall-clock second is a conservative latency upper bound because the source has only whole-second precision; Windows OCR text is supplemental.",
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
