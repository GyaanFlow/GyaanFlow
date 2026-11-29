"""Build the profile page: README.md and every picture in assets/, from profile.json and public GitHub data.

    python scripts/build_profile.py              # fetch, build, write what changed
    python scripts/build_profile.py --offline    # rebuild from the last saved data (no network)
    python scripts/build_profile.py --check-links  # only report demo links that no longer open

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

THEMES = {  # every text colour keeps a contrast of at least 4.5:1 on its background (tested)
    "light": {"bg": "#ffffff", "surface": "#f6f8fa", "border": "#d1d9e0", "text": "#1f2328", "muted": "#59636e",
              "accent": "#0969da", "on_accent": "#ffffff", "success": "#1a7f37"},
    "dark": {"bg": "#0d1117", "surface": "#151b23", "border": "#3d444d", "text": "#f0f6fc", "muted": "#9198a1",
             "accent": "#4493f8", "on_accent": "#0d1117", "success": "#3fb950"},
}
PHONE = 360  # width of the phone layouts; GitHub shows them about 309 px wide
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
    for key, kind in (("login", str), ("name", str), ("headline", str), ("statement", str), ("about", list),
                      ("links", list), ("projects", list), ("capabilities", list), ("recent", dict)):
        if not isinstance(config.get(key), kind) or (kind in (str, list) and not config[key]):
            raise BuildError(f"{path.name}: '{key}' is missing or empty")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", config["login"]):
        raise BuildError("'login' is not a GitHub user name")
    def words(value) -> bool:
        return isinstance(value, str) and bool(value.strip())

    if not all(words(v) for v in config["about"]):
        raise BuildError("'about' must be a list of texts")
    labels = set()
    for link in config["links"]:
        if not isinstance(link, dict) or not words(link.get("label")) or slug(link["label"]) in labels:
            raise BuildError(f"each link needs its own label: {link}")
        labels.add(slug(link["label"]))
        check_url(link.get("url"), f"link '{link.get('label')}'")
    titles = set()
    for item in config["capabilities"]:
        if (not isinstance(item, dict) or not words(item.get("title")) or not words(item.get("text")) or not isinstance(item.get("tools", []), list)
                or not all(words(v) for v in item.get("tools", []))):
            raise BuildError(f"each 'capabilities' entry needs 'title', 'text' and a list of 'tools': {item}")
        if slug(item["title"]) in titles:
            raise BuildError("each 'capabilities' entry needs its own title")
        titles.add(slug(item["title"]))
    for key in ("status", "closing"):
        if key in config and not words(config[key]):
            raise BuildError(f"'{key}' must be text")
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


def link_status(url: str, tries: int = 2) -> int:
    """The HTTP status a visitor would meet, or 0 if the address cannot be reached. No token is ever sent."""
    status = 0
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as e:
            status = e.code  # a sign-in redirect loop ends here with a 3xx code: the site is up
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            status = 0
        if status and status < 500:
            break
        if attempt < tries:
            time.sleep(3)
    return status


def check_links(config: dict, status_of=link_status, say=print) -> list:
    """Demo links that look broken: gone, failing or unreachable. A refusal (such as bot blocking) is not counted."""
    broken = []
    for url in sorted({p["demo"] for p in config["projects"] if p.get("demo")}):
        status = status_of(url)
        if status == 0 or status in (404, 410) or status >= 500:
            broken.append((url, status))
            mark = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
            say(f"{mark}demo link may be broken ({status or 'unreachable'}): {url}")
    return broken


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
# Design rules (see docs/DESIGN.md): little visual complexity, one accent colour, evidence before popularity,
# text at least 11 px on screen, contrast at least 4.5:1, and motion that ends within five seconds.
def x(text) -> str:
    """Safe inside SVG and HTML, including attribute values; control characters are dropped."""
    return html_escape(re.sub(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff￾￿]", "", str(text)), quote=True)


def text_width(text: str, size: float) -> float:
    """A deliberately generous estimate, so words never run out of their box on any system font."""
    wide, narrow = "MWmw@%", "iIl.,:;'|!·() "
    return sum(size * (0.92 if c in wide else 0.34 if c in narrow else 0.66 if c.isupper() else 0.57) for c in text)


def wrap(text: str, size: float, width: float, lines: int) -> list:
    words_, out, line = str(text).split(), [], ""
    for word in words_:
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


def fit(text: str, size: float, width: float, smallest: float) -> tuple:
    """(one line, font size) that fits: shrink down to `smallest`, shorten only if it still does not fit."""
    while size > smallest and text_width(str(text), size) > width:
        size -= 1
    return wrap(text, size, width, 1)[0], size


def words(x_: float, y: float, text: str, size: float, colour: str, weight: int = 400, anchor: str = "start") -> str:
    align = f' text-anchor="{anchor}"' if anchor != "start" else ""
    return f'<text x="{x_:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" fill="{colour}"{align}>{x(text)}</text>'


# One short entrance, once. Nothing loops: a picture has no pause button.
MOTION = (".in{animation:in .6s ease-out both}@keyframes in{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}"
          ".draw{stroke-dasharray:100;animation:draw 1.8s ease-out .2s both}@keyframes draw{from{stroke-dashoffset:100}to{stroke-dashoffset:0}}"
          "@media (prefers-reduced-motion: reduce){*{animation:none!important}}")


def svg(width: int, height: float, label: str, body: str) -> str:
    height = int(round(height))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{x(label)}">\n<title>{x(label)}</title>\n<style>text{{font-family:{FONT}}}{MOTION}</style>\n{body}\n</svg>\n')


def frame(t: dict, width: float, height: float, left: float = 0, top: float = 0, fill: str = "") -> str:
    return (f'<rect x="{left + 0.5:.1f}" y="{top + 0.5:.1f}" width="{width - 1:.1f}" height="{height - 1:.1f}" rx="12" '
            f'fill="{fill or t["surface"]}" stroke="{t["border"]}"/>')


ICONS = {  # small line icons drawn for this page on a 24 x 24 grid
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "robot": '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M2 13v3M22 13v3M9 17h6"/><circle cx="9" cy="13" r="1"/><circle cx="15" cy="13" r="1"/>',
    "network": '<circle cx="5" cy="6" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="12" r="2.5"/><path d="M7.3 7l9.4 4M7.3 17l9.4-4"/>',
    "face": '<circle cx="12" cy="12" r="9"/><path d="M8 14.5c1 1.4 2.4 2 4 2s3-.6 4-2"/><circle cx="9" cy="10" r="1"/><circle cx="15" cy="10" r="1"/>',
    "book": '<path d="M12 6c-2-1.6-5-2-8-1.6V19c3-.4 6 0 8 1.6 2-1.6 5-2 8-1.6V4.4C17 4 14 4.4 12 6zM12 6v14.6"/>',
    "briefcase": '<rect x="3" y="8" width="18" height="12" rx="2"/><path d="M9 8V5h6v3M3 13h18"/>',
    "code": '<path d="M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16"/>',
    "rocket": '<path d="M12 3c4 2 6 6 5 11l-5 3-5-3C6 9 8 5 12 3zM7 14l-3 4 4-1M17 14l3 4-4-1"/><circle cx="12" cy="9.5" r="1.8"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.6 2.6L16 9.5"/>',
    "star": '<path d="M12 3l2.7 5.6 6.1.8-4.5 4.2 1.1 6-5.4-3-5.4 3 1.1-6-4.5-4.2 6.1-.8z"/>',
    "people": '<circle cx="9" cy="8" r="3.5"/><path d="M3 20c.5-4 3-6 6-6s5.5 2 6 6M16 5a3.5 3.5 0 0 1 0 6.6M18 14.5c1.8 1 2.8 2.8 3 5.5"/>',
    "arrow": '<path d="M7 17L17 7M9 7h8v8"/>',
}


def icon(name: str, left: float, top: float, size: float, colour: str, weight: float = 1.8) -> str:
    return (f'<g transform="translate({left:.1f} {top:.1f}) scale({size / 24:.3f})" fill="none" stroke="{colour}" '
            f'stroke-width="{weight}" stroke-linecap="round" stroke-linejoin="round">{ICONS.get(name, ICONS["code"])}</g>')


def facts_of(config: dict, data: dict) -> list:
    """The three numbers in the banner: things a visitor can check, with popularity left to the project cards."""
    names = {r["name"].lower() for r in data["repos"]}
    shown = [p for p in config["projects"] if p["repo"].lower() in names]
    return [(len(shown), "featured projects"), (sum(1 for p in shown if p.get("demo")), "live demos"),
            (sum(c for _, c in data["calendar"]), "yearly contributions")]


def hero(config: dict, data: dict, t: dict, mobile: bool = False) -> str:
    width = PHONE if mobile else 850
    pad = 22 if mobile else 36
    room = width - 2 * pad if mobile else 530
    body, y = [], 0.0
    if config.get("status"):
        status, size = fit(config["status"], 14, room - 40, 14)
        w = text_width(status, size) + 40
        body.append(f'<g class="in"><rect x="{pad}" y="26" width="{w:.1f}" height="28" rx="14" fill="{t["bg"]}" stroke="{t["border"]}"/>'
                    f'<circle cx="{pad + 15}" cy="40" r="4.5" fill="{t["success"]}"/>' + words(pad + 26, 45, status, size, t["text"], 600) + "</g>")
        y = 36
    name, size = fit(config["name"], 36 if mobile else 46, room, 24)
    y += 72
    body.append(f'<g class="in" style="animation-delay:.1s">' + words(pad, y, name, size, t["text"], 800) + "</g>")
    headline, size = fit(config["headline"], 16 if mobile else 18, room, 14)
    y += 32
    body.append(f'<g class="in" style="animation-delay:.2s">' + words(pad, y, headline, size, t["accent"], 600))
    y += 6
    statement_size = 15 if mobile else 17
    for line in wrap(config["statement"], statement_size, room, 4 if mobile else 3):
        y += 25
        body.append(words(pad, y, line, statement_size, t["muted"]))
    body.append("</g>")
    y += 26
    body.append(f'<line x1="{pad}" y1="{y}" x2="{pad + room}" y2="{y}" stroke="{t["border"]}"/>')
    y += 38
    column = room / 3
    body.append('<g class="in" style="animation-delay:.35s">')
    rows = 1
    for index, (value, caption) in enumerate(facts_of(config, data)):
        left = pad + index * column
        number, size = fit(f"{value:,}", 26, column - 12, 16)
        body.append(words(left, y, number, size, t["text"], 800))
        for row, line in enumerate(wrap(caption, 14, column - 4, 2)):
            body.append(words(left, y + 21 + row * 17, line, 14, t["muted"]))
            rows = max(rows, row + 1)
    body.append("</g>")
    height = y + 21 + (rows - 1) * 17 + 22
    if not mobile:  # a quiet drawing of a small network, still
        layers = [[(638, 94), (638, 172), (638, 250)], [(716, 62), (716, 132), (716, 212), (716, 282)], [(794, 132), (794, 212)]]
        shift = (height - 344) / 2
        art = []
        for a, b in zip(layers, layers[1:]):
            art += [f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{t["border"]}"/>' for x1, y1 in a for x2, y2 in b]
        for column_, layer in enumerate(layers):
            art += [f'<circle cx="{cx}" cy="{cy}" r="7" fill="{t["accent"] if column_ == 1 else t["surface"]}" stroke="{t["accent"]}" stroke-width="2"/>'
                    for cx, cy in layer]
        body.append(f'<g class="in" style="animation-delay:.5s" opacity="0.9"><g transform="translate(0 {shift:.1f})">{"".join(art)}</g></g>')
    label = f"{config['name']}. {config['headline']}. {config['statement']} " + ", ".join(f"{v:,} {c}" for v, c in facts_of(config, data))
    return svg(width, height, label, frame(t, width, height) + "\n" + "\n".join(body))


def project_card(project: dict, repo: dict | None, t: dict, mobile: bool = False) -> str:
    width = PHONE if mobile else 420
    drop = 20 if mobile else 0  # a narrower card needs one more line of description
    below = 38 if mobile else 0  # and one more line for the proof
    height = 252 + below
    body = [frame(t, width, height), f'<rect x="20" y="22" width="40" height="40" rx="10" fill="{t["bg"]}" stroke="{t["border"]}"/>',
            icon(project.get("icon", "code"), 29, 31, 22, t["accent"])]
    title, size = fit(project["title"], 18, width - 94, 13)
    if project.get("role"):
        body.append(words(72, 39, title, size, t["text"], 700))
        role, role_size = fit(project["role"], 13, width - 94, 13)
        body.append(words(72, 58, role, role_size, t["accent"], 600))
    else:
        body.append(words(72, 48, title, size, t["text"], 700))
    for index, line in enumerate(wrap(project["blurb"], 14, width - 40, 4 if mobile else 3)):
        body.append(words(20, 90 + index * 20, line, 14, t["muted"]))
    if project.get("proof"):  # something a visitor can check
        body.append(icon("check", 20, 147 + drop, 16, t["success"], 2))
        for row, line in enumerate(wrap(project["proof"], 13, width - 62, 2 if mobile else 1)):
            body.append(words(42, 160 + drop + row * 18, line, 13, t["text"], 600))
    tags = wrap("  ·  ".join(project.get("tags", [])), 13, width - 40, 1)[0]
    body.append(words(20, 187 + below, tags, 13, t["muted"]))
    body.append(f'<line x1="20" y1="{202 + below}" x2="{width - 20}" y2="{202 + below}" stroke="{t["border"]}"/>')
    left, facts = 20.0, []
    if repo:
        if repo["language"]:
            language = wrap(repo["language"], 13, 124, 1)[0]
            body.append(f'<circle cx="{left + 5}" cy="{224 + below}" r="5" fill="{LANGUAGE_COLOURS.get(repo["language"], t["muted"])}"/>'
                        + words(left + 16, 229 + below, language, 13, t["muted"]))
            left += 16 + text_width(language, 13) + 18
            facts.append(repo["language"])
        count = f"{repo['stars']:,}"
        if repo["stars"] and left + 20 + text_width(count, 13) < width - 150:  # never under the button
            body.append(icon("star", left, 216 + below, 15, t["muted"]) + words(left + 20, 229 + below, count, 13, t["muted"]))
            facts.append(f"{repo['stars']:,} stars")
    action = "Live demo" if project.get("demo") else "Source code"
    shade = t["success"] if project.get("demo") else t["accent"]
    pill = text_width(action, 13) + 44
    body.append(f'<rect x="{width - 20 - pill:.1f}" y="{210 + below}" width="{pill:.1f}" height="29" rx="14.5" fill="{t["bg"]}" stroke="{shade}"/>'
                + words(width - 20 - pill + 14, 229.5 + below, action, 13, shade, 700) + icon("arrow", width - 42, 217 + below, 14, shade, 2.2))
    label = f"{project['title']}: {project['blurb']} {project.get('proof', '')}" + (f" ({', '.join(facts)})" if facts else "")
    return svg(width, height, label, "\n".join(body))


def capabilities(config: dict, t: dict, mobile: bool = False) -> str:
    """What I do and with which tools, in one picture: two columns on a computer, one on a phone."""
    width = PHONE if mobile else 850
    columns = 1 if mobile else 2
    gap = 14
    cell = (width - gap * (columns - 1)) / columns
    drawn = []
    for item in config["capabilities"]:
        parts, y = [], 96.0
        for line in wrap(item["text"], 14, cell - 40, 4 if mobile else 3):
            parts.append(("text", y, line))
            y += 20
        y += 14
        left = 20.0
        for tool in item.get("tools", []):
            shown = wrap(tool, 13, cell - 62, 1)[0]
            w = text_width(shown, 13) + 22
            if left + w > cell - 20 and left > 20:
                left, y = 20.0, y + 34
            parts.append(("tool", y, shown, left, w))
            left += w + 8
        drawn.append((item, parts, y + 40))
    body, top = [], 0.0
    for start in range(0, len(drawn), columns):
        row = drawn[start:start + columns]
        tall = max(h for _, _, h in row)
        for index, (item, parts, _) in enumerate(row):
            left = index * (cell + gap)
            title, size = fit(item["title"], 17, cell - 86, 14)
            body.append(f'<g class="in" style="animation-delay:{(start + index) * 0.1:.1f}s">' + frame(t, cell, tall, left, top)
                        + f'<rect x="{left + 20:.1f}" y="{top + 20:.1f}" width="40" height="40" rx="10" fill="{t["bg"]}" stroke="{t["border"]}"/>'
                        + icon(item.get("icon", "code"), left + 29, top + 29, 22, t["accent"]) + words(left + 72, top + 46, title, size, t["text"], 700))
            for part in parts:
                if part[0] == "text":
                    body.append(words(left + 20, top + part[1], part[2], 14, t["muted"]))
                else:
                    _, y, shown, at, w = part
                    body.append(f'<rect x="{left + at:.1f}" y="{top + y - 4:.1f}" width="{w:.1f}" height="27" rx="7" fill="{t["bg"]}" stroke="{t["border"]}"/>'
                                + words(left + at + w / 2, top + y + 14, shown, 13, t["text"], 500, "middle"))
            body.append("</g>")
        top += tall + gap
    height = max(1.0, top - gap)
    label = " ".join(f"{i['title']}: {i['text']} Tools: {', '.join(i.get('tools', []))}." for i in config["capabilities"])
    return svg(width, height, label, "\n".join(body))


def activity(config: dict, data: dict, t: dict, mobile: bool = False) -> str:
    width = PHONE if mobile else 850
    pad = 18 if mobile else 28
    days = data["calendar"]
    weeks = weekly(days, 26 if mobile else 52)
    values = [v for _, v in weeks]
    peak = max(values + [1])
    total, active = sum(c for _, c in days), sum(1 for _, c in days if c)
    best = max([v for _, v in weekly(days)] + [0])
    body = []
    column = (width - 2 * pad) / 3
    for index, (value, caption) in enumerate(((total, "contributions"), (active, "active days"), (best, "best week"))):
        number, size = fit(f"{value:,}", 28, column - 10, 16)
        body.append(words(pad + index * column, 46, number, size, t["text"], 800) + words(pad + index * column, 68, caption, 14, t["muted"]))
    top, bottom = 96.0, 206.0
    left, right = pad, width - pad
    step = (right - left) / max(1, len(weeks) - 1)
    points = [(left + i * step, bottom - (v / peak) * (bottom - top)) for i, v in enumerate(values)]
    line = f"M{points[0][0]:.1f},{points[0][1]:.1f}"
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        middle = (x1 + x2) / 2
        line += f" C{middle:.1f},{y1:.1f} {middle:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"
    for k in range(3):
        gy = top + k * (bottom - top) / 2
        body.append(f'<line x1="{left}" y1="{gy:.1f}" x2="{right}" y2="{gy:.1f}" stroke="{t["border"]}" stroke-opacity="0.6"/>')
    body.append(f'<path d="{line} L{points[-1][0]:.1f},{bottom} L{points[0][0]:.1f},{bottom} Z" fill="{t["accent"]}" fill-opacity="0.14"/>'
                f'<path class="draw" d="{line}" fill="none" stroke="{t["accent"]}" stroke-width="2.5" stroke-linecap="round" pathLength="100"/>')
    shown, last_month = None, ""
    for i, (date, _) in enumerate(weeks):
        month = date[:7]
        if month != last_month:
            last_month = month
            px = left + i * step
            if (shown is None or px - shown >= 52) and px <= right - 26:
                shown = px
                body.append(words(px, 228, dt.date.fromisoformat(date).strftime("%b"), 14, t["muted"]))
    body.append(f'<line x1="{pad}" y1="248" x2="{width - pad}" y2="248" stroke="{t["border"]}"/>')
    body.append(words(pad, 276, "Main language of my repositories", 14, t["text"], 700))
    shares = language_shares(own_repos(data, config["login"]), 5)
    at, span = float(pad), width - 2 * pad
    body.append(f'<clipPath id="bar"><rect x="{pad}" y="290" width="{span}" height="10" rx="5"/></clipPath><g clip-path="url(#bar)">')
    for name, share, _ in shares:
        body.append(f'<rect x="{at:.2f}" y="290" width="{max(0.0, share * span - 2):.2f}" height="10" fill="{LANGUAGE_COLOURS.get(name, t["muted"])}"/>')
        at += share * span
    body.append("</g>")
    cx, cy = float(pad), 326.0
    for name, share, _ in shares:
        text = f"{wrap('Jupyter' if name == 'Jupyter Notebook' else name, 14, 150, 1)[0]} {share * 100:.0f}%"
        w = 18 + text_width(text, 14) + 20
        if cx + w - 20 > width - pad and cx > pad:
            cx, cy = float(pad), cy + 24
        body.append(f'<circle cx="{cx + 5:.1f}" cy="{cy - 5:.1f}" r="5" fill="{LANGUAGE_COLOURS.get(name, t["muted"])}"/>' + words(cx + 16, cy, text, 14, t["muted"]))
        cx += w
    height = cy + 22
    label = (f"Last year: {total:,} contributions on {active:,} active days, best week {best:,}. Main languages: "
             + (", ".join(f"{n} {s * 100:.0f}%" for n, s, _ in shares) or "none yet"))
    return svg(width, height, label, frame(t, width, height) + "\n" + "\n".join(body))


def button(label: str, t: dict, primary: bool = False, symbol: str = "") -> str:
    width = int(text_width(label, 15) + (68 if symbol else 44))
    ink = t["on_accent"] if primary else t["text"]
    fill, edge = (t["accent"], t["accent"]) if primary else (t["surface"], t["border"])
    body = [f'<rect x="0.5" y="0.5" width="{width - 1}" height="39" rx="9" fill="{fill}" stroke="{edge}"/>']
    if symbol:
        body.append(icon(symbol, 17, 11, 18, ink, 2))
    body.append(words((width + (24 if symbol else 0)) / 2, 25.5, label, 15, ink, 700, "middle"))
    return svg(width, 40, label, "".join(body))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "item"


# ---------------------------------------------------------------------------- the page
def picture(name: str, alt: str, width: str = "", phone: bool = False) -> str:
    """Light, dark and (for wide pictures) a layout made for phones."""
    size = f' width="{width}"' if width else ""
    sources = ""
    if phone:
        sources = (f'<source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="assets/{name}-phone-dark.svg">'
                   f'<source media="(max-width: 600px)" srcset="assets/{name}-phone-light.svg">')
    return (f'<picture>{sources}<source media="(prefers-color-scheme: dark)" srcset="assets/{name}-dark.svg">'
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

    def responsive(name: str, draw) -> None:
        both(name, lambda t: draw(t, False))
        both(f"{name}-phone", lambda t: draw(t, True))

    def buttons() -> str:
        parts = []
        for index, link in enumerate(config["links"]):
            name = f"button-{slug(link['label'])}"
            both(name, lambda t, link=link, i=index: button(link["label"], t, i == 0, link.get("icon", "")))
            parts.append(f'<a href="{x(link["url"])}">{picture(name, link["label"])}</a>')
        return "&nbsp;&nbsp;".join(parts)

    responsive("hero", lambda t, phone: hero(config, data, t, phone))
    responsive("capabilities", lambda t, phone: capabilities(config, t, phone))
    responsive("activity", lambda t, phone: activity(config, data, t, phone))

    out = ["<!-- Generated by scripts/build_profile.py from profile.json. Edit profile.json, not this file. -->", "",
           picture("hero", f"{config['name']}: {config['headline']}. {config['statement']}", "100%", True), "", '<p align="center">', buttons(), "</p>", ""]
    out += [str(line) for paragraph in config["about"] for line in (paragraph, "")]

    out += ["## Selected work", "", '<p align="center">']
    rows = []
    for project in config["projects"]:
        repo = by_name.get(project["repo"].lower())
        if repo is None:  # renamed, private or deleted: never link to a page that is not there
            continue
        name = f"project-{slug(project['repo'])}"
        responsive(name, lambda t, phone, p=project, r=repo: project_card(p, r, t, phone))
        out.append(f'<a href="{x(project.get("demo") or repo["url"])}">{picture(name, project["title"] + ": " + project["blurb"], "412", True)}</a>')
        demo = f"[Live demo]({project['demo']})" if project.get("demo") else "—"
        rows.append(f"| **{md(project['title'])}** | [Source]({repo['url']}) | {demo} |")
    out += ["</p>", ""]
    if rows:
        out += ["<details>", "<summary><b>Source code and live demo links</b></summary>", "", "| Project | Code | Demo |", "|---|---|---|", *rows, "", "</details>", ""]

    out += ["## What I build with", "", picture("capabilities", "; ".join(
        f"{c['title']}: {', '.join(c.get('tools', []))}" for c in config["capabilities"]), "100%", True), ""]

    out += ["## Activity", "", picture("activity", "Contributions over the last year and main languages", "100%", True), ""]
    recent = recent_repos(config, data)
    if recent:
        blurbs = {p["repo"].lower(): p["blurb"] for p in config["projects"]}
        out += ["<details>", "<summary><b>Recently worked on</b></summary>", "", "| Repository | About | Language | Updated |", "|---|---|---|---|"]
        for repo in recent:
            text = repo["description"] or blurbs.get(repo["name"].lower(), "")
            about = text[:90].rstrip() + ("…" if len(text) > 90 else "")
            out.append(f"| [**{md(repo['name'])}**]({repo['url']}) | {md(about) or '—'} | {md(repo['language'] or '—')} | {short_date(repo['pushed'])} |")
        out += ["", "</details>", ""]

    out += ["## Get in touch", "", config.get("closing") or "Thanks for visiting.", "", buttons(), "", "---", "",
            "<sub>Rebuilt every day by "
            f'<a href="https://github.com/{login}/{login}/blob/main/scripts/build_profile.py">this repository\'s own script</a>. '
            "No third-party widgets.</sub>", ""]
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
    parser.add_argument("--check-links", action="store_true", help="only report demo links that no longer open")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        if args.check_links:
            config = load_config(args.root / "profile.json")
            broken = check_links(config)
            print(f"{len(broken)} demo link(s) need attention" if broken else "All demo links open")
            return 0  # a report, never a reason to stop the daily refresh
        changed = run(args.root, os.environ.get("GITHUB_TOKEN", ""), args.offline)
    except BuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{len(changed)} file(s) updated" if changed else "Nothing changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
