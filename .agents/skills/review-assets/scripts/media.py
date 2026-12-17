"""Local media inventory. Only format-checked raster or self-contained video gets a preview."""
import json
import math
from pathlib import PurePosixPath
import re
import shutil
import struct
import subprocess

from core import MIB, digest, fields, identifier, read_file, relative, require, string

MEDIA = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
         ".mp4": "video", ".mov": "video", ".webm": "video"}
ROLES = {"before", "after", "design", "reference", "demo"}


def png_size(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and len(data) >= 33:
        return struct.unpack_from(">II", data, 16)
    return None


def jpeg_size(data):
    if not data.startswith(b"\xff\xd8"):
        return None
    index = 2
    while index + 4 < len(data) and data[index] == 255:
        tag = data[index+1]
        index += 2
        if tag == 255:
            index -= 1
            continue
        length = int.from_bytes(data[index:index+2], "big")
        if length < 2 or index + length > len(data):
            break
        if tag in {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf} and length >= 8:
            h, w = struct.unpack_from(">HH", data, index+3)
            return w, h
        index += length
    return None


def webp_size(data):
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    kind = data[12:16]
    if kind == b"VP8X":
        return tuple(1 + int.from_bytes(data[i:i+3], "little") for i in (24, 27))
    if kind == b"VP8L" and data[20] == 0x2f:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3fff) + 1, ((bits >> 14) & 0x3fff) + 1
    if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        return tuple(x & 0x3fff for x in struct.unpack_from("<HH", data, 26))
    return None


def atoms(data, start=0, end=None):
    end = len(data) if end is None else end
    while start < end:
        if end-start < 8:
            raise ValueError("Truncated video box")
        size, kind = struct.unpack_from(">I4s", data, start)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, start+8)[0]
            header = 16
        elif size == 0:
            size = end-start
        if size < header or size > end-start:
            raise ValueError("Invalid video box size")
        yield kind, start+header, start+size
        start += size


def iso_video(data):
    """Check data references and read standard MP4/QuickTime container headers."""
    metadata = {}
    moov = mdat = False
    for kind, start, end in atoms(data):
        if kind == b"mdat":
            mdat = True
        if kind != b"moov":
            continue
        moov = True
        for tag, a, b in atoms(data, start, end):
            if tag == b"mvhd" and b-a >= 20:
                version = data[a]
                if version == 0:
                    scale, ticks = struct.unpack_from(">II", data, a+12)
                elif version == 1 and b-a >= 32:
                    scale, ticks = struct.unpack_from(">IQ", data, a+20)
                else:
                    continue
                if scale and ticks and ticks not in (0xffffffff, 0xffffffffffffffff):
                    metadata["duration_seconds"] = ticks / scale
            if tag != b"trak":
                continue
            for track_tag, c, d in atoms(data, a, b):
                if track_tag == b"tkhd" and d-c >= 84:
                    width, height = (v >> 16 for v in struct.unpack_from(">II", data, d-8))
                    if width and height and "width" not in metadata:
                        metadata.update(width=width, height=height)
                if track_tag != b"mdia":
                    continue
                for med_tag, e, f in atoms(data, c, d):
                    if med_tag != b"minf":
                        continue
                    for info_tag, g, h in atoms(data, e, f):
                        if info_tag != b"dinf":
                            continue
                        for data_tag, i, j in atoms(data, g, h):
                            if data_tag != b"dref":
                                continue
                            if j-i < 8:
                                raise ValueError("Truncated video data references")
                            entries = list(atoms(data, i+8, j))
                            if len(entries) != int.from_bytes(data[i+4:i+8], "big"):
                                raise ValueError("Invalid video data reference count")
                            for entry_tag, k, l in entries:
                                if entry_tag != b"url " or l-k != 4 or data[k:l] != b"\0\0\0\1":
                                    raise ValueError("Video uses unsupported or external data references")
    if not (moov and mdat):
        raise ValueError("Missing local video boxes")
    return metadata


def vint(data, offset, keep_marker=False):
    first = data[offset]
    size = 9-first.bit_length()
    if not 1 <= size <= 8 or offset + size > len(data):
        raise ValueError("Invalid WebM header")
    value = int.from_bytes(data[offset:offset+size], "big")
    return (value if keep_marker else value ^ (1 << (7*size))), offset+size


def is_webm(data):
    if not data.startswith(b"\x1a\x45\xdf\xa3"):
        return False
    length, index = vint(data, 4)
    end = index+length
    if end > min(len(data), 4096):
        return False
    while index < end:
        element, index = vint(data, index, True)
        length, index = vint(data, index)
        if index+length > end:
            return False
        if element == 0x4282:
            return data[index:index+length] == b"webm"
        index += length
    return False


def inspect_media(data, ext):
    try:
        if ext in (".png", ".jpg", ".jpeg", ".webp"):
            inspect = {".png": png_size, ".jpg": jpeg_size, ".jpeg": jpeg_size, ".webp": webp_size}[ext]
            size = inspect(data)
            if size and all(0 < n <= 16384 for n in size) and size[0] * size[1] <= 48_000_000:
                return {"safe_preview": True, "basis": "image header", "width": size[0], "height": size[1]}
        elif ext in (".mp4", ".mov"):
            return {"safe_preview": True, "basis": "container header", **iso_video(data)}
        elif ext == ".webm" and is_webm(data):
            return {"safe_preview": True, "basis": "WebM header"}
    except (ValueError, IndexError, struct.error):
        pass
    return {"safe_preview": False, "basis": "unsupported or invalid media header"}


def tool(args, timeout=12):
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=True)
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def ffprobe_metadata(executable, path, ext):
    format_name = "matroska" if ext == ".webm" else "mov"
    raw = tool([executable, "-v", "error", "-protocol_whitelist", "file", "-f", format_name,
                "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                "-of", "json", str(path)])
    try:
        parsed = json.loads(raw)
        video, *_ = parsed.get("streams", [])
        values = {key: int(video[key]) for key in ("width", "height") if int(video[key]) > 0}
        duration = float(parsed.get("format", {}).get("duration", 0))
        if math.isfinite(duration) and duration > 0:
            values["duration_seconds"] = duration
        return values
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {}


def spotlight_metadata(executable, path):
    keys = {"kMDItemPixelWidth": "width", "kMDItemPixelHeight": "height",
            "kMDItemDurationSeconds": "duration_seconds"}
    raw = tool([executable, *[arg for key in keys for arg in ("-name", key)], str(path)], timeout=5)
    result = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key in keys and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", value):
            number = float(value) if keys[key] == "duration_seconds" else int(float(value))
            if number > 0 and math.isfinite(number):
                result[keys[key]] = number
    return result


def image_tool_metadata(executable, path):
    raw = tool([executable, "-g", "pixelWidth", "-g", "pixelHeight", str(path)], timeout=5)
    dimensions = re.findall(rb"(?m)^\s*pixel(?:Width|Height): (\d+)$", raw)
    return [int(n) for n in dimensions] if len(dimensions) == 2 else None


def extract_frames(ffmpeg, path, ext, metadata, snapshots, media_id):
    duration = metadata.get("duration_seconds")
    if not ffmpeg or not duration:
        return []
    frames = []
    for index, seconds in enumerate(sorted({round(duration*fraction, 3) for fraction in (.15, .5, .85)}), 1):
        format_name = "matroska" if ext == ".webm" else "mov"
        raw = tool([ffmpeg, "-nostdin", "-v", "error", "-max_alloc", str(64*MIB),
                    "-protocol_whitelist", "file,pipe", "-f", format_name, "-ss", str(seconds),
                    "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "1",
                    "-vf", "scale=960:960:force_original_aspect_ratio=decrease", "-threads", "1",
                    "-f", "image2pipe", "-vcodec", "png", "pipe:1"])
        if len(raw) <= 8*MIB and inspect_media(raw, ".png")["safe_preview"]:
            frames.append({"id": f"{media_id}:{index}", "seconds": seconds,
                           **inspect_media(raw, ".png"), **snapshots.save(raw, ".png", "media")})
    return frames


def read_manifest(value, root, snapshots, use_tools):
    fields(value, ("version", "assets"))
    require(type(value["version"]) is int and value["version"] == 1, "Unsupported media manifest version")
    require(isinstance(value["assets"], list) and len(value["assets"]) <= 40, "Expected up to 40 media entries")
    images, pairs = {}, {}
    ffprobe = shutil.which("ffprobe") if use_tools else None
    ffmpeg = shutil.which("ffmpeg") if use_tools else None
    sips = shutil.which("sips") if use_tools else None
    mdls = shutil.which("mdls") if use_tools else None
    for item in value["assets"]:
        fields(item, ("id", "path", "role", "source"), ("platform", "locale", "caption", "pair_id", "sha256"))
        name = identifier(item["id"])
        require(name not in images, f"Duplicate media ID {name}")
        path = relative(item["path"])
        ext = PurePosixPath(path).suffix.lower()
        role = string(item["role"], "media role", 16)
        require(ext in MEDIA and role in ROLES and (role == "demo" or MEDIA[ext] == "image"),
                f"Unsupported media type or role for {name}")
        source = string(item["source"], "media source")
        for key in ("caption", "platform", "locale"):
            if key in item:
                string(item[key], key, 500 if key == "caption" else 60)
        data = read_file(root / path, (16 if MEDIA[ext] == "image" else 64)*MIB)
        require("sha256" not in item or item["sha256"] == digest(data), f"Digest mismatch for {name}")
        metadata = inspect_media(data, ext)
        require(metadata["safe_preview"], f"Invalid or unsupported preview format for {name}")
        saved = snapshots.save(data, ext, "media")
        local = snapshots.run / saved["snapshot"]
        frames = []
        if MEDIA[ext] == "image" and sips:
            measured = image_tool_metadata(sips, local)
            if measured == [metadata.get("width"), metadata.get("height")]:
                metadata["basis"] += ", sips"
        if MEDIA[ext] == "video":
            probed = ffprobe_metadata(ffprobe, local, ext) if ffprobe else {}
            if probed:
                metadata.update(probed, basis="ffprobe and validated container")
            elif mdls:
                indexed = spotlight_metadata(mdls, local)
                for key, value in indexed.items():
                    if key not in metadata:
                        metadata[key] = value
                        metadata["basis"] = "container header and Spotlight"
            frames = extract_frames(ffmpeg, local, ext, metadata, snapshots, name)
        images[name] = {**item, "source": source, "kind": MEDIA[ext], **saved,
                        "metadata": metadata, "frames": frames}
        if "pair_id" in item:
            pair = identifier(item["pair_id"])
            require(role in ("before", "after") and MEDIA[ext] == "image", f"Invalid pair role for {name}")
            group = pairs.setdefault(pair, {})
            require(role not in group, f"Duplicate {role} in pair {pair}")
            group[role] = name
    for pair, group in pairs.items():
        require(group.keys() == {"before", "after"}, f"Pair {pair} needs one before and one after")
        before, after = (images[group[side]] for side in ("before", "after"))
        require(all(before.get(key) == after.get(key) for key in ("platform", "locale")),
                f"Pair {pair} must match platform and locale")
    return list(images.values()), pairs
