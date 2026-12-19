# Short answers to GitHub Actions and Claude Code problems

Static site for GitHub Pages: plain HTML, one small stylesheet, no script, no analytics, no external resource.

- `index.html` and one folder per question, each with an `index.html`
- `sitemap.xml`, `robots.txt`, `llms.txt`, an IndexNow key file at the root
- `test/check.py`: the checks. `test/run.sh` runs them, then breaks a copy of the site once per check and requires that check to go red
- `test-fast.sh`: shortcut for `test/run.sh`. Needs only bash and python3.

Run `bash test-fast.sh`. It prints PASS/FAIL lines and exits non-zero on a failure or when no test ran.

MIT license.
