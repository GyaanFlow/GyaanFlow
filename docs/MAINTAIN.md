# Looking after this profile

The front page (`README.md`) and every picture in `assets/` are **generated**. Edit `profile.json`; never edit the
generated files by hand (the next run would replace your change).

## Change something

| I want to | Edit in `profile.json` |
|---|---|
| name line, one-sentence statement, about paragraphs | `headline`, `statement`, `about` |
| the status chip in the banner (delete it when you are not looking) | `status` |
| the closing sentence | `closing` |
| add, remove or reorder buttons (the first one is highlighted) | `links` (https addresses only; optional `icon`) |
| add, remove or reorder projects | `projects`: `repo`, `title`, `blurb`, `tags`, `proof`, optional `demo`, `role`, `icon` |
| what you build and with which tools | `capabilities`: `title`, `text`, `tools`, `icon` |
| change "Recently worked on" | `recent.count`, `recent.hide` (patterns such as `tds-ga*`) |
| icons you can use | globe, robot, network, face, book, briefcase, code, rocket, check, star, people, arrow |

Why the page looks as it does: [DESIGN.md](DESIGN.md).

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
| A run warns "demo link may be broken" | open the link; wake or redeploy the app, or remove its `demo` and `proof` |
| Numbers stopped updating | **Actions** tab: GitHub pauses schedules in repositories with no activity for 60 days; select **Enable workflow** |
| The push step is refused | **Settings → Actions → General → Workflow permissions**: choose **Read and write permissions** |
| Pictures look old | GitHub caches images for a short while; reload later |

## Never put here

Email addresses, phone numbers, roll numbers, keys or tokens: this repository is public.
