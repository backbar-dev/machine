"""The release tags on Machine's Renovate presets, shared by the publisher,
the ring checks and the copy of the classifier installed by the deploy role.
"""
import datetime
import json
import re
import sys

# Keep malformed release candidates visible to the age check.
TAG = re.compile(r"^v\d{4}\.\d{2}\.\d{2}(\.\d+)?$")
PRESET_REF = re.compile(r"^github>backbar-dev/machine//renovate/([A-Za-z0-9_-]+\.json5)(?:#(.*))?\Z", re.DOTALL)
LINE_END = re.compile(r"[\n\r\u2028\u2029]")


def release_tag_key(tag):
    """The first release on a day has no suffix. Later ones start at .2."""
    if not tag.isascii() or not TAG.fullmatch(tag):
        return None
    try:
        day = datetime.date.fromisoformat(tag[1:11].replace(".", "-"))
        suffix = tag[12:]
        if suffix and (suffix.startswith("0") or suffix == "1"):
            return None
        return day.year, day.month, day.day, int(suffix or 0)
    except ValueError:
        return None


def strip_json5(text, *, max_depth=None):
    """Remove // and /* */ comments outside strings, then trailing commas."""
    out, i, n = [], 0, len(text)
    depth = 0
    quote = comma = None
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if text.startswith("//", i):
            end = LINE_END.search(text, i + 2)
            i = end.end() if end else n
            out.append("\n")
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment")
            i = j + 2
            out.append(" ")
            continue
        if c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
            if max_depth is not None and depth > max_depth:
                raise ValueError("preset nesting")
        elif c in "]}":
            depth = max(0, depth - 1)
        if not c.isspace():
            if c in "]}" and comma is not None:
                out[comma] = " "
            comma = len(out) if c == "," else None
        out.append(c)
        i += 1
    return "".join(out)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def preset_change(previous, proposed, *, ring=False):
    """Recognise only a change of release in literal top-level extends entries.

    Compare the original text after replacing the exact quoted values. Even
    a change in a comment or a second setting must stay visible to the caller.
    """
    def pins(text):
        # Recognise a pin update only within a fixed depth. The JSON
        # decoder's recursion limit varies between Python versions.
        source = strip_json5(text, max_depth=32)
        if not ring:
            # Legacy server files also use { extends: [...] }.
            source = re.sub(r'\A(\s*\{\s*)extends(?=\s*:)', r'\1"extends"', source)
        data = json.loads(source, object_pairs_hook=unique)
        if not isinstance(data, dict) or not isinstance(data.get("extends"), list):
            raise ValueError("extends")
        refs = [m.groups() for ref in data["extends"] if isinstance(ref, str)
                and (m := PRESET_REF.fullmatch(ref))]
        if ring and [p for p, _ in refs if p in ("server.json5", "server-ring.json5")] != [
                "server.json5", "server-ring.json5"]:
            raise ValueError("presets")
        tags = {tag for _, tag in refs}
        if len(tags) != 1 or not release_tag_key(refs[0][1] or ""):
            raise ValueError("preset tag")
        return refs

    old = pins(previous)
    new = pins(proposed)
    tag = new[0][1]
    if release_tag_key(tag) <= release_tag_key(old[0][1]):
        raise ValueError("preset did not advance")
    if [name for name, _ in old] != [name for name, _ in new]:
        raise ValueError("config change")
    for name, before in old:
        prefix = f"github>backbar-dev/machine//renovate/{name}#"
        literal = json.dumps(prefix + before)
        if previous.count(literal) != 1:
            raise ValueError("ambiguous preset")
        previous = previous.replace(literal, json.dumps(prefix + tag), 1)
    if previous != proposed:
        raise ValueError("config change")
    return tag


if __name__ == "__main__":
    # Consume git tag's whole output, even after finding the newest release.
    tags = sys.stdin.read().split("\n")
    print(next((tag for tag in tags if release_tag_key(tag)), ""))
