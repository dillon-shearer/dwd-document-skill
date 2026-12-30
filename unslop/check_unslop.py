import json
import re
import sys
from pathlib import Path

EXPECTED_TELLS = 24
SCOPE = re.compile(r"^\.specimen(?![\w-])")
SCOPED_KEYFRAMES = re.compile(r"^@(?:-webkit-)?keyframes\s+specimen-")
REMOTE = re.compile(
    r"\b(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//"
    r"|url\(\s*[\"']?\s*(?:https?:)?//"
    r"|@import[^;]*(?:https?:)?//",
    re.I,
)
STYLE = re.compile(r"<style[^>]*>(.*?)</style>", re.S | re.I)
CATALOGUE = re.compile(r"\bconst TELLS = (?=\[)")
LENGTH = re.compile(r"(\d*\.?\d+)\s*(px|rem|em|%|[a-z]+)?", re.I)
MONO = re.compile(r"mono|consolas|courier|menlo", re.I)


def css_rules(css, scoped=False):
    pos = 0
    while True:
        start = css.find("{", pos)
        if start < 0:
            return
        selector = css[pos:start].split(";")[-1].strip()
        depth, end = 1, start + 1
        while depth and end < len(css):
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        body = css[start + 1:end - 1]
        if "{" in body:
            yield from css_rules(body, scoped or bool(SCOPED_KEYFRAMES.match(selector)))
        else:
            in_scope = scoped or all(SCOPE.match(part.strip()) for part in selector.split(","))
            yield selector, body, in_scope
        pos = end


def radius_too_big(value):
    for number, unit in LENGTH.findall(value):
        size = float(number)
        if unit.lower() in ("rem", "em"):
            size *= 16
        elif unit.lower() not in ("px", ""):
            size = size and 999
        if size > 2:
            return True
    return False


def banned(selector, prop, value):
    if "gradient(" in value:
        return "a gradient"
    if prop.endswith("box-shadow") and value != "none":
        return "box-shadow"
    if prop.endswith("backdrop-filter") and value != "none":
        return "backdrop-filter"
    if prop.startswith("border") and prop.endswith("radius") and radius_too_big(value):
        return "border-radius above 2px"
    if (prop in ("font", "font-family") or prop.startswith("--")) and MONO.search(value):
        return "a monospace font"
    if prop == "text-align" and value.startswith("center"):
        return "text-align: center"
    if prop == "text-transform" and value.startswith("uppercase") and selector != ".wordmark":
        return "text-transform: uppercase"
    return None


def check_style(html):
    problems = []
    for block in STYLE.findall(html):
        css = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
        for selector, body, in_scope in css_rules(css):
            if in_scope:
                continue
            for declaration in body.split(";"):
                prop, _, value = declaration.partition(":")
                what = banned(selector, prop.strip().lower(), value.strip().lower())
                if what:
                    problems.append(f"chrome rule '{selector}' sets {what}")
    return problems


def check_catalogue(html):
    found = CATALOGUE.search(html)
    if not found:
        return ["no 'const TELLS = [' catalogue array"]
    try:
        tells, _ = json.JSONDecoder().raw_decode(html, found.end())
    except json.JSONDecodeError as error:
        return [f"the TELLS array is not plain JSON: {error}"]
    problems = []
    if len(tells) != EXPECTED_TELLS:
        problems.append(f"{len(tells)} tells, expected {EXPECTED_TELLS}")
    for tell in tells:
        name = tell.get("name") or tell.get("id") or "unnamed tell"
        options = tell.get("replacements") or []
        if not 2 <= len(options) <= 4:
            problems.append(f"{name}: {len(options)} replacements, expected 2 to 4")
        defaults = sum(option.get("default") is True for option in options)
        if defaults != 1:
            problems.append(f"{name}: {defaults} defaults, expected 1")
        if not tell.get("hints") or not all(str(hint).strip() for hint in tell["hints"]):
            problems.append(f"{name}: no code hints")
        for option in options:
            for key in ("fix", "prevent"):
                if not str(option.get(key) or "").strip():
                    problems.append(f"{name} / {option.get('name')}: no {key} phrase")
    return problems


def main():
    page = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "index.html"
    html = page.read_text(encoding="utf-8")
    checks = [
        ("no-remote-urls", [f"remote URL: {match.group(0)}" for match in REMOTE.finditer(html)]),
        ("catalogue", check_catalogue(html)),
        ("chrome-style", check_style(html) if STYLE.search(html) else ["no style block"]),
    ]
    for name, problems in checks:
        print(f"FAIL {name}: " + "; ".join(problems) if problems else f"PASS {name}")
    return 1 if any(problems for _, problems in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
