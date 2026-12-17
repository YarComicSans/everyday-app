"""Conservative, line-addressable extraction from changed Git blobs."""
from bisect import bisect_right
from collections import Counter
from difflib import SequenceMatcher
import json
from pathlib import PurePosixPath
import re

from core import REGULAR, TEXT_LIMIT, ReviewError, invalid_constant, require
from media import MEDIA, inspect_media

LOCALE_DIRS = {"i18n", "locale", "locales", "l10n", "translations", "localization", "localisation"}
LOCALE = re.compile(r"[a-z]{2,3}(?:[-_](?:[A-Z]{2}|[A-Z][a-z]{3}|[0-9]{3}|[a-z]{2,8}))*\Z")
SOURCE = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
ASSETS = set(MEDIA) | {".svg", ".svgz", ".gif", ".avif", ".heic", ".tif", ".tiff", ".bmp", ".ico",
                       ".woff", ".woff2", ".ttf", ".otf", ".ttc", ".eot", ".avi", ".mkv", ".m4v", ".mpeg"}
CHANGE = {"A": "added", "D": "removed", "M": "modified", "R": "renamed", "T": "type-changed"}


def locale_identity(path):
    parts = PurePosixPath(path).parts
    if not LOCALE_DIRS.intersection(p.lower() for p in parts[:-1]) or not path.endswith(".json"):
        return None
    index = max(i for i, part in enumerate(parts[:-1]) if part.lower() in LOCALE_DIRS)
    tail = list(parts[index + 1:])
    stem = PurePosixPath(tail[-1]).stem
    # Prefer a locale directory, so short bundle names such as app.json are valid.
    if len(tail) > 1 and LOCALE.fullmatch(tail[0]):
        return tail[0], "/".join((*parts[:index+1], "{locale}", *tail[1:]))
    if LOCALE.fullmatch(stem):
        return stem, "/".join((*parts[:-1], "{locale}.json"))
    return None


def locale_values(source):
    """Parse objects/arrays with exact string token positions and reject ambiguous JSON."""
    decoder = json.JSONDecoder(parse_constant=invalid_constant)
    source = source.removeprefix("\ufeff")
    newlines = [m.start() for m in re.finditer("\n", source)]
    results = {}
    skip = re.compile(r"[ \r\n\t]*").match

    def parse(index, key, depth):
        require(depth <= 80, "Locale JSON nesting exceeds 80 levels")
        index = skip(source, index).end()
        char = source[index:index+1]
        if char not in ("[", "{"):
            value, end = decoder.raw_decode(source, index)
            if isinstance(value, str):
                require(not any(0xD800 <= ord(c) <= 0xDFFF for c in value), "Invalid Unicode in locale string")
                results[key] = (value, bisect_right(newlines, index) + 1, source[index:end])
            return end
        close = "}" if char == "{" else "]"
        index = skip(source, index+1).end()
        if source[index:index+1] == close:
            return index+1
        keys = set()
        while True:
            if char == "{":
                name, end = decoder.raw_decode(source, index)
                require(source[index:index+1] == '"' and isinstance(name, str) and name not in keys,
                        "Invalid or duplicate locale key")
                keys.add(name)
                colon = skip(source, end).end()
                require(source[colon:colon+1] == ":", "Expected colon in locale JSON")
                index = colon+1
            else:
                name = len(keys)
                keys.add(name)
            index = skip(source, parse(index, (*key, name), depth+1)).end()
            if source[index:index+1] == close:
                return index+1
            require(source[index:index+1] == ",", "Expected comma in locale JSON")
            index = skip(source, index+1).end()

    require(source.lstrip().startswith("{"), "Locale JSON root must be an object")
    end = parse(0, (), 0)
    require(skip(source, end).end() == len(source), "Trailing content in locale JSON")
    return results


PRINTF = re.compile(r"%(?:%|(?:(\d+)\$)?[-+ #0']*(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:hh|ll|[hljztL])?([@diuoxXfFeEgGaAcsp]))")
ICU = re.compile(r"\{\s*([\w.-]+)\s*(?:,\s*([\w-]+)\s*(?=[,}])|(?=}))")
INTERPOLATION = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")


def placeholders(value):
    tokens = [f"double-brace:{match[1]}" for match in INTERPOLATION.finditer(value)]
    clean = INTERPOLATION.sub("", value)
    clean = re.sub(r"'(?:[^']|'')*?'", lambda match: "" if re.search(r"[{}]", match[0]) else match[0], clean)
    tokens.extend(f"brace:{match[1]}{',' + match[2] if match[2] else ''}" for match in ICU.finditer(clean))
    index = 0
    for match in PRINTF.finditer(value):
        if match[2]:
            index += 1
            tokens.append(f"printf:{match[1] or index}:{match[2]}")
    return dict(sorted(Counter(tokens).items()))


# The tokens protect comments and strings before applying narrower JSX and JS contexts.
TOKENS = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/|'(?:\\[^\n]|[^'\\\n])*'|\"(?:\\[^\n]|[^\"\\\n])*\"|`(?:\\[\s\S]|[^`\\])*`")
JSX_TEXT = re.compile(r"<([A-Z][\w.]*|button|label|p|span|h[1-6])\b[^<>]*>([^<>{}]+)</\1\s*>")
ATTR = re.compile(r"\b(accessibilityLabel|accessibilityHint|aria-label|aria-description|placeholder|title|alt|label|message)\s*=\s*(?:\{\s*)?$")
PROPERTY = re.compile(r"\b(label|title|message|placeholder|accessibilityLabel|accessibilityHint)\s*:\s*$")
NATURAL = re.compile(r"\s|[^\w\s]|^[A-Z]")
RETURN = re.compile(r"\breturn\b[^;]*$")


def source_values(source, suffix):
    tokens = list(TOKENS.finditer(source))
    starts = [match.start() for match in tokens]
    newlines = [m.start() for m in re.finditer("\n", source)]
    values = []
    masked_parts = []
    end = 0
    for token in tokens:
        masked_parts += [source[end:token.start()], re.sub(r"[^\n]", " ", token[0])]
        end = token.end()
    masked = "".join((*masked_parts, source[end:]))

    def add(kind, start, raw):
        values.append((start, kind, raw, bisect_right(newlines, start) + 1))

    if suffix in (".tsx", ".jsx", ".js"):
        for match in JSX_TEXT.finditer(source):
            prior = bisect_right(starts, match.start()) - 1
            if prior >= 0 and tokens[prior].end() > match.start():
                continue
            value = match[2]
            if value.strip():
                add("JSX text", match.start(2) + len(value) - len(value.lstrip()), value.strip())

    for token in tokens:
        raw = token[0]
        if raw.startswith("/"):
            continue
        content = raw[1:-1].strip()
        if not content:
            continue
        start = token.start()
        line_start = masked.rfind("\n", 0, start) + 1
        context = masked[line_start:start]
        attribute = ATTR.search(context)
        prop = PROPERTY.search(context)
        if attribute and suffix in (".tsx", ".jsx", ".js"):
            add(f"JSX attribute · {attribute[1]}", start, raw)
        elif prop and ("{" in context or re.fullmatch(r"\s*[\w]+\s*:\s*", context)) and NATURAL.search(content):
            add(f"UI-like property · {prop[1]}", start, raw)
        elif RETURN.search(context) and re.search(r"[A-Za-z]\w*\s+[A-Za-z]\w*", content):
            add("Returned phrase (heuristic)", start, raw)
    return [(kind, raw, line) for _, kind, raw, line in sorted(values)]


def ref(blob, line, value, raw):
    return {**blob, "line": line, "value": value, "raw": raw}


def rows_for_source(old, new):
    left = source_values(old[1], PurePosixPath(old[0]["path"]).suffix) if old else []
    right = source_values(new[1], PurePosixPath(new[0]["path"]).suffix) if new else []
    matcher = SequenceMatcher(None, [(k, s) for k, s, _ in left], [(k, s) for k, s, _ in right])
    for op, a, b, c, d in matcher.get_opcodes():
        if op == "equal":
            continue
        before = [(kind, ref(old[0], line, value, value)) for kind, value, line in left[a:b]]
        after = [(kind, ref(new[0], line, value, value)) for kind, value, line in right[c:d]]
        if len(before) == len(after) == 1 and before[0][0] == after[0][0]:
            yield text_row("candidate", before[0][0], None, None, before[0][1], after[0][1])
        else:
            for kind, record in before:
                yield text_row("candidate", kind, None, None, record, None)
            for kind, record in after:
                yield text_row("candidate", kind, None, None, None, record)


def text_row(basis, label, locale, bundle, old, new):
    before = placeholders(old["value"]) if old and basis == "locale" else {}
    after = placeholders(new["value"]) if new and basis == "locale" else {}
    return {"basis": basis, "label": label, "locale": locale, "bundle": bundle,
            "change": "modified" if old and new else "removed" if old else "added",
            "before": old, "after": new,
            "placeholder_change": {"before": before, "after": after} if before != after else None}


def rows_for_locale(identity, old, new):
    sources = [locale_values(side[1]) if side else {} for side in (old, new)]
    for key in sorted(sources[0].keys() | sources[1].keys(), key=repr):
        a, b = (source.get(key) for source in sources)
        if a and b and a[0] == b[0]:
            continue
        pointer = "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in key)
        records = [ref(side[0], item[1], item[0], item[2]) if item else None
                   for side, item in ((old, a), (new, b))]
        yield text_row("locale", pointer, *identity, *records)


def collect(git, snapshots, base, head):
    assets, texts, gaps, sources = [], [], [], []
    changed = 0

    def read(side, limit, suffix):
        path, mode, oid, commit = side
        if mode == "000000":
            return None, None
        record = {"path": path, "commit": commit, "git_oid": oid, "git_mode": mode}
        if mode not in REGULAR:
            gaps.append(f"Skipped non-regular Git entry {commit}:{path}")
            return record, None
        size = git.size(oid)
        record["bytes"] = size
        if size > limit:
            gaps.append(f"Skipped {commit}:{path} ({size} bytes, limit {limit})")
            return record, None
        data = git.blob(oid, limit)
        record.update(snapshots.save(data, suffix))
        return record, data

    for change, old, new in git.changes(base, head):
        changed += 1
        require(changed <= 10000, "Diff exceeds 10,000 changed paths")
        old_ext, new_ext = (PurePosixPath(side[0]).suffix.lower() for side in (old, new))
        if {old_ext, new_ext} & ASSETS:
            records = []
            for side, ext in ((old, old_ext), (new, new_ext)):
                record, data = read(side, 32 * 1024 * 1024, ".bin")
                if record:
                    record["type"] = ext
                    if data is not None and ext in MEDIA:
                        record["metadata"] = inspect_media(data, ext)
                records.append(record)
            assets.append({"change": CHANGE[change], "before": records[0], "after": records[1]})
            continue

        identities = [locale_identity(side[0]) if side[1] != "000000" else None for side in (old, new)]
        is_locale = any(identities)
        if is_locale and old[1] != "000000" and new[1] != "000000" and identities[0] != identities[1]:
            gaps.append(f"Locale comparison skipped across different bundle identities: {old[0]} → {new[0]}")
            continue
        if not is_locale and not {old_ext, new_ext} & SOURCE:
            continue
        if not is_locale and any(re.search(r"(?:^|/)(?:__tests__|tests?)(?:/|$)|\.(?:test|spec)\.", side[0]) for side in (old, new)):
            continue
        left, right = [read(side, TEXT_LIMIT, ".txt") for side in (old, new)]
        sides = []
        for record, data in (left, right):
            if record and data is not None:
                sources.append(record)
            try:
                value = data.decode("utf-8") if data is not None else None
                if value is not None and "\0" in value:
                    raise ReviewError("NUL in text blob")
                sides.append((record, value) if value is not None else None)
            except (UnicodeError, ReviewError) as error:
                gaps.append(f"Unreadable text {record['commit']}:{record['path']}: {error}")
                sides.append(None)
        if any(record is not None and side is None for (record, _), side in zip((left, right), sides)):
            continue
        try:
            rows = rows_for_locale(identities[0] or identities[1], *sides) if is_locale else rows_for_source(*sides)
            texts.extend(rows)
            require(len(texts) <= 20000, "Text analysis exceeds 20,000 rows")
        except (ReviewError, json.JSONDecodeError, RecursionError) as error:
            gaps.append(f"Text extraction incomplete for {new[0]}: {error}")
    return {"changed_paths": changed, "git_assets": assets, "text": texts, "gaps": gaps, "sources": sources}
