# Looking after this profile

The front page (`README.md`) and every picture in `assets/` are **generated**. Edit `profile.json`; never edit the
generated files by hand (the next run would replace your change).

## Change something

| I want to | Edit in `profile.json` |
|---|---|
| greeting, headline, rotating lines, about text | `greeting`, `headline`, `typing`, `about` |
| the pills in the banner (remove "Open to opportunities" when you are not) | `badges` |
| the three "what I do" cards | `focus`: `title`, `text`, `icon` |
| the closing message | `closing` |
| add or remove a button | `links` (https addresses only; optional `icon`) |
| add, remove or reorder a featured project | `projects`: `repo`, `title`, `blurb`, `tags`, optional `demo`, `role`, `icon` |
| icons you can use | globe, robot, network, face, book, briefcase, code, chart, star, repo, people, pulse |
| change skills | `toolbox` |
| change "Recently worked on" | `recent.count`, `recent.hide` (patterns such as `tds-ga*`) |

Commit the change on GitHub: the **Update profile** workflow tests it and rebuilds the page within a minute or two.
Stars, forks, languages, followers and activity update by themselves every day.

## Preview on your computer

```bash
python -m unittest discover -s tests -v
python scripts/build_profile.py            # with fresh public data
python scripts/build_profile.py --offline  # from data/snapshot.json, no network
```

Python 3.10 or newer, no packages to install.

## Why it should keep working

- No third-party image or statistics services: nothing external can rate-limit, change or disappear.
- If GitHub's data cannot be read, the last saved data is used. If the page cannot be built completely, nothing is
  written, so the profile keeps its last good version.
- Only one outside action (`actions/checkout`); Dependabot proposes updates for it monthly.
- A renamed, deleted or private project is left out instead of showing a broken link.

## If something goes wrong

| Symptom | Do |
|---|---|
| The workflow fails at "Test" or "Build" | open the run: the error names the setting in `profile.json` that is wrong |
| `warning: ... using the saved copy` | GitHub was briefly unavailable; the next run catches up |
| Numbers stopped updating | **Actions** tab: GitHub pauses schedules in repositories with no activity for 60 days; select **Enable workflow** |
| The push step is refused | **Settings → Actions → General → Workflow permissions**: choose **Read and write permissions** |
| Pictures look old | GitHub caches images for a short while; reload later |

## Never put here

Email addresses, phone numbers, roll numbers, keys or tokens: this repository is public.
