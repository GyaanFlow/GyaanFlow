"""Build the profile page: README.md and every picture in assets/, from profile.json and public GitHub data.

    python scripts/build_profile.py              # fetch, build, write what changed
    python scripts/build_profile.py --offline    # rebuild from the last saved data (no network)

Standard library only. No third-party image services: every picture is generated here and committed to the repo.
If GitHub cannot be reached, the last saved data is used; nothing is written unless the whole page builds.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.dom.minidom
from html import escape as html_escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
AGENT = "profile-readme-builder"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono',monospace"

THEMES = {
    "light": {"bg": "#ffffff", "panel": "#f6f8fa", "border": "#d0d7de", "text": "#1f2328", "muted": "#59636e",
              "accent": "#0969da", "accent2": "#8250df", "accent3": "#1a7f37", "accent4": "#bc4c00", "grid": "#eaeef2",
              "hero1": "#f0f6ff", "hero2": "#f6f0ff", "glow": "0.16"},
    "dark": {"bg": "#0d1117", "panel": "#151b23", "border": "#30363d", "text": "#f0f6fc", "muted": "#9198a1",
             "accent": "#4493f8", "accent2": "#ab7df8", "accent3": "#3fb950", "accent4": "#f0883e", "grid": "#21262d",
             "hero1": "#0d1b2e", "hero2": "#1a1033", "glow": "0.28"},
}
LANGUAGE_COLOURS = {"Python": "#3572A5", "JavaScript": "#f1e05a", "TypeScript": "#3178c6", "Jupyter Notebook": "#DA5B0B",
                    "HTML": "#e34c26", "CSS": "#663399", "Vue": "#41b883", "Java": "#b07219", "C++": "#f34b7d", "C": "#555555",
                    "Shell": "#89e051", "Go": "#00ADD8", "Rust": "#dea584", "R": "#198CE7", "SQL": "#e38c00"}


class BuildError(Exception):
    pass


# ---------------------------------------------------------------------------- configuration
def check_url(value: str, what: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"https://[^\s\"'<>()]+", value):
        raise BuildError(f"{what} must be an https:// address without spaces, quotes or brackets: {value!r}")
    return value


def load_config(path: Path) -> dict:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BuildError(f"cannot read {path.name}: {e}") from None
    for key, kind in (("login", str), ("name", str), ("headline", str), ("typing", list), ("about", list),
                      ("links", list), ("projects", list), ("toolbox", list), ("recent", dict)):
        if not isinstance(config.get(key), kind) or (kind in (str, list) and not config[key]):
            raise BuildError(f"{path.name}: '{key}' is missing or empty")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", config["login"]):
        raise BuildError("'login' is not a GitHub user name")
    def words(value) -> bool:
        return isinstance(value, str) and bool(value.strip())

    for key in ("typing", "about"):
        if not all(words(v) for v in config[key]):
            raise BuildError(f"'{key}' must be a list of texts")
    labels = set()
    for link in config["links"]:
        if not isinstance(link, dict) or not words(link.get("label")) or slug(link["label"]) in labels:
            raise BuildError(f"each link needs its own label: {link}")
        labels.add(slug(link["label"]))
        check_url(link.get("url"), f"link '{link.get('label')}'")
    for group in config["toolbox"]:
        if not isinstance(group, dict) or not words(group.get("group")) or not isinstance(group.get("items"), list) or not all(words(v) for v in group["items"]):
            raise BuildError(f"each toolbox entry needs 'group' and a list of 'items': {group}")
    for key in ("greeting", "closing"):
        if key in config and not words(config[key]):
            raise BuildError(f"'{key}' must be text")
    if not isinstance(config.get("badges", []), list) or not all(words(v) for v in config.get("badges", [])):
        raise BuildError("'badges' must be a list of texts")
    if not isinstance(config.get("focus", []), list) or not all(isinstance(f, dict) and words(f.get("title")) and words(f.get("text")) for f in config.get("focus", [])):
        raise BuildError("each 'focus' entry needs 'title' and 'text'")
    if len({slug(f["title"]) for f in config.get("focus", [])}) != len(config.get("focus", [])):
        raise BuildError("each 'focus' entry needs its own title")
    count, hide = config["recent"].get("count", 5), config["recent"].get("hide", [])
    if type(count) is not int or not 0 <= count <= 20 or not isinstance(hide, list) or not all(words(v) for v in hide):
        raise BuildError("'recent' needs 'count' (0 to 20) and 'hide' (a list of name patterns)")
    seen = set()
    for project in config["projects"]:
        if not isinstance(project, dict) or not all(words(t) for t in project.get("tags", [])):
            raise BuildError(f"each project is a set of fields, with 'tags' as texts: {project}")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(project.get("repo", ""))) or not project.get("title") or not project.get("blurb"):
            raise BuildError(f"each project needs repo, title and blurb: {project}")
        if project["repo"] in seen:
            raise BuildError(f"project listed twice: {project['repo']}")
        seen.add(project["repo"])
        if project.get("demo"):
            check_url(project["demo"], f"demo of {project['repo']}")
    return config


# ---------------------------------------------------------------------------- data
def fetch(url: str, token: str = "", body: dict | None = None, accept: str = "application/vnd.github+json", tries: int = 3) -> bytes:
    headers = {"User-Agent": AGENT, "Accept": accept}
    if token and url.startswith(API + "/"):  # the token goes to the GitHub API and nowhere else
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as response:
                return response.read(5_000_000)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries:
                raise BuildError(f"{url.split('?')[0]} answered HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt == tries:
                raise BuildError(f"{url.split('?')[0]} could not be reached: {e}") from None
        time.sleep(2 * attempt)
    raise BuildError("unreachable")


def get_user(login: str, token: str, get=fetch) -> dict:
    user = json.loads(get(f"{API}/users/{login}", token))
    return {"followers": int(user["followers"]), "public_repos": int(user["public_repos"])}


def get_repos(login: str, token: str, get=fetch) -> list:
    repos: list = []
    for page in range(1, 11):
        batch = json.loads(get(f"{API}/users/{login}/repos?type=owner&per_page=100&page={page}", token))
        if not isinstance(batch, list):
            raise BuildError("unexpected repository list")
        for r in batch:
            if not r.get("private"):
                repos.append({"name": r["name"], "url": r["html_url"], "description": r.get("description") or "",
                              "language": r.get("language") or "", "stars": int(r.get("stargazers_count") or 0),
                              "forks": int(r.get("forks_count") or 0), "fork": bool(r.get("fork")),
                              "archived": bool(r.get("archived")), "pushed": str(r.get("pushed_at") or "")[:10]})
        if len(batch) < 100:
            break
    return repos


def calendar_from_graphql(login: str, token: str, get=fetch) -> list:
    query = ("query($login:String!){user(login:$login){contributionsCollection{contributionCalendar{"
             "weeks{contributionDays{date contributionCount}}}}}}")
    reply = json.loads(get(f"{API}/graphql", token, {"query": query, "variables": {"login": login}}))
    try:
        weeks = reply["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
        return [[d["date"], int(d["contributionCount"])] for w in weeks for d in w["contributionDays"]]
    except (KeyError, TypeError):
        raise BuildError(f"unexpected contribution reply: {str(reply.get('errors') or reply)[:200]}") from None


def calendar_from_page(login: str, token: str = "", get=fetch) -> list:
    """The public contribution calendar, used when there is no token (for example a preview on your computer)."""
    page = get(f"https://github.com/users/{login}/contributions", "", None, "text/html").decode("utf-8", "replace")
    days = {}
    for tag in re.findall(r"<td\b[^>]*data-date=[^>]*>", page):
        date, cell = re.search(r'data-date="(\d{4}-\d\d-\d\d)"', tag), re.search(r'id="(contribution-day-component-[\d-]+)"', tag)
        if date and cell:
            days[cell[1]] = date[1]
    counts = {}
    for cell, text in re.findall(r'<tool-tip\b[^>]*for="(contribution-day-component-[\d-]+)"[^>]*>([^<]*)</tool-tip>', page):
        found = re.match(r"\s*(No|[\d,]+) contribution", text)
        if found and cell in days:
            counts[days[cell]] = 0 if found[1] == "No" else int(found[1].replace(",", ""))
    if len(counts) < 300:
        raise BuildError("the contribution page could not be read")
    return [[date, counts[date]] for date in sorted(counts)]


def get_calendar(login: str, token: str, get=fetch) -> list:
    if token:
        try:
            days = calendar_from_graphql(login, token, get)
        except BuildError:
            days = calendar_from_page(login, get=get)  # the public calendar needs no token
    else:
        days = calendar_from_page(login, get=get)
    if len(days) < 300:
        raise BuildError("the contribution calendar is incomplete")
    return days


def collect(config: dict, saved: dict, token: str = "", offline: bool = False, get=fetch, say=print) -> dict:
    """Fresh data where possible, the saved copy where a source fails. Fails only if there is neither."""
    data = {}
    sources = (("user", get_user), ("repos", get_repos), ("calendar", get_calendar))
    for key, source in sources:
        if not offline:
            try:
                data[key] = source(config["login"], token, get)
                continue
            except (BuildError, KeyError, ValueError, TypeError) as e:
                mark = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "  # shown on the workflow run
                say(f"{mark}{key} not refreshed ({e}); using the saved copy")
        if not saved.get(key):
            raise BuildError(f"no data for '{key}': it could not be fetched and nothing is saved")
        data[key] = saved[key]
    return data


# ---------------------------------------------------------------------------- numbers
def weekly(days: list, weeks: int = 52) -> list:
    """Totals of the last `weeks` seven-day blocks, ending with the newest day: [(first date, total)]."""
    blocks = []
    end = len(days)
    while end > 0 and len(blocks) < weeks:
        block = days[max(0, end - 7):end]
        blocks.append((block[0][0], sum(c for _, c in block)))
        end -= 7
    return blocks[::-1]


def weekday_totals(days: list) -> list:
    """Contributions on each weekday, Monday first."""
    totals = [0] * 7
    for date, count in days:
        totals[dt.date.fromisoformat(date).weekday()] += count
    return totals


def own_repos(data: dict, login: str) -> list:
    return [r for r in data["repos"] if not r["fork"] and r["name"].lower() != login.lower()]


def language_shares(repos: list, top: int = 6) -> list:
    """[(language, share of repositories, count)] by each repository's main language; small ones become "Other"."""
    counts: dict = {}
    for r in repos:
        if r["language"]:
            counts[r["language"]] = counts.get(r["language"], 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) > top:
        ordered = ordered[:top - 1] + [("Other", sum(n for _, n in ordered[top - 1:]))]
    total = sum(n for _, n in ordered)
    return [(name, n / total, n) for name, n in ordered] if total else []


# ---------------------------------------------------------------------------- drawing
def x(text) -> str:
    """Safe inside SVG and HTML, including attribute values; control characters are dropped."""
    return html_escape(re.sub(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff￾￿]", "", str(text)), quote=True)


def text_width(text: str, size: float) -> float:
    """A deliberately generous estimate, so words never run out of their box on any system font."""
    wide, narrow = "MWmw@%", "iIl.,:;'|!·() "
    return sum(size * (0.92 if c in wide else 0.34 if c in narrow else 0.66 if c.isupper() else 0.57) for c in text)


def wrap(text: str, size: float, width: float, lines: int) -> list:
    words, out, line = str(text).split(), [], ""
    for word in words:
        while text_width(word, size) > width:  # one very long word
            word = word[:-2] + "…" if len(word) > 2 else "…"
        candidate = f"{line} {word}".strip()
        if text_width(candidate, size) <= width:
            line = candidate
            continue
        out.append(line)
        line = word
    if line:
        out.append(line)
    if len(out) > lines:
        last = out[lines - 1]
        while last and text_width(last + "…", size) > width:
            last = last[:-1]
        out = out[:lines - 1] + [last.rstrip(" ,.;:") + "…"]
    return out or [""]  # blank text still takes its line


def fit(text: str, size: float, width: float, smallest: float = 11) -> tuple:
    """(one line, font size) that fits: shrink first, shorten only if it still does not fit."""
    while size > smallest and text_width(str(text), size) > width:
        size -= 1
    return wrap(text, size, width, 1)[0], size


def words(x_: float, y: float, text: str, size: float, colour: str, weight: int = 400, anchor: str = "start", extra: str = "") -> str:
    align = f' text-anchor="{anchor}"' if anchor != "start" else ""
    return f'<text x="{x_:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" fill="{colour}"{align}{extra}>{x(text)}</text>'


def svg(width: int, height: int, label: str, body: str, style: str = "") -> str:
    still = "@media (prefers-reduced-motion: reduce){*{animation:none!important}.type{opacity:0}.type.first{opacity:1}.signal{display:none}}"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{x(label)}">\n<title>{x(label)}</title>\n<style>text{{font-family:{FONT}}}{style}{still}</style>\n{body}\n</svg>\n')


def frame(t: dict, width: int, height: int, radius: int = 14) -> str:
    return (f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="{radius}" fill="{t["bg"]}" '
            f'stroke="{t["border"]}"/>')


def gradient(name: str, first: str, second: str, vertical: bool = False) -> str:
    end = 'x2="0" y2="1"' if vertical else 'x2="1" y2="0"'
    return (f'<linearGradient id="{name}" x1="0" y1="0" {end}><stop offset="0" stop-color="{first}"/>'
            f'<stop offset="1" stop-color="{second}"/></linearGradient>')


# Small line icons drawn for this page on a 24 x 24 grid.
ICONS = {
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "robot": '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M2 13v3M22 13v3M9 17h6"/><circle cx="9" cy="13" r="1"/><circle cx="15" cy="13" r="1"/>',
    "network": '<circle cx="5" cy="6" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="12" r="2.5"/><path d="M7.3 7l9.4 4M7.3 17l9.4-4"/>',
    "face": '<circle cx="12" cy="12" r="9"/><path d="M8 14.5c1 1.4 2.4 2 4 2s3-.6 4-2"/><circle cx="9" cy="10" r="1"/><circle cx="15" cy="10" r="1"/>',
    "book": '<path d="M12 6c-2-1.6-5-2-8-1.6V19c3-.4 6 0 8 1.6 2-1.6 5-2 8-1.6V4.4C17 4 14 4.4 12 6zM12 6v14.600"/>',
    "briefcase": '<rect x="3" y="8" width="18" height="12" rx="2"/><path d="M9 8V5h6v3M3 13h18"/>',
    "code": '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16"/>',
    "chart": '<path d="M4 20V4M4 20h16M8 16v-4M12 16V8M16 16v-6M20 16v-9"/>',
    "star": '<path d="M12 3l2.7 5.6 6.1.8-4.5 4.2 1.1 6-5.4-3-5.4 3 1.1-6-4.5-4.2 6.1-.8z"/>',
    "repo": '<path d="M6 3h13v18H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM4 17h15M8 7h7"/>',
    "people": '<circle cx="9" cy="8" r="3.5"/><path d="M3 20c.5-4 3-6 6-6s5.500 2 6 6M16 5a3.500 3.500 0 0 1 0 6.600M18 14.500c1.800 1 2.800 2.800 3 5.500"/>',
    "pulse": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
}


def icon(name: str, left: float, top: float, size: float, colour: str, weight: float = 1.8) -> str:
    return (f'<g transform="translate({left:.1f} {top:.1f}) scale({size / 24:.3f})" fill="none" stroke="{colour}" '
            f'stroke-width="{weight}" stroke-linecap="round" stroke-linejoin="round">{ICONS.get(name, ICONS["code"])}</g>')


def hero(config: dict, t: dict) -> str:
    width, height = 1200, 400
    lines = [str(v) for v in config["typing"]][:6]
    seconds = 3.6
    cycle = seconds * len(lines)
    share = 100 / len(lines)
    style = [f".type{{opacity:0;animation:show {cycle:.1f}s infinite}}",
             f"@keyframes show{{0%{{opacity:0;transform:translateY(10px)}}{share * 0.12:.2f}%{{opacity:1;transform:translateY(0)}}"
             f"{share * 0.88:.2f}%{{opacity:1}}{share:.2f}%{{opacity:0;transform:translateY(-10px)}}100%{{opacity:0}}}}",
             ".node{animation:pulse 4s ease-in-out infinite}@keyframes pulse{0%,100%{opacity:.45}50%{opacity:1}}",
             ".signal{stroke-dasharray:3 97;animation:travel 2.8s linear infinite}@keyframes travel{from{stroke-dashoffset:100}to{stroke-dashoffset:0}}",
             ".cursor{animation:blink 1.1s steps(1) infinite}@keyframes blink{50%{opacity:0}}",
             ".drift{animation:drift 14s ease-in-out infinite}@keyframes drift{0%,100%{transform:translate(0,0)}50%{transform:translate(38px,-22px)}}",
             ".drift.slow{animation-duration:19s;animation-direction:reverse}"]
    if len(lines) == 1:
        style[0] = ".type{opacity:1}"
    body = ["<defs>" + gradient("ink", t["accent"], t["accent2"]) + gradient("name", t["text"], t["accent"]),
            f'<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{t["hero1"]}"/>'
            f'<stop offset="1" stop-color="{t["hero2"]}"/></linearGradient>']
    for key, colour in (("blue", t["accent"]), ("violet", t["accent2"]), ("green", t["accent3"])):
        body.append(f'<radialGradient id="{key}"><stop offset="0" stop-color="{colour}" stop-opacity="{t["glow"]}"/>'
                    f'<stop offset="1" stop-color="{colour}" stop-opacity="0"/></radialGradient>')
    body.append(f'<pattern id="dots" width="26" height="26" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.2" fill="{t["muted"]}" '
                f'fill-opacity="0.20"/></pattern><clipPath id="card"><rect width="{width}" height="{height}" rx="22"/></clipPath></defs>')
    body += ['<g clip-path="url(#card)">', f'<rect width="{width}" height="{height}" fill="url(#bg)"/>',
             f'<rect width="{width}" height="{height}" fill="url(#dots)"/>',
             '<circle class="drift" cx="990" cy="130" r="300" fill="url(#violet)"/>',
             '<circle class="drift slow" cx="720" cy="390" r="250" fill="url(#blue)"/>',
             '<circle class="drift slow" cx="80" cy="-20" r="210" fill="url(#green)"/>', "</g>",
             f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="22" fill="none" stroke="url(#ink)" stroke-opacity="0.45" stroke-width="1.5"/>']

    layers = [[(775, 110), (775, 200), (775, 290)], [(885, 75), (885, 158), (885, 242), (885, 325)],
              [(1005, 75), (1005, 158), (1005, 242), (1005, 325)], [(1115, 155), (1115, 245)]]
    number = 0
    for a, b in zip(layers, layers[1:]):
        for i, (x1, y1) in enumerate(a):
            for j, (x2, y2) in enumerate(b):
                body.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="url(#ink)" stroke-opacity="0.22"/>')
                if (i * 3 + j) % 4 == 0:
                    number += 1
                    body.append(f'<path class="signal" style="animation-delay:{(number % 7) * 0.4:.1f}s" d="M{x1} {y1}L{x2} {y2}" pathLength="100" '
                                f'fill="none" stroke="{t["accent"]}" stroke-width="3.5" stroke-linecap="round"/>')
    for column, layer in enumerate(layers):
        for row, (cx, cy) in enumerate(layer):
            colour = t["accent"] if column % 2 == 0 else t["accent2"]
            delay = column * 0.5 + row * 0.23
            body.append(f'<circle cx="{cx}" cy="{cy}" r="15" fill="{colour}" fill-opacity="0.14"/>'
                        f'<circle class="node" style="animation-delay:{delay:.2f}s" cx="{cx}" cy="{cy}" r="8.5" fill="{colour}"/>')

    if config.get("greeting"):
        greeting, size = fit(config["greeting"], 20, 640)
        body.append(words(66, 84, greeting, size, t["accent3"], 700, extra=' letter-spacing="1.5"'))
    name, size = fit(config["name"], 70, 640, 30)
    body.append(words(62, 158, name, size, "url(#name)", 800))
    body.append('<rect x="66" y="178" width="120" height="6" rx="3" fill="url(#ink)"/>')
    headline, size = fit(config["headline"], 27, 640)
    body.append(words(66, 224, headline, size, t["muted"], 600))
    for index, line in enumerate(lines):
        first = " first" if index == 0 else ""
        shown = wrap(line, 24, 590, 1)[0]
        cursor_at = 92 + len(shown) * 14.5 + 6
        body.append(f'<g class="type{first}" style="animation-delay:{index * seconds:.1f}s"><text x="66" y="276" font-size="24" '
                    f'style="font-family:{MONO}" fill="{t["accent"]}">&gt; {x(shown)}</text>'
                    f'<rect class="cursor" x="{min(cursor_at, 700):.0f}" y="256" width="11" height="24" fill="{t["accent"]}"/></g>')
    left = 66.0
    colours = (t["accent"], t["accent2"], t["accent3"])
    for index, badge in enumerate(config.get("badges", [])):
        w = text_width(badge, 15) + 44
        if left + w > 720:
            break
        colour = colours[index % 3]
        body.append(f'<rect x="{left:.1f}" y="314" width="{w:.1f}" height="38" rx="19" fill="{colour}" fill-opacity="0.12" stroke="{colour}" stroke-opacity="0.55"/>'
                    f'<circle cx="{left + 19:.1f}" cy="333" r="4.5" fill="{colour}"/>' + words(left + 31, 338, badge, 15, t["text"], 600))
        left += w + 12
    label = f"{config['name']}. {config['headline']}. " + "; ".join(lines)
    return svg(width, height, label, "\n".join(body), "".join(style))


def highlights(config: dict, data: dict, t: dict) -> str:
    """Four big numbers under the banner."""
    width, height = 850, 112
    days = data["calendar"]
    tiles = [("star", sum(r["stars"] for r in own_repos(data, config["login"])), "stars earned", t["accent2"]),
             ("pulse", sum(c for _, c in days), "contributions, 12 months", t["accent"]),
             ("repo", data["user"]["public_repos"], "public repositories", t["accent3"]),
             ("people", data["user"]["followers"], "followers", t["accent4"])]
    body, tile = [], 203
    for index, (name, value, caption, colour) in enumerate(tiles):
        left = index * (tile + 12.7)
        number, size = fit(f"{value:,}", 31, tile - 84)
        body.append(f'<g class="rise" style="animation-delay:{index * 0.12:.2f}s">'
                    f'<rect x="{left + 0.5:.1f}" y="0.5" width="{tile}" height="{height - 1}" rx="14" fill="{t["panel"]}" stroke="{t["border"]}"/>'
                    f'<rect x="{left + 16:.1f}" y="30" width="52" height="52" rx="14" fill="{colour}" fill-opacity="0.15"/>'
                    + icon(name, left + 28, 42, 28, colour) + words(left + 80, 57, number, size, t["text"], 800)
                    + words(left + 80, 80, *fit(caption, 12, tile - 88, 9), t["muted"]) + "</g>")
    style = ".rise{animation:rise .7s ease-out both}@keyframes rise{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:translateY(0)}}"
    return svg(width, height, "Highlights: " + ", ".join(f"{v:,} {c}" for _, v, c, _ in tiles), "\n".join(body), style)


def focus_card(item: dict, colour: str, t: dict) -> str:
    width, height = 272, 178
    title, size = fit(item["title"], 16, width - 40)
    body = [frame(t, width, height), f'<rect x="20" y="20" width="46" height="46" rx="12" fill="{colour}" fill-opacity="0.15"/>',
            icon(item.get("icon", "code"), 31, 31, 24, colour), words(20, 94, title, size, t["text"], 700)]
    for index, line in enumerate(wrap(item["text"], 12.5, width - 40, 4)):
        body.append(words(20, 117 + index * 17, line, 12.5, t["muted"]))
    return svg(width, height, f"{item['title']}: {item['text']}", "\n".join(body))


def project_card(project: dict, repo: dict | None, colour: str, t: dict) -> str:
    width, height = 420, 224
    body = [frame(t, width, height),
            f'<defs>{gradient("top", colour, t["accent2"])}<radialGradient id="shine"><stop offset="0" stop-color="{colour}" stop-opacity="0.16"/>'
            f'<stop offset="1" stop-color="{colour}" stop-opacity="0"/></radialGradient><clipPath id="card"><rect width="{width}" height="{height}" rx="14"/></clipPath></defs>',
            f'<g clip-path="url(#card)"><circle cx="{width - 30}" cy="10" r="150" fill="url(#shine)"/><rect width="{width}" height="5" fill="url(#top)"/></g>',
            f'<rect x="20" y="24" width="44" height="44" rx="12" fill="{colour}" fill-opacity="0.16"/>', icon(project.get("icon", "code"), 30, 34, 24, colour)]
    title, size = fit(project["title"], 18, width - 100, 13)
    if project.get("role"):
        body.append(words(78, 43, title, size, t["text"], 700))
        role, role_size = fit(project["role"], 12, width - 100, 10)
        body.append(words(78, 62, role, role_size, colour, 600))
    else:
        body.append(words(78, 52, title, size, t["text"], 700))
    for index, line in enumerate(wrap(project["blurb"], 13, width - 40, 3)):
        body.append(words(20, 94 + index * 19, line, 13, t["muted"]))
    left = 20.0
    for tag in project.get("tags", []):
        w = text_width(tag, 11) + 20
        if left + w > width - 20:
            break
        body.append(f'<rect x="{left:.1f}" y="148" width="{w:.1f}" height="23" rx="11.5" fill="{colour}" fill-opacity="0.10" stroke="{colour}" stroke-opacity="0.40"/>'
                    + words(left + w / 2, 163.5, tag, 11, t["text"], 500, "middle"))
        left += w + 7
    body.append(f'<line x1="20" y1="184" x2="{width - 20}" y2="184" stroke="{t["grid"]}"/>')
    left, facts = 20.0, []
    if repo:
        if repo["language"]:
            language = wrap(repo["language"], 12, 130, 1)[0]
            body.append(f'<circle cx="{left + 5}" cy="202" r="5" fill="{LANGUAGE_COLOURS.get(repo["language"], t["muted"])}"/>'
                        + words(left + 16, 206, language, 12, t["muted"]))
            left += 16 + text_width(language, 12) + 16
            facts.append(repo["language"])
        if repo["stars"]:
            body.append(icon("star", left, 194, 15, t["muted"]) + words(left + 20, 206, f"{repo['stars']:,}", 12, t["muted"], 600))
            left += 20 + text_width(f"{repo['stars']:,}", 12) + 16
            facts.append(f"{repo['stars']:,} stars")
        if repo["forks"] and left < 240:
            text = f"{repo['forks']:,} fork{'s' if repo['forks'] != 1 else ''}"
            body.append(words(left, 206, text, 12, t["muted"]))
            facts.append(text)
    pill = "Live demo ↗" if project.get("demo") else "View code ↗"
    shade = t["accent3"] if project.get("demo") else t["accent"]
    body.append(f'<rect x="{width - 122}" y="190" width="102" height="25" rx="12.5" fill="{shade}" fill-opacity="0.14" stroke="{shade}" stroke-opacity="0.55"/>'
                + words(width - 71, 207, pill, 12, shade, 700, "middle"))
    label = f"{project['title']}: {project['blurb']}" + (f" ({', '.join(facts)})" if facts else "")
    return svg(width, height, label, "\n".join(body))


def toolbox_card(config: dict, t: dict) -> str:
    width, items_left = 850, 214
    colours = (t["accent"], t["accent2"], t["accent3"], t["accent4"])
    rows, y = [], 30
    for index, group in enumerate(config["toolbox"]):
        colour = colours[index % 4]
        title, size = fit(group["group"], 13.5, 148)
        rows.append(f'<rect x="22" y="{y - 1}" width="5" height="25" rx="2.5" fill="{colour}"/>' + words(38, y + 16, title, size, t["text"], 700))
        left = float(items_left)
        for item in group["items"]:
            shown = wrap(item, 13, width - items_left - 60, 1)[0]
            w = text_width(shown, 13) + 30
            if left + w > width - 22 and left > items_left:
                left, y = float(items_left), y + 36
            rows.append(f'<rect x="{left:.1f}" y="{y - 3}" width="{w:.1f}" height="29" rx="9" fill="{colour}" fill-opacity="0.09" stroke="{colour}" stroke-opacity="0.38"/>'
                        + words(left + w / 2, y + 16, shown, 13, t["text"], 500, "middle"))
            left += w + 9
        y += 50
    height = y - 4
    label = "Toolbox. " + " ".join(f"{g['group']}: {', '.join(g['items'])}." for g in config["toolbox"])
    return svg(width, height, label, frame(t, width, height) + "\n" + "\n".join(rows))


def activity_chart(data: dict, t: dict) -> str:
    width, height = 850, 260
    days = data["calendar"]
    weeks = weekly(days)
    values = [v for _, v in weeks]
    peak = max(values + [1])
    left, right, top, bottom = 26, width - 26, 92, height - 36
    step = (right - left) / max(1, len(weeks) - 1)
    points = [(left + i * step, bottom - (v / peak) * (bottom - top)) for i, v in enumerate(values)]
    line = f"M{points[0][0]:.1f},{points[0][1]:.1f}"
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        middle = (x1 + x2) / 2
        line += f" C{middle:.1f},{y1:.1f} {middle:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
    area = f"{line} L{points[-1][0]:.1f},{bottom} L{points[0][0]:.1f},{bottom} Z"
    total, active = sum(c for _, c in days), sum(1 for _, c in days if c)
    body = [frame(t, width, height),
            f'<defs>{gradient("stroke", t["accent"], t["accent2"])}<linearGradient id="fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{t["accent2"]}" stop-opacity="0.42"/>'
            f'<stop offset="1" stop-color="{t["accent"]}" stop-opacity="0.02"/></linearGradient></defs>',
            words(26, 36, "Contributions, week by week", 17, t["text"], 700),
            words(26, 58, f"{total:,} contributions on {active:,} active days in the last year", 12.5, t["muted"])]
    for k in range(4):
        gy = top + k * (bottom - top) / 3
        body.append(f'<line x1="{left}" y1="{gy:.1f}" x2="{right}" y2="{gy:.1f}" stroke="{t["grid"]}" stroke-dasharray="3 5"/>')
    body.append(f'<path d="{area}" fill="url(#fill)"/><path class="draw" d="{line}" fill="none" stroke="url(#stroke)" stroke-width="3" '
                f'stroke-linecap="round" pathLength="100"/>')
    if max(values):
        best = values.index(max(values))
        bx, by = points[best]
        tag = f"best week: {values[best]:,}"
        tag_width = text_width(tag, 12) + 20
        tag_left = min(max(bx - tag_width / 2, left), right - tag_width)
        body.append(f'<circle class="ping" cx="{bx:.1f}" cy="{by:.1f}" r="5" fill="{t["accent2"]}"/>'
                    f'<rect x="{tag_left:.1f}" y="{by - 31:.1f}" width="{tag_width:.1f}" height="22" rx="11" fill="{t["panel"]}" stroke="{t["accent2"]}"/>'
                    + words(tag_left + tag_width / 2, by - 15.5, tag, 12, t["text"], 700, "middle"))
    shown, last_month = None, ""
    for i, (date, _) in enumerate(weeks):
        month = date[:7]
        if month != last_month:
            last_month = month
            px = left + i * step
            if (shown is None or px - shown >= 52) and px <= right - 24:
                shown = px
                body.append(words(px, height - 12, dt.date.fromisoformat(date).strftime("%b"), 11, t["muted"]))
    style = (".draw{stroke-dasharray:100;animation:draw 2.4s ease-out 1}@keyframes draw{from{stroke-dashoffset:100}to{stroke-dashoffset:0}}"
             ".ping{animation:ping 2s ease-in-out infinite}@keyframes ping{50%{opacity:.35}}")
    label = f"Weekly contributions over the last year; {total:,} in total on {active:,} active days, best week {max(values):,}"
    return svg(width, height, label, "\n".join(body), style)


def languages_card(config: dict, data: dict, t: dict) -> str:
    width, height = 420, 230
    shares = language_shares(own_repos(data, config["login"]))
    total = sum(n for _, _, n in shares)
    body = [frame(t, width, height), words(22, 36, "Main language of my repositories", 16, t["text"], 700),
            f'<circle cx="102" cy="136" r="62" fill="none" stroke="{t["grid"]}" stroke-width="22"/>']
    turned = 0.0
    for name, share, _ in shares:
        colour = LANGUAGE_COLOURS.get(name, t["muted"])
        body.append(f'<circle cx="102" cy="136" r="62" fill="none" stroke="{colour}" stroke-width="22" pathLength="100" '
                    f'stroke-dasharray="{max(0.0, share * 100 - 0.8):.2f} {100 - max(0.0, share * 100 - 0.8):.2f}" '
                    f'stroke-dashoffset="{-turned * 100:.2f}" transform="rotate(-90 102 136)"/>')
        turned += share
    body += [words(102, 138, f"{total}", 28, t["text"], 800, "middle"), words(102, 156, "repositories", 11, t["muted"], 400, "middle")]
    for index, (name, share, count) in enumerate(shares):
        cy = 76 + index * 26
        body.append(f'<circle cx="214" cy="{cy - 4}" r="6" fill="{LANGUAGE_COLOURS.get(name, t["muted"])}"/>'
                    + words(228, cy, wrap("Jupyter" if name == "Jupyter Notebook" else name, 13, 124, 1)[0], 13, t["text"], 600)
                    + words(width - 22, cy, f"{share * 100:.0f}%", 13, t["muted"], 600, "end"))
    if not shares:
        body.append(words(214, 120, "No language data yet.", 13, t["muted"]))
    label = "Main languages: " + (", ".join(f"{n} {s * 100:.0f}%" for n, s, _ in shares) or "none yet")
    return svg(width, height, label, "\n".join(body))


def weekdays_card(data: dict, t: dict) -> str:
    width, height = 420, 230
    totals = weekday_totals(data["calendar"])
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    peak = max(totals + [1])
    busiest = names[totals.index(max(totals))] if max(totals) else ""
    body = [frame(t, width, height), f'<defs>{gradient("bar", t["accent2"], t["accent"], vertical=True)}</defs>',
            words(22, 36, "Activity by weekday", 16, t["text"], 700),
            words(22, 56, f"Busiest day: {busiest}" if busiest else "No activity yet.", 12, t["muted"])]
    for index, value in enumerate(totals):
        left = 28 + index * 53.5
        bar = max(3.0, value / peak * 110)
        fill = "url(#bar)" if names[index] == busiest else t["accent"]
        faded = "" if names[index] == busiest else ' fill-opacity="0.38"'
        body.append(f'<rect class="grow" style="animation-delay:{index * 0.08:.2f}s" x="{left:.1f}" y="{198 - bar:.1f}" width="34" height="{bar:.1f}" rx="7" fill="{fill}"{faded}/>'
                    + words(left + 17, 192 - bar, f"{value:,}", 11, t["text"], 700, "middle") + words(left + 17, 216, names[index], 11, t["muted"], 400, "middle"))
    style = (".grow{transform-box:fill-box;transform-origin:bottom;animation:grow .9s ease-out both}"
             "@keyframes grow{from{transform:scaleY(0)}to{transform:scaleY(1)}}")
    return svg(width, height, "Contributions by day of the week: " + ", ".join(f"{n} {v:,}" for n, v in zip(names, totals)), "\n".join(body), style)


def footer(config: dict, t: dict) -> str:
    width, height = 1200, 170
    message, size = fit(config.get("closing") or "Thanks for visiting", 30, 1000, 16)

    def wave(base: int, lift: int) -> str:
        path = f"M-600 {base}"
        for start in range(-600, 1800, 600):
            path += f" C{start + 150} {base - lift} {start + 150} {base - lift} {start + 300} {base} S{start + 450} {base + lift} {start + 600} {base}"
        return path + f" V{height} H-600 Z"

    body = [f'<defs>{gradient("ink", t["accent"], t["accent2"])}<clipPath id="card"><rect width="{width}" height="{height}" rx="22"/></clipPath></defs>',
            f'<g clip-path="url(#card)"><rect width="{width}" height="{height}" fill="{t["panel"]}"/>',
            f'<path class="wave" d="{wave(120, 30)}" fill="url(#ink)" fill-opacity="0.16"/>',
            f'<path class="wave back" d="{wave(136, 24)}" fill="url(#ink)" fill-opacity="0.26"/></g>',
            words(width / 2, 66, message, size, t["text"], 800, "middle")]
    style = (".wave{animation:slide 12s linear infinite}@keyframes slide{from{transform:translateX(0)}to{transform:translateX(600px)}}"
             ".wave.back{animation-duration:18s;animation-direction:reverse}")
    return svg(width, height, message, "\n".join(body), style)


def button(label: str, t: dict, colour: str = "", symbol: str = "") -> tuple:
    colour = colour or t["accent"]
    width = int(text_width(label, 15) + (70 if symbol else 44))
    body = [f'<rect x="1" y="1" width="{width - 2}" height="40" rx="20" fill="{colour}" fill-opacity="0.13" stroke="{colour}" stroke-width="1.5"/>']
    if symbol:
        body.append(icon(symbol, 18, 12, 18, colour, 2))
    body.append(words((width + (24 if symbol else 0)) / 2, 26.5, label, 15, t["text"], 700, "middle"))
    return width, svg(width, 42, label, "".join(body))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "item"


# ---------------------------------------------------------------------------- the page
def picture(name: str, alt: str, width: str = "") -> str:
    size = f' width="{width}"' if width else ""
    return (f'<picture><source media="(prefers-color-scheme: dark)" srcset="assets/{name}-dark.svg">'
            f'<img src="assets/{name}-light.svg" alt="{x(alt)}"{size}></picture>')


def md(text: str) -> str:
    """Repository text shown in Markdown: nothing in it may become markup, a link or a mention."""
    cleaned = " ".join(str(text).split())
    cleaned = re.sub(r"([\\`*_{}\[\]()#+!|~<>])", r"\\\1", cleaned)
    return cleaned.replace("@", "@​").replace("://", ":​//")


def short_date(value: str) -> str:
    """"29 Nov 2026" on one line; anything unexpected is shown as a dash."""
    try:
        return dt.date.fromisoformat(value).strftime("%d %b %Y").replace(" ", " ")
    except ValueError:
        return "—"


def recent_repos(config: dict, data: dict) -> list:
    hidden = config["recent"].get("hide", [])
    rows = [r for r in own_repos(data, config["login"])
            if not r["archived"] and not any(fnmatch.fnmatch(r["name"].lower(), p.lower()) for p in hidden)]
    return sorted(rows, key=lambda r: (r["pushed"], r["name"]), reverse=True)[:int(config["recent"].get("count", 5))]


def build(config: dict, data: dict) -> dict:
    """Every file of the page as {relative path: text}."""
    files: dict = {}
    login = config["login"]
    by_name = {r["name"].lower(): r for r in data["repos"]}

    def both(name: str, draw) -> None:
        for mode, theme in THEMES.items():
            files[f"assets/{name}-{mode}.svg"] = draw(theme)

    def colour_of(theme: dict, index: int) -> str:
        return theme[("accent", "accent2", "accent3", "accent4")[index % 4]]

    def buttons(prefix: str) -> str:
        parts = []
        for index, link in enumerate(config["links"]):
            name = f"{prefix}-{slug(link['label'])}"
            both(name, lambda t, link=link, i=index: button(link["label"], t, colour_of(t, i), link.get("icon", ""))[1])
            parts.append(f'<a href="{x(link["url"])}">{picture(name, link["label"])}</a>')
        return "&nbsp;&nbsp;".join(parts)

    both("hero", lambda t: hero(config, t))
    both("highlights", lambda t: highlights(config, data, t))
    both("activity", lambda t: activity_chart(data, t))
    both("languages", lambda t: languages_card(config, data, t))
    both("weekdays", lambda t: weekdays_card(data, t))
    both("toolbox", lambda t: toolbox_card(config, t))
    both("footer", lambda t: footer(config, t))

    out = ["<!-- Generated by scripts/build_profile.py from profile.json. Edit profile.json, not this file. -->", ""]
    out += ['<div align="center">', "", picture("hero", f"{config['name']}: {config['headline']}", "100%"), "",
            buttons("button"), "", picture("highlights", "Highlights: stars, contributions, repositories and followers", "100%"), "", "</div>"]
    out += ["", "## 👋 About me", ""]
    out += [f"- {line}" for line in config["about"]]
    if config.get("focus"):
        out += ["", '<p align="center">']
        for index, item in enumerate(config["focus"]):
            name = f"focus-{slug(item['title'])}"
            both(name, lambda t, item=item, i=index: focus_card(item, colour_of(t, i), t))
            out.append(picture(name, f"{item['title']}: {item['text']}", "272"))
        out.append("</p>")

    out += ["", "## 🚀 Featured projects", "", '<p align="center">']
    rows = []
    for index, project in enumerate(config["projects"]):
        repo = by_name.get(project["repo"].lower())
        if repo is None:  # renamed, private or deleted: never link to a page that is not there
            continue
        name = f"project-{slug(project['repo'])}"
        both(name, lambda t, p=project, r=repo, i=index: project_card(p, r, colour_of(t, i), t))
        out.append(f'<a href="{x(project.get("demo") or repo["url"])}">{picture(name, project["title"] + ": " + project["blurb"], "412")}</a>')
        demo = f"[Open live demo]({project['demo']})" if project.get("demo") else "—"
        rows.append(f"| **{md(project['title'])}** | [Source code]({repo['url']}) | {demo} |")
    out += ["</p>", ""]
    if rows:
        out += ["<details>", "<summary><b>📎 Source code and live demos in one table</b></summary>", "", "| Project | Code | Demo |", "|---|---|---|",
                *rows, "", "</details>"]

    out += ["", "## 🧰 Toolbox", "", '<p align="center">', picture("toolbox", "Toolbox: " + "; ".join(
        f"{g['group']}: {', '.join(g['items'])}" for g in config["toolbox"]), "100%"), "</p>"]

    out += ["", "## 📈 GitHub activity", "", '<p align="center">',
            picture("activity", "Contributions per week over the last year", "100%"), "</p>", '<p align="center">',
            picture("languages", "Main languages of my repositories", "412"), picture("weekdays", "Contributions by day of the week", "412"), "</p>"]

    recent = recent_repos(config, data)
    if recent:
        out += ["", "## 🛠️ Recently worked on", "", "| Repository | About | Language | Updated |", "|---|---|---|---|"]
        blurbs = {p["repo"].lower(): p["blurb"] for p in config["projects"]}
        for repo in recent:
            text = repo["description"] or blurbs.get(repo["name"].lower(), "")
            about = text[:90].rstrip() + ("…" if len(text) > 90 else "")
            out.append(f"| [**{md(repo['name'])}**]({repo['url']}) | {md(about) or '—'} | {md(repo['language'] or '—')} | {short_date(repo['pushed'])} |")

    out += ["", '<div align="center">', "", picture("footer", config.get("closing") or "Thanks for visiting", "100%"), "", buttons("button"), "",
            "<sub>This page rebuilds itself every day with "
            f'<a href="https://github.com/{login}/{login}/blob/main/scripts/build_profile.py">its own script</a>: no third-party widgets.</sub>',
            "", "</div>", ""]
    files["README.md"] = "\n".join(out)
    return files


def validate(files: dict) -> None:
    for path, text in files.items():
        if path.endswith(".svg"):
            try:
                xml.dom.minidom.parseString(text.encode("utf-8"))
            except Exception as e:
                raise BuildError(f"{path} is not valid SVG: {e}") from None
    for reference in re.findall(r'(?:src|srcset)="(assets/[^"?]+)', files["README.md"]):
        if reference not in files:
            raise BuildError(f"README.md points at a picture that was not built: {reference}")


def write(root: Path, files: dict) -> list:
    """Replace what changed, one whole file at a time, and remove pictures the page no longer uses."""
    changed = []
    for name, text in sorted(files.items()):
        path = root / name
        data = text.encode("utf-8")
        if path.exists() and path.read_bytes().replace(b"\r\n", b"\n") == data:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False, suffix=".part") as handle:
            handle.write(data)
        os.replace(handle.name, path)
        changed.append(name)
    for stale in (root / "assets").glob("*.svg"):
        if f"assets/{stale.name}" not in files:
            stale.unlink()
            changed.append(f"assets/{stale.name} (removed)")
    return changed


def run(root: Path, token: str = "", offline: bool = False, get=fetch, say=print) -> list:
    config = load_config(root / "profile.json")
    saved_path = root / "data" / "snapshot.json"
    try:
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    data = collect(config, saved, token, offline, get, say)
    files = build(config, data)
    validate(files)
    files["data/snapshot.json"] = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    return write(root, files)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--offline", action="store_true", help="build from data/snapshot.json without the network")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        changed = run(args.root, os.environ.get("GITHUB_TOKEN", ""), args.offline)
    except BuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{len(changed)} file(s) updated" if changed else "Nothing changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
