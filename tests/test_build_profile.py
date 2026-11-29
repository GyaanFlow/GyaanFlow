import copy
import datetime as dt
import html
import json
import re
import shutil
import sys
import tempfile
import unittest
import urllib.request
import xml.dom.minidom
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_profile as b  # noqa: E402

CONFIG = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))


def calendar(days=365, count=lambda i: i % 4):
    start = dt.date(2026, 1, 1)
    return [[(start + dt.timedelta(days=i)).isoformat(), count(i)] for i in range(days)]


def repo(name, **extra):
    base = {"name": name, "url": f"https://github.com/{CONFIG['login']}/{name}", "description": "", "language": "Python", "stars": 1,
            "forks": 0, "fork": False, "archived": False, "pushed": "2026-11-01"}
    return {**base, **extra}


def data():
    return {"user": {"followers": 3, "public_repos": 7}, "repos": [repo(p["repo"]) for p in CONFIG["projects"]] + [repo("fresh", pushed="2026-12-01")],
            "calendar": calendar()}


def workspace(tmp, snapshot=True):
    root = Path(tmp)
    shutil.copy(ROOT / "profile.json", root / "profile.json")
    if snapshot:
        (root / "data").mkdir()
        (root / "data" / "snapshot.json").write_text(json.dumps(data()), encoding="utf-8")
    return root


class Page(unittest.TestCase):
    def test_builds_valid_pictures_that_all_exist(self):
        files = b.build(CONFIG, data())
        b.validate(files)
        self.assertGreater(len(files), 20)
        for path, text in files.items():
            if path.endswith(".svg"):
                xml.dom.minidom.parseString(text.encode("utf-8"))
                self.assertNotRegex(text, r"<script|<foreignObject|href=|url\(http|@import", path)
        readme = files["README.md"]
        self.assertNotRegex(readme, r'(?:src|srcset)="https?://', "pictures must come from this repository")
        for project in CONFIG["projects"]:
            self.assertIn(project["repo"], readme)

    def test_text_from_github_cannot_become_markup(self):
        hostile = 'Look <script>alert(1)</script> [click](https://evil.example) @someone **bold** "quote" & \x07'
        d = data()
        d["repos"] = [repo("fresh", description=hostile, language='<b>&"', pushed="2027-01-01")] + d["repos"][:1]
        files = b.build(CONFIG, d)
        b.validate(files)
        readme = files["README.md"]
        self.assertNotIn("<script>", readme)
        self.assertNotIn("](https://evil.example)", readme)
        self.assertNotIn("@someone", readme)

    def test_a_deleted_or_private_project_is_left_out(self):
        d = data()
        gone = CONFIG["projects"][0]["repo"]
        d["repos"] = [r for r in d["repos"] if r["name"] != gone]
        files = b.build(CONFIG, d)
        b.validate(files)
        self.assertNotIn(f"/{gone})", files["README.md"])
        self.assertFalse(any(gone.lower() in path for path in files))

    def test_no_label_is_cut_short_with_real_numbers(self):
        d = data()
        d["repos"][0]["stars"] = 99_999
        d["calendar"] = calendar(count=lambda i: 40)
        files = b.build(CONFIG, d)
        for path, text in files.items():
            if path.endswith(".svg"):
                self.assertNotIn("…</text>", text, path)  # shorten the text in profile.json if this fails

    def test_long_words_stay_inside_their_box(self):
        self.assertEqual(b.wrap("   ", 13, 376, 1), [""])
        for text in ("word " * 200, "x" * 400, "WWWWWWWWWW " * 30, ""):
            lines = b.wrap(text, 13, 376, 3)
            self.assertLessEqual(len(lines), 3)
            self.assertTrue(all(b.text_width(line, 13) <= 376 for line in lines), lines)

    def test_empty_activity_and_no_repositories_still_build(self):
        d = {"user": {"followers": 0, "public_repos": 0}, "repos": [], "calendar": calendar(count=lambda i: 0)}
        b.validate(b.build(CONFIG, d))


def contrast(first: str, second: str) -> float:
    """The WCAG 2.2 contrast ratio of two colours."""
    def light(colour: str) -> float:
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl

    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Design(unittest.TestCase):
    """The rules in docs/DESIGN.md, checked on every build."""

    @classmethod
    def setUpClass(cls):
        d = data()
        d["calendar"] = calendar(count=lambda i: 25)
        cls.files = b.build(CONFIG, d)
        cls.pictures = {p: t for p, t in cls.files.items() if p.endswith(".svg")}

    def test_text_contrast_is_at_least_4_5_to_1(self):
        for mode, t in b.THEMES.items():
            for ink in ("text", "muted", "accent", "success"):
                for ground in ("bg", "surface"):
                    self.assertGreaterEqual(contrast(t[ink], t[ground]), 4.5, (mode, ink, ground))
            self.assertGreaterEqual(contrast(t["on_accent"], t["accent"]), 4.5, mode)
        allowed = {mode: {t[k] for k in ("text", "muted", "accent", "success", "on_accent")} for mode, t in b.THEMES.items()}
        for path, picture in self.pictures.items():
            mode = path.rsplit("-", 1)[1].removesuffix(".svg")
            used = set(re.findall(r'<text [^>]*fill="(#[0-9a-fA-F]{6})"', picture))
            self.assertLessEqual(used, allowed[mode], path)

    def test_motion_is_short_and_never_repeats(self):
        for path, picture in self.pictures.items():
            self.assertNotRegex(picture, r"infinite|<animate", path)
            longest = max([float(v) for v in re.findall(r"animation:\w+ ([\d.]+)s", picture)] + [0])
            latest = max([float(v) for v in re.findall(r"animation-delay:([\d.]+)s", picture)] + [0.2])
            self.assertLessEqual(longest + latest, 5, path)
            self.assertIn("prefers-reduced-motion", picture)

    def test_text_stays_readable_on_a_computer_and_a_phone(self):
        for path, picture in self.pictures.items():
            width = int(re.search(r'<svg [^>]*width="(\d+)"', picture)[1])
            if "button-" in path:
                shown = width
            elif "-phone-" in path:
                shown = 309  # measured on github.com at a 390 px wide screen
            elif "project-" in path:
                shown = 412
            else:
                shown = 830  # the profile column on a computer
            smallest = min(float(v) for v in re.findall(r'font-size="([\d.]+)"', picture))
            self.assertGreaterEqual(smallest * min(1.0, shown / width), 10.5, (path, smallest))

    def test_no_text_falls_outside_its_picture(self):
        long = copy.deepcopy(CONFIG)
        long["name"], long["headline"] = "A Very Long Name Indeed " * 3, "A long headline about many things " * 3
        long["statement"] = "A statement that goes on and on about the work. " * 6
        for item in long["capabilities"]:
            item["text"], item["tools"] = item["text"] * 3, item["tools"] * 3
        d = data()
        d["calendar"] = calendar(count=lambda i: 10_000)
        for config, d in ((CONFIG, data()), (long, d)):
            for path, picture in b.build(config, d).items():
                if not path.endswith(".svg"):
                    continue
                width, height = (float(v) for v in re.search(r'<svg [^>]*width="(\d+)" height="(\d+)"', picture).groups())
                plain = re.sub(r'<g transform="translate[^>]*>.*?</g>', "", picture)  # icons use their own coordinates
                for left, baseline, size, anchor, text in re.findall(
                        r'<text x="([\d.]+)" y="([\d.]+)" font-size="([\d.]+)"[^>]*?(?:text-anchor="(\w+)")?>([^<]*)</text>', plain):
                    wide = b.text_width(html.unescape(text), float(size))
                    start = float(left) - (wide / 2 if anchor == "middle" else 0)
                    self.assertLessEqual(float(baseline) + float(size) * 0.25, height, (path, text))
                    self.assertGreaterEqual(start, 0, (path, text))
                    self.assertLessEqual(start + wide, width + 1, (path, text))

    def test_wide_pictures_have_a_phone_layout(self):
        readme = self.files["README.md"]
        for name in ("hero", "capabilities", "activity", f"project-{b.slug(CONFIG['projects'][0]['repo'])}"):
            for mode in ("light", "dark"):
                self.assertIn(f"assets/{name}-phone-{mode}.svg", readme)
        self.assertLess(readme.index(f"## Selected work"), readme.index("## What I build with"))


class Numbers(unittest.TestCase):
    def test_dates_and_missing_descriptions_in_the_recent_table(self):
        self.assertEqual(b.short_date("2026-11-29"), "29 Nov 2026")
        self.assertEqual(b.short_date(""), "—")
        d = data()
        featured = CONFIG["projects"][0]
        d["repos"] = [repo(featured["repo"], pushed="2030-01-01")]
        self.assertIn(featured["blurb"][:30], b.build(CONFIG, d)["README.md"].split("Recently worked on")[1])

    def test_weeks_end_with_the_newest_day(self):
        days = calendar(15, count=lambda i: 1)
        self.assertEqual([v for _, v in b.weekly(days)], [1, 7, 7])
        self.assertEqual(len(b.weekly(calendar(371))), 52)

    def test_forks_and_the_profile_repository_do_not_count(self):
        d = data()
        d["repos"] += [repo("forked", fork=True, stars=999), repo(CONFIG["login"], stars=999)]
        names = {r["name"] for r in b.own_repos(d, CONFIG["login"])}
        self.assertFalse({"forked", CONFIG["login"]} & names)

    def test_languages_add_up_and_small_ones_are_grouped(self):
        shares = b.language_shares([repo(str(i), language=f"L{i % 9}") for i in range(40)])
        self.assertEqual(len(shares), 6)
        self.assertEqual(shares[-1][0], "Other")
        self.assertAlmostEqual(sum(s for _, s, _ in shares), 1)

    def test_hidden_and_archived_repositories_are_not_listed_as_recent(self):
        d = data()
        d["repos"] += [repo("tds-ga2-q1", pushed="2030-01-01"), repo("old", archived=True, pushed="2030-01-01")]
        names = [r["name"] for r in b.recent_repos(CONFIG, d)]
        self.assertEqual(names[0], "fresh")
        self.assertNotIn("tds-ga2-q1", names)
        self.assertNotIn("old", names)


class Fetching(unittest.TestCase):
    def test_graphql_and_public_page_give_the_same_shape(self):
        days = calendar()
        weeks = [{"contributionDays": [{"date": d, "contributionCount": c} for d, c in days[i:i + 7]]} for i in range(0, len(days), 7)]
        reply = {"data": {"user": {"contributionsCollection": {"contributionCalendar": {"weeks": weeks}}}}}
        self.assertEqual(b.get_calendar("someone", "token", lambda *a, **k: json.dumps(reply).encode()), days)
        cells = "".join(f'<td tabindex="0" data-date="{d}" id="contribution-day-component-0-{i}" class="x"></td>'
                        f'<tool-tip id="t{i}" for="contribution-day-component-0-{i}">{f"{c:,}" if c else "No"} contributions on a day.</tool-tip>'
                        for i, (d, c) in enumerate(days))
        self.assertEqual(b.get_calendar("someone", "", lambda *a, **k: cells.encode()), days)
        refused = b'{"errors": [{"message": "no access"}]}'
        fallback = lambda url, *a, **k: refused if url.endswith("/graphql") else cells.encode()
        self.assertEqual(b.get_calendar("someone", "token", fallback), days)
        with self.assertRaises(b.BuildError):
            b.get_calendar("someone", "", lambda *a, **k: b"<html>changed layout</html>")
        with self.assertRaises(b.BuildError):
            b.get_calendar("someone", "token", lambda *a, **k: b'{"errors": [{"message": "rate limited"}]}')

    def test_only_really_broken_demo_links_are_reported(self):
        demos = sorted(p["demo"] for p in CONFIG["projects"] if p.get("demo"))
        for status, broken in ((200, False), (303, False), (403, False), (429, False), (404, True), (410, True), (503, True), (0, True)):
            said = []
            found = b.check_links(CONFIG, lambda url: status, said.append)
            self.assertEqual((len(found), len(said)), (len(demos), len(demos)) if broken else (0, 0), status)

        def gone(request, timeout):
            self.assertIsNone(request.get_header("Authorization"))
            raise urllib.error.HTTPError(request.full_url, 404, "gone", {}, None)

        with mock.patch.object(urllib.request, "urlopen", gone):
            self.assertEqual(b.link_status("https://example.invalid/x"), 404)

    def test_the_token_goes_only_to_the_github_api(self):
        seen = []

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, limit):
                return b"{}"

        def opened(request, timeout):
            seen.append((request.full_url, request.get_header("Authorization")))
            return Reply()

        with mock.patch.object(urllib.request, "urlopen", opened):
            b.fetch("https://api.github.com/users/x", "secret")
            b.fetch("https://github.com/users/x/contributions", "secret")
            b.fetch("https://api.github.com.evil.example/x", "secret")
        self.assertEqual([auth for _, auth in seen], ["Bearer secret", None, None])


class Robustness(unittest.TestCase):
    def failing(self, *args, **kwargs):
        raise b.BuildError("GitHub is down")

    def test_an_outage_keeps_the_last_good_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            self.assertTrue(b.run(root, offline=True))
            before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            said = []
            self.assertEqual(b.run(root, get=self.failing, say=said.append), [])
            self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, before)
            self.assertEqual(len(said), 3)

    def test_nothing_is_written_when_there_is_no_data_at_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp, snapshot=False)
            with self.assertRaises(b.BuildError):
                b.run(root, get=self.failing, say=lambda text: None)
            self.assertEqual([p.name for p in root.rglob("*")], ["profile.json"])

    def test_unused_pictures_are_removed_and_a_second_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = workspace(tmp)
            b.run(root, offline=True)
            (root / "assets" / "project-old-dark.svg").write_text("<svg/>", encoding="utf-8")
            self.assertEqual(b.run(root, offline=True), ["assets/project-old-dark.svg (removed)"])
            self.assertEqual(b.run(root, offline=True), [])
            self.assertEqual(list(root.rglob("*.part")), [])

    def test_mistakes_in_the_settings_are_explained(self):
        breakers = (lambda c: c.update(login="bad name"), lambda c: c.pop("about"), lambda c: c["links"][0].update(url="javascript:alert(1)"),
                    lambda c: c["projects"][0].update(demo='https://x"><script>'), lambda c: c["projects"].append(c["projects"][0]),
                    lambda c: c["projects"][0].pop("blurb"), lambda c: c["recent"].update(count="five"), lambda c: c.pop("statement"),
                    lambda c: c["links"].append(dict(c["links"][0])), lambda c: c.update(about=[1]), lambda c: c["projects"].append("name"),
                    lambda c: c.update(status=5), lambda c: c["capabilities"].append({"title": "x"}),
                    lambda c: c["capabilities"].append(dict(c["capabilities"][0])), lambda c: c["capabilities"][0].update(tools="Python"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            for breaker in breakers:
                config = copy.deepcopy(CONFIG)
                breaker(config)
                path.write_text(json.dumps(config), encoding="utf-8")
                with self.assertRaises(b.BuildError):
                    b.load_config(path)
            path.write_text("{ not json", encoding="utf-8")
            with self.assertRaises(b.BuildError):
                b.load_config(path)


if __name__ == "__main__":
    unittest.main()
