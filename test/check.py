#!/usr/bin/env python3
"""Checks for the static site. Standard library only.

python3 test/check.py [--root DIR]   run every check on the site, PASS/FAIL lines
python3 test/check.py --selftest     break a copy of the site on purpose, once per
                                     check, and require that exact check to go red
Exit code: 0 only if every line is PASS and at least one test ran.
"""
import datetime
import html.parser
import json
import os
import re
import shutil
import sys
import tempfile
from urllib.parse import urlparse

BASE = "https://benjiidelpech-ctrl.github.io"
VIA = "?via=cc-site"
OUR = "https://github.com/benjiidelpech-ctrl/"
SLUGS = [
    "skipped-required-checks",
    "claude-code-says-done-without-tests",
    "claude-code-weakens-tests",
    "flaky-jobs-rerun-same-commit",
    "commits-pushed-after-merge",
]
VOID = {"meta", "link", "br", "hr", "img", "input", "source", "wbr", "col"}


def _w(*parts):
    return "".join(parts)


# Terms that must never appear (built from pieces so this file does not hold them).
FORBIDDEN = [
    _w("us", "ine"), _w("alert", "-immo"), _w("alert", "_immo"), _w("alert", "immo"),
    _w("orf", "evre"), _w("orf", "\u00e8vre"), _w("del", "pech"), _w("benja", "min"),
    _w("g", "mail"), _w("agent", "ctl"), _w("ouv", "rier"), _w("an", "don"),
    _w("pra", "ts"), _w("dossier", "-immo"), _w("/Us", "ers/"),
    "affiliate", "sponsor", "referral", "pricing", "price", "discount", "coupon",
    "checkout", "purchase", "paypal", "stripe", "subscribe", "buy now",
]
FORBIDDEN_RE = re.compile("|".join(re.escape(t) for t in FORBIDDEN), re.I)
MONEY_RE = re.compile(r"[$\u20ac\u00a3]\s?\d|\d\s?[$\u20ac\u00a3]|\b(?:usd|eur|chf)\b", re.I)
SECRET_RE = re.compile(
    _w("gh", "p_") + r"[A-Za-z0-9]{20,}|" + _w("github", "_pat_") + "|" + _w("gh", "o_") + r"[A-Za-z0-9]{20,}|"
    + _w("s", "k-") + r"[A-Za-z0-9]{20,}|" + _w("AK", "IA") + r"[0-9A-Z]{16}|"
    + _w("-----", "BEGIN") + r" [A-Z ]*" + _w("PRI", "VATE KEY") + "-----|" + _w("xo", "x") + r"[baprs]-", re.I)
EMAIL_RE = re.compile(r"(?<![\w.%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
OWN_HANDLE = "benjiidelpech-ctrl"


class Page(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.errors = [], []
        self.h1, self.title, self.meta, self.links, self.res = [], "", [], [], []
        self.scripts, self.jsonld, self.canonical = 0, [], []
        self.main_text, self.has_viewport, self.lang = [], False, None
        self._cur = None
        self._in_main = 0
        self._ld = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag not in VOID:
            self.stack.append(tag)
        if tag == "html":
            self.lang = a.get("lang")
        if tag == "script":
            if a.get("type") == "application/ld+json":
                self._ld = []
            else:
                self.scripts += 1
        if tag == "main":
            self._in_main += 1
        if tag == "meta":
            self.meta.append(a)
            if a.get("name") == "viewport":
                self.has_viewport = True
        if tag == "link":
            if a.get("rel") == "canonical":
                self.canonical.append(a.get("href"))
            else:
                self.res.append(a.get("href"))
        if tag == "a" and a.get("href") is not None:
            self.links.append(a["href"])
        if tag in ("img", "iframe", "source", "video", "audio", "embed", "object"):
            self.res.append(a.get("src") or a.get("data"))
        if tag in ("h1", "title"):
            self._cur = tag
            if tag == "h1":
                self.h1.append("")
        if "style" in a and "url(" in a["style"].lower():
            self.res.append(a["style"])

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append("unexpected </%s> (open: %s)" % (tag, self.stack[-1:] or "none"))
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        self.stack.pop()
        if tag == "script" and self._ld is not None:
            self.jsonld.append("".join(self._ld))
            self._ld = None
        if tag == "main":
            self._in_main -= 1
        if tag in ("h1", "title"):
            self._cur = None

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._cur == "h1":
            self.h1[-1] += data
        elif self._cur == "title":
            self.title += data
        if self._in_main > 0 and self.stack and self.stack[-1] not in ("script", "style"):
            self.main_text.append(data)


def parse(path):
    p = Page()
    with open(path, encoding="utf-8") as f:
        p.feed(f.read())
    p.close()
    if p.stack:
        p.errors.append("unclosed tags: %s" % p.stack)
    return p


def page_files(root):
    out = {"/": os.path.join(root, "index.html")}
    for s in SLUGS:
        out["/%s/" % s] = os.path.join(root, s, "index.html")
    return out


def url_of(route):
    return BASE + route


def desc_of(p):
    for m in p.meta:
        if m.get("name") == "description":
            return (m.get("content") or "").strip()
    return ""


def og_of(p):
    return {m.get("property"): m.get("content") for m in p.meta if m.get("property", "").startswith("og:")}


def all_files(root):
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x != ".git"]
        for f in fs:
            yield os.path.join(d, f)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# ---------------------------------------------------------------- checks
# Each check takes the site root and returns a list of error strings (empty = PASS).

def c_files_present(root):
    err = [r for r, f in page_files(root).items() if not os.path.isfile(f)]
    err = ["missing page " + r for r in err]
    for n in ("sitemap.xml", "robots.txt", "llms.txt", ".nojekyll", "LICENSE", "README.md", "style.css"):
        if not os.path.isfile(os.path.join(root, n)):
            err.append("missing " + n)
    return err


def _pages(root):
    return {r: parse(f) for r, f in page_files(root).items() if os.path.isfile(f)}


def c_html_wellformed(root):
    err = []
    for r, p in _pages(root).items():
        err += ["%s: %s" % (r, e) for e in p.errors]
        raw = read(page_files(root)[r])
        if not raw.lstrip().lower().startswith("<!doctype html>"):
            err.append(r + ": no doctype")
        if p.lang != "en":
            err.append(r + ": html lang is not en")
        if not p.has_viewport:
            err.append(r + ": no viewport meta")
    return err


def c_single_h1(root):
    return ["%s: %d h1" % (r, len(p.h1)) for r, p in _pages(root).items() if len(p.h1) != 1 or not p.h1[0].strip()]


def c_unique_titles(root):
    seen, err = {}, []
    for r, p in _pages(root).items():
        t = " ".join(p.title.split())
        if not t:
            err.append(r + ": empty title")
        if t in seen:
            err.append("%s: same title as %s" % (r, seen[t]))
        seen[t] = r
    return err


def c_unique_descriptions(root):
    seen, err = {}, []
    for r, p in _pages(root).items():
        d = desc_of(p)
        if not d:
            err.append(r + ": empty description")
        elif not 50 <= len(d) <= 200:
            err.append("%s: description length %d (want 50-200)" % (r, len(d)))
        if d in seen:
            err.append("%s: same description as %s" % (r, seen[d]))
        seen[d] = r
    return err


def c_question_is_title(root):
    err = []
    for r, p in _pages(root).items():
        if r == "/":
            continue
        h = " ".join(p.h1[0].split()) if p.h1 else ""
        if not h.endswith("?"):
            err.append(r + ": h1 is not a question")
        if h not in " ".join(p.title.split()):
            err.append(r + ": title does not contain the h1")
    return err


def c_canonical(root):
    err = []
    for r, p in _pages(root).items():
        if p.canonical != [url_of(r)]:
            err.append("%s: canonical %s, expected %s" % (r, p.canonical, url_of(r)))
    return err


def c_open_graph(root):
    err = []
    for r, p in _pages(root).items():
        og = og_of(p)
        for k in ("og:title", "og:description", "og:url", "og:type", "og:site_name"):
            if not og.get(k):
                err.append("%s: missing %s" % (r, k))
        if og.get("og:url") != url_of(r):
            err.append("%s: og:url %s" % (r, og.get("og:url")))
        if og.get("og:description") != desc_of(p):
            err.append(r + ": og:description differs from description")
    return err


def _jsonld(p, r):
    err, docs = [], []
    if not p.jsonld:
        return ([] if r == "/" else ["%s: no JSON-LD" % r]), docs
    for raw in p.jsonld:
        try:
            docs.append(json.loads(raw))
        except ValueError as e:
            err.append("%s: JSON-LD does not parse (%s)" % (r, e))
    return err, docs


def c_jsonld(root):
    err = []
    today = datetime.date.today().isoformat()
    for r, p in _pages(root).items():
        e, docs = _jsonld(p, r)
        err += e
        text = " ".join(p.jsonld).lower()
        for bad in ("aggregaterating", "\"review\"", "\"offers\"", "\"price", "ratingvalue"):
            if bad in text:
                err.append("%s: JSON-LD has %s" % (r, bad))
        if r == "/":
            continue
        types = {d.get("@type"): d for d in docs if isinstance(d, dict)}
        art, bc = types.get("TechArticle"), types.get("BreadcrumbList")
        if not art:
            err.append(r + ": no TechArticle")
        else:
            if art.get("url") != url_of(r):
                err.append("%s: TechArticle url %s" % (r, art.get("url")))
            if (art.get("mainEntityOfPage") or {}).get("@id") != url_of(r):
                err.append(r + ": mainEntityOfPage @id mismatch")
            if " ".join(art.get("headline", "").split()) != " ".join(p.h1[0].split()):
                err.append(r + ": headline differs from h1")
            if art.get("description") != desc_of(p):
                err.append(r + ": TechArticle description differs from meta description")
            for k in ("datePublished", "dateModified"):
                v = art.get(k, "")
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v or ""):
                    err.append("%s: %s not a date" % (r, k))
                elif v > today:
                    err.append("%s: %s is in the future" % (r, k))
        if not bc:
            err.append(r + ": no BreadcrumbList")
        else:
            items = bc.get("itemListElement", [])
            if [i.get("position") for i in items] != [1, 2]:
                err.append(r + ": breadcrumb positions")
            elif items[0].get("item") != BASE + "/" or items[1].get("item") != url_of(r):
                err.append(r + ": breadcrumb addresses")
    return err


def _sitemap_urls(root):
    txt = read(os.path.join(root, "sitemap.xml"))
    return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", txt)


def c_sitemap(root):
    if not os.path.isfile(os.path.join(root, "sitemap.xml")):
        return ["no sitemap.xml"]
    locs = _sitemap_urls(root)
    want = {url_of(r) for r in page_files(root)}
    err = ["page not in sitemap: " + u for u in sorted(want - set(locs))]
    err += ["sitemap entry without page: " + u for u in sorted(set(locs) - want)]
    if len(locs) != len(set(locs)):
        err.append("duplicate sitemap entry")
    return err


def c_internal_links(root):
    err = []
    pages = _pages(root)
    for r, p in pages.items():
        for h in p.links:
            u = urlparse(h)
            if u.scheme in ("http", "https"):
                if u.netloc == "benjiidelpech-ctrl.github.io":
                    err.append("%s: absolute own link %s (use a root-relative one)" % (r, h))
                continue
            if u.scheme:
                err.append("%s: unsupported scheme in %s" % (r, h))
                continue
            target = u.path or r
            if not target.startswith("/"):
                err.append("%s: relative link %s (use /path/)" % (r, h))
                continue
            f = os.path.join(root, target.lstrip("/"))
            if target.endswith("/"):
                f = os.path.join(f, "index.html")
            if not os.path.isfile(f):
                err.append("%s: broken link %s" % (r, h))
                continue
            if u.fragment and f.endswith(".html"):
                if 'id="%s"' % u.fragment not in read(f):
                    err.append("%s: missing anchor %s" % (r, h))
    return err


def c_no_script_no_external(root):
    err = []
    for r, p in _pages(root).items():
        if p.scripts:
            err.append("%s: %d script tag(s)" % (r, p.scripts))
        for s in p.res:
            if s and re.search(r"https?:|//", s) or (s and "url(" in s.lower()):
                err.append("%s: external resource %s" % (r, s))
        raw = read(page_files(root)[r])
        if re.search(r"\son[a-z]+\s*=", raw, re.I):
            err.append(r + ": inline event handler")
        if "<style" in raw.lower():
            err.append(r + ": inline style block (use style.css)")
    css = os.path.join(root, "style.css")
    if os.path.isfile(css):
        t = read(css)
        if re.search(r"@import|url\(|https?:", t, re.I):
            err.append("style.css: import, url() or external address")
        if len(t.splitlines()) > 150:
            err.append("style.css: not short (>150 lines)")
    for a in ("analytics", "gtag", "googletagmanager", "plausible", "matomo", "posthog", "fonts.googleapis"):
        for f in all_files(root):
            if "/test/" in f:
                continue
            if f.endswith((".html", ".css", ".txt", ".xml")) and a in read(f).lower():
                err.append("%s mentions %s" % (os.path.relpath(f, root), a))
    return err


def c_forbidden_terms(root):
    err = []
    for f in all_files(root):
        rel = os.path.relpath(f, root)
        if rel.startswith("test/"):
            continue  # the test files name the forbidden terms on purpose
        try:
            t = read(f)
        except OSError:
            continue
        t = t.replace(OWN_HANDLE, "")
        for rx, label in ((FORBIDDEN_RE, "forbidden term"), (MONEY_RE, "money sign"),
                          (SECRET_RE, "secret pattern"), (EMAIL_RE, "e-mail address")):
            m = rx.search(t)
            if m:
                err.append("%s: %s" % (rel, label))
    return err


def c_via_param(root):
    err = []
    rx = re.compile(r"https://github\.com/%s[^\s\"'<>)]*" % re.escape(OWN_HANDLE))
    n = 0
    for f in all_files(root):
        rel = os.path.relpath(f, root)
        if rel.startswith("test/") or rel in ("LICENSE",):
            continue
        for m in rx.finditer(read(f)):
            n += 1
            u = m.group(0).rstrip(".,;")
            if not re.fullmatch(r"https://github\.com/%s/[A-Za-z0-9._-]+\?via=cc-site" % re.escape(OWN_HANDLE), u):
                err.append("%s: link without exact ?via=cc-site: %s" % (rel, u))
    if n == 0:
        err.append("no link to our repositories at all")
    return err


def c_indexnow_key(root):
    keys = [f for f in os.listdir(root) if re.fullmatch(r"[0-9a-f]{32}\.txt", f)]
    if len(keys) != 1:
        return ["expected exactly one <32 hex>.txt at the root, found %d" % len(keys)]
    body = read(os.path.join(root, keys[0]))
    if body.strip() != keys[0][:-4] or body != keys[0][:-4] + "\n":
        return ["key file content differs from its name"]
    return []


def c_robots_open(root):
    p = os.path.join(root, "robots.txt")
    if not os.path.isfile(p):
        return ["no robots.txt"]
    t = read(p)
    err = []
    if re.search(r"^\s*Disallow:\s*\S", t, re.M):
        err.append("robots.txt disallows something")
    if not re.search(r"^User-agent:\s*\*", t, re.M | re.I):
        err.append("robots.txt has no User-agent: *")
    if BASE + "/sitemap.xml" not in t:
        err.append("robots.txt does not name the sitemap")
    return err


def c_llms_txt(root):
    p = os.path.join(root, "llms.txt")
    if not os.path.isfile(p):
        return ["no llms.txt"]
    t = read(p)
    err = []
    if len(t.splitlines()) > 30:
        err.append("llms.txt is not short")
    if not t.startswith("# "):
        err.append("llms.txt does not start with a title")
    for r in page_files(root):
        if url_of(r) not in t:
            err.append("llms.txt misses " + url_of(r))
    return err


def c_word_count(root):
    err = []
    for r, p in _pages(root).items():
        if r == "/":
            continue
        n = len(" ".join(p.main_text).split())
        if not 400 <= n <= 900:
            err.append("%s: %d words (want 400-900)" % (r, n))
    return err


def c_index_lists_questions(root):
    pages = _pages(root)
    if "/" not in pages:
        return ["no home page"]
    links = set(pages["/"].links)
    return ["home does not link /%s/" % s for s in SLUGS if "/%s/" % s not in links]


def c_page_structure(root):
    want = ["quick-check", "tool", "limits", "alternatives", "sources"]
    err = []
    for r, f in page_files(root).items():
        if r == "/" or not os.path.isfile(f):
            continue
        raw = read(f)
        for i in want:
            if 'id="%s"' % i not in raw:
                err.append("%s: missing section %s" % (r, i))
        if 'name="color-scheme"' not in raw:
            err.append(r + ": no color-scheme meta")
    css = os.path.join(root, "style.css")
    if os.path.isfile(css) and "prefers-color-scheme: dark" not in read(css):
        err.append("style.css: no dark mode")
    if os.path.isfile(css) and "max-width" not in read(css):
        err.append("style.css: no max-width (phone layout)")
    return err


def c_date_modified_is_updated(root):
    err = []
    for r, f in page_files(root).items():
        if r == "/" or not os.path.isfile(f):
            continue
        raw = read(f)
        shown = re.findall(r'<p class="meta">Updated (\d{4}-\d{2}-\d{2})</p>', raw)
        if len(shown) != 1:
            err.append("%s: expected one visible 'Updated' date, found %d" % (r, len(shown)))
            continue
        mods = set()
        for blk in parse(f).jsonld:
            try:
                d = json.loads(blk)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("@type") == "TechArticle":
                mods.add(d.get("dateModified"))
        if mods != {shown[0]}:
            err.append("%s: dateModified %s differs from visible Updated %s" % (r, sorted(map(str, mods)), shown[0]))
    return err


def c_license(root):
    p = os.path.join(root, "LICENSE")
    if not os.path.isfile(p):
        return ["no LICENSE"]
    t = read(p)
    err = []
    if "MIT License" not in t or "Permission is hereby granted" not in t:
        err.append("LICENSE is not MIT")
    if "Copyright (c) 2026 benjiidelpech-ctrl" not in t:
        err.append("LICENSE holder is not benjiidelpech-ctrl")
    return err


def c_shown_fields_requested(root):
    """A shown `gh ... --json a,b` output holds only the requested fields, whole (no placeholder)."""
    err = []
    for r, f in page_files(root).items():
        if r == "/" or not os.path.isfile(f):
            continue
        for block in re.findall(r"<pre><code>(.*?)</code></pre>", read(f), re.S):
            lines = html.unescape(block).split("\n")
            m = re.search(r"--json[ =](\S+)", lines[0]) if lines else None
            if not m or "--jq" in lines[0] or " -q " in lines[0]:
                continue
            asked = set(m.group(1).split(","))
            out = "\n".join(lines[1:]).strip()
            if "..." in out:
                err.append("%s: output of '%s' has a placeholder" % (r, lines[0][:50]))
                continue
            try:
                data = json.loads(out)
            except ValueError:
                err.append("%s: output of '%s' is not whole JSON" % (r, lines[0][:50]))
                continue
            for item in (data if isinstance(data, list) else [data]):
                extra = set(item) - asked if isinstance(item, dict) else set()
                if extra:
                    err.append("%s: output has fields not asked by --json: %s" % (r, sorted(extra)))
    return err


TOOL_BLOCK_RE = re.compile(r"^(gh lucky-green|gh late-commits|gh did-it-run|bash gh-did-it-run|== 1\.|# 1\. )")


def _fixtures(root):
    d = os.path.join(root, "test", "fixtures")
    if not os.path.isdir(d):
        return {}
    return {n: read(os.path.join(d, n)).rstrip("\n") for n in sorted(os.listdir(d)) if n.endswith(".txt")}


def _pre_blocks(path):
    return [html.unescape(b).rstrip("\n") for b in re.findall(r"<pre><code>(.*?)</code></pre>", read(path), re.S)]


def c_tool_output_matches_fixture(root):
    """A pasted tool output is the recorded raw output, byte for byte, and each recording is shown."""
    fx = _fixtures(root)
    err = []
    if not fx:
        return ["no recorded outputs in test/fixtures"]
    shown = set()
    for r, f in page_files(root).items():
        if r == "/" or not os.path.isfile(f):
            continue
        for b in _pre_blocks(f):
            if not TOOL_BLOCK_RE.match(b):
                continue
            if b in fx.values():
                shown.add(b)
            else:
                err.append("%s: pasted output of '%s' matches no recording" % (r, b.split("\n")[0][:50]))
    for n, v in fx.items():
        if v not in shown:
            err.append("recording %s is not shown on any page" % n)
    return err


def c_announced_version_matches_recording(root):
    """The version a page announces for a tool is the one its recorded --version printed."""
    d = os.path.join(root, "test", "fixtures")
    err = []
    if not os.path.isdir(d):
        return ["no recorded outputs in test/fixtures"]
    for n in sorted(os.listdir(d)):
        if not n.endswith(".version"):
            continue
        repo = n[: -len(".version")]
        m = re.fullmatch(r"\S+ (\d+\.\d+\.\d+)\s*", read(os.path.join(d, n)))
        if not m:
            err.append("%s: not '<name> X.Y.Z'" % n)
            continue
        hit = False
        for r, f in page_files(root).items():
            if r == "/" or not os.path.isfile(f) or (OUR + repo + VIA) not in read(f):
                continue
            hit = True
            said = re.findall(r"\bversion (\d+\.\d+\.\d+)", " ".join(parse(f).main_text))
            if said != [m.group(1)]:
                err.append("%s: announces version %s, recording says %s" % (r, said, m.group(1)))
        if not hit:
            err.append("%s: no page links this tool" % n)
    return err


def c_own_urls_resolve(root):
    """Own addresses outside the page links (llms.txt, robots.txt, stylesheet) point to real files."""
    err = []
    urls = []
    for n in ("llms.txt", "robots.txt"):
        p = os.path.join(root, n)
        if os.path.isfile(p):
            urls += [(n, u) for u in re.findall(re.escape(BASE) + r"[^\s)>\"]*", read(p))]
    for r, f in page_files(root).items():
        if os.path.isfile(f):
            urls += [(r, h) for h in parse(f).res if h and h.startswith("/")]
    for src, u in urls:
        path = urlparse(u).path or "/"
        f = os.path.join(root, path.lstrip("/"))
        if path.endswith("/"):
            f = os.path.join(f, "index.html")
        if not os.path.isfile(f):
            err.append("%s: %s points to no file" % (src, u))
    return err


def _linked_tools(root):
    """{page: [repo, ...]} for every page that links one of our tools with the tracking parameter."""
    out = {}
    for r, f in page_files(root).items():
        if r == "/" or not os.path.isfile(f):
            continue
        out[r] = sorted(set(re.findall(re.escape(OUR) + r"([A-Za-z0-9._-]+)" + re.escape(VIA), read(f))))
    return out


def c_every_tool_recorded(root):
    """A tool a page presents has a recorded output and a recorded version, so neither can drift unseen."""
    d = os.path.join(root, "test", "fixtures")
    names = os.listdir(d) if os.path.isdir(d) else []
    err = []
    for r, repos in _linked_tools(root).items():
        for repo in repos:
            if repo + ".version" not in names:
                err.append("%s: no recorded version for %s" % (r, repo))
            if not any(n.startswith(repo + ".") and n.endswith(".txt") for n in names):
                err.append("%s: no recorded output for %s" % (r, repo))
    return err


def _codes_text(path):
    m = re.search(r"<main.*?</main>", read(path), re.S)
    out = []
    for line in (m.group(0) if m else "").split("\n"):
        text = html.unescape(re.sub(r"<[^>]+>", "", line))
        if re.search(r"Exit codes?\b", text):
            out.append(text)
    return " ".join(out)


def c_exit_codes_listed(root):
    """The page that documents a tool lists every exit code the tool documents."""
    err = []
    for slug, codes in EXIT_CODES.items():
        f = os.path.join(root, slug, "index.html")
        if not os.path.isfile(f):
            continue
        said = {int(n) for n in re.findall(r"(?<![\w.-])(\d+)(?![\w.-])", _codes_text(f))}
        missing = [c for c in codes if c not in said]
        if missing:
            err.append("/%s/: exit code line misses %s" % (slug, missing))
    return err


def c_home_and_llms_say_the_same(root):
    """The one-sentence answer of a page is the same text in index.html and in llms.txt."""
    home, llms = read(os.path.join(root, "index.html")), read(os.path.join(root, "llms.txt"))
    err = []
    for slug in SLUGS:
        a = re.search(r'<a href="/%s/">.*?</a><br>(.*?)</li>' % re.escape(slug), home, re.S)
        b = re.search(r"\]\(%s/%s/\): (.*)" % (re.escape(BASE), re.escape(slug)), llms)
        if not a or not b:
            err.append("/%s/: sentence missing in %s" % (slug, "index.html" if not a else "llms.txt"))
        elif html.unescape(a.group(1)).strip() != b.group(1).strip():
            err.append("/%s/: index.html and llms.txt say different things" % slug)
    return err


def c_published_not_after_modified(root):
    err = []
    for r, p in _pages(root).items():
        if r == "/":
            continue
        _, docs = _jsonld(p, r)
        art = {d.get("@type"): d for d in docs if isinstance(d, dict)}.get("TechArticle") or {}
        a, b = art.get("datePublished", ""), art.get("dateModified", "")
        if a and b and a > b:
            err.append("%s: datePublished %s is after dateModified %s" % (r, a, b))
    return err


def _prose(raw):
    m = re.search(r"<main.*?</main>", raw, re.S)
    s = m.group(0) if m else raw
    s = re.sub(r"<(pre|code|script|style)\b.*?</\1>", "X", s, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", s))


PUNCT_BAD = re.compile(r",\.|\.,|,,|(?<!\.)\.\.(?!\.)|[ \t]+[,.]")


def c_no_doubled_punctuation(root):
    err = []
    for r, p in _pages(root).items():
        for m in PUNCT_BAD.finditer(_prose(read(os.path.join(root, r.lstrip("/"), "index.html")))):
            txt = _prose(read(os.path.join(root, r.lstrip("/"), "index.html")))
            err.append("%s: punctuation %r near %r" % (r, m.group(0), txt[max(0, m.start() - 25):m.end() + 15]))
    return err


EXIT_CODES = {SLUGS[0]: (0, 1, 2), SLUGS[3]: (0, 1, 2, 3, 64), SLUGS[4]: (0, 1, 2, 64)}


CHECKS = [
    ("files_present", c_files_present),
    ("html_wellformed", c_html_wellformed),
    ("single_h1", c_single_h1),
    ("titles_unique_nonempty", c_unique_titles),
    ("descriptions_unique_nonempty", c_unique_descriptions),
    ("h1_is_the_question", c_question_is_title),
    ("canonical_is_page_address", c_canonical),
    ("open_graph", c_open_graph),
    ("jsonld_parses_and_matches", c_jsonld),
    ("sitemap_both_ways", c_sitemap),
    ("internal_links_valid", c_internal_links),
    ("no_script_no_external_resource", c_no_script_no_external),
    ("no_forbidden_term", c_forbidden_terms),
    ("via_cc_site_on_our_repos", c_via_param),
    ("indexnow_key_consistent", c_indexnow_key),
    ("robots_open", c_robots_open),
    ("llms_txt_short", c_llms_txt),
    ("word_count_400_900", c_word_count),
    ("home_lists_all_questions", c_index_lists_questions),
    ("page_structure_and_theme", c_page_structure),
    ("license_mit", c_license),
    ("date_modified_is_visible_updated", c_date_modified_is_updated),
    ("shown_fields_are_requested_by_json", c_shown_fields_requested),
    ("tool_output_matches_fixture", c_tool_output_matches_fixture),
    ("announced_version_matches_recording", c_announced_version_matches_recording),
    ("own_urls_resolve", c_own_urls_resolve),
    ("published_not_after_modified", c_published_not_after_modified),
    ("no_doubled_punctuation", c_no_doubled_punctuation),
    ("every_tool_recorded", c_every_tool_recorded),
    ("exit_codes_listed", c_exit_codes_listed),
    ("home_and_llms_say_the_same", c_home_and_llms_say_the_same),
]


def run(root):
    return {name: fn(root) for name, fn in CHECKS}


# ---------------------------------------------------------------- self test
def _sub(path, old, new, count=1):
    t = read(path)
    if old not in t:
        raise AssertionError("mutation anchor not found in %s: %r" % (path, old))
    with open(path, "w", encoding="utf-8") as f:
        f.write(t.replace(old, new, count))


def _first(root):
    return os.path.join(root, SLUGS[0], "index.html")


def _flaky(root):
    return os.path.join(root, SLUGS[3], "index.html")


def _second(root):
    return os.path.join(root, SLUGS[1], "index.html")


def _key(root):
    return [f for f in os.listdir(root) if re.fullmatch(r"[0-9a-f]{32}\.txt", f)][0]


def _rm(path):
    os.remove(path)


MUTATIONS = {
    "files_present": lambda r: _rm(os.path.join(r, ".nojekyll")),
    "html_wellformed": lambda r: _sub(_first(r), "</main>", ""),
    "single_h1": lambda r: _sub(_first(r), "</main>", "<h1>second</h1></main>"),
    "titles_unique_nonempty": lambda r: _sub(_second(r), re.search(r"<title>.*?</title>", read(_second(r))).group(0),
                                             re.search(r"<title>.*?</title>", read(_first(r))).group(0)),
    "descriptions_unique_nonempty": lambda r: _sub(_second(r), 'name="description" content="', 'name="description" content="" data-x="'),
    "h1_is_the_question": lambda r: _sub(_first(r), "?</h1>", "</h1>"),
    "canonical_is_page_address": lambda r: _sub(_first(r), 'rel="canonical" href="' + BASE, 'rel="canonical" href="' + BASE + "/x"),
    "open_graph": lambda r: _sub(_first(r), 'property="og:url"', 'property="og:uri"'),
    "jsonld_parses_and_matches": lambda r: _sub(_first(r), '"@type": "TechArticle"', '"@type": "TechArticle",,'),
    "sitemap_both_ways": lambda r: _sub(os.path.join(r, "sitemap.xml"), "<loc>" + BASE + "/" + SLUGS[2] + "/</loc>", "<loc>" + BASE + "/ghost/</loc>"),
    "internal_links_valid": lambda r: _sub(_first(r), 'href="/"', 'href="/nowhere/"'),
    "no_script_no_external_resource": lambda r: _sub(_first(r), "</main>", '<script>1</script></main>'),
    "no_forbidden_term": lambda r: _sub(_first(r), "</main>", "<p>" + _w("us", "ine") + "</p></main>"),
    "via_cc_site_on_our_repos": lambda r: _sub(_first(r), OUR + "gh-did-it-run" + VIA, OUR + "gh-did-it-run"),
    "indexnow_key_consistent": lambda r: _sub(os.path.join(r, _key(r)), _key(r)[:-4], "0" * 32),
    "robots_open": lambda r: _sub(os.path.join(r, "robots.txt"), "User-agent: *", "User-agent: *\nDisallow: /"),
    "llms_txt_short": lambda r: _sub(os.path.join(r, "llms.txt"), "# ", "x ", 1),
    "word_count_400_900": lambda r: _sub(_first(r), "</main>", "<p>" + "word " * 1000 + "</p></main>"),
    "home_lists_all_questions": lambda r: _sub(os.path.join(r, "index.html"), 'href="/%s/"' % SLUGS[1], 'href="/"'),
    "page_structure_and_theme": lambda r: _sub(os.path.join(r, "style.css"), "prefers-color-scheme: dark", "prefers-color-scheme: nope"),
    "date_modified_is_visible_updated": lambda r: _sub(_first(r), '<p class="meta">Updated 2026-12-19</p>', '<p class="meta">Updated 2026-12-18</p>'),
    "license_mit": lambda r: _sub(os.path.join(r, "LICENSE"), "Permission is hereby granted", "Nothing is granted"),
    "shown_fields_are_requested_by_json": lambda r: _sub(_flaky(r), "&quot;attempt&quot;:3,", "&quot;attempt&quot;:3,&quot;headSha&quot;:&quot;x&quot;,"),
    "tool_output_matches_fixture": lambda r: _sub(_flaky(r), "1 job, 2.9 min lost", "1 job, 2.8 min lost"),
    "announced_version_matches_recording": lambda r: _sub(_flaky(r), "(version ", "(version 9."),
    "own_urls_resolve": lambda r: _sub(os.path.join(r, "llms.txt"), BASE + "/" + SLUGS[0] + "/", BASE + "/ghost-page/"),
    "published_not_after_modified": lambda r: _sub(_first(r), '"dateModified": "2026-12-19"', '"dateModified": "2026-12-18"'),
    "every_tool_recorded": lambda r: _rm(os.path.join(r, "test", "fixtures", "proof-gate.version")),
    "exit_codes_listed": lambda r: _sub(_flaky(r), ", and 64 an invalid option value", ", and 65 an invalid option value"),
    "home_and_llms_say_the_same": lambda r: _sub(os.path.join(r, "llms.txt"), "Commits pushed to a branch after", "Commits pushed to a branch, sometimes, after"),
    "no_doubled_punctuation": lambda r: _sub(_first(r), "</main>", "<p>wrong,. here</p></main>"),
}
# Extra red cases for the same checks (a second, different way to break them).
EXTRA = [
    ("no_forbidden_term", lambda r: _sub(_second(r), "</main>", "<p>cost: $5</p></main>")),
    ("no_script_no_external_resource", lambda r: _sub(_first(r), '<link rel="stylesheet" href="/style.css">',
                                                    '<link rel="stylesheet" href="https://cdn.example.org/a.css">')),
    ("via_cc_site_on_our_repos", lambda r: _sub(_second(r), VIA + '"', '?via=other"')),
    ("canonical_is_page_address", lambda r: _sub(_second(r), 'rel="canonical" href="' + BASE + "/" + SLUGS[1] + '/"',
                                               'rel="canonical" href="' + BASE + "/" + SLUGS[0] + '/"')),
    ("jsonld_parses_and_matches", lambda r: _sub(_second(r), '"url": "' + BASE + "/" + SLUGS[1] + '/"', '"url": "' + BASE + '/other/"')),
    ("shown_fields_are_requested_by_json", lambda r: _sub(_flaky(r), "[{&quot;attempt&quot;:3", "[{...}, {&quot;attempt&quot;:3")),
    ("sitemap_both_ways", lambda r: _sub(os.path.join(r, "sitemap.xml"), "<url>", "<url><loc>" + BASE + "/extra/</loc></url><url>")),
]


def selftest(root):
    results = []
    cases = [(n, MUTATIONS[n]) for n, _ in CHECKS] + EXTRA
    for name, mut in cases:
        tmp = tempfile.mkdtemp(prefix="site-red-")
        try:
            work = os.path.join(tmp, "site")
            shutil.copytree(root, work, ignore=shutil.ignore_patterns(".git"))
            base = run(work)
            if base[name]:
                results.append((name, False, "site already red before the break: %s" % base[name][:1]))
                continue
            mut(work)
            after = run(work)
            ok = bool(after[name])
            results.append((name, ok, "red as expected: %s" % (after[name][0][:90] if ok else "stayed green")))
        except Exception as e:  # a broken mutation must not look like a pass
            results.append((name, False, "mutation failed: %s" % e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return results


def main(argv):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if "--root" in argv:
        root = os.path.abspath(argv[argv.index("--root") + 1])
    ok = n = 0
    if "--selftest" in argv:
        for name, good, msg in selftest(root):
            n += 1
            print("%s red-case %s: %s" % ("PASS" if good else "FAIL", name, msg))
            ok += good
    else:
        for name, errs in run(root).items():
            n += 1
            if errs:
                print("FAIL %s: %s" % (name, "; ".join(errs[:4]) + (" (+%d more)" % (len(errs) - 4) if len(errs) > 4 else "")))
            else:
                ok += 1
                print("PASS %s" % name)
    print("%d/%d passed" % (ok, n))
    return 0 if n > 0 and ok == n else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
