"""Builds the two panels of the profile README that change every day.

    python .github/scripts/build_panels.py --out dist

    contributions.svg   the last six months, one block per day
    stats.svg           account stats, streaks and recently pushed repositories

With METRICS_TOKEN set it reads GitHub's GraphQL API, plus one REST call per
repository for traffic views. Without one it falls back to the public REST API
and the public contributions page, which is enough to work on the design; the
release and view counts need the token and are left out without it.

The other cards (opening, quote, lets-build) never change, so they are plain
files in assets/. The font and pictures in parts/ are embedded into the SVGs,
because an SVG shown through an <img> tag cannot load anything from outside.
"""

import argparse
import base64
import collections
import datetime as dt
import json
import math
import os
import pathlib
import re
import urllib.request

from theme import BG, DIM, LINE, MUTED, ROSE, WHITE, esc

USER = "nishanthsr7-eng"
API = "https://api.github.com"
PARTS = pathlib.Path(__file__).resolve().parent / "parts"

W = 880
PANEL = "#12131a"      # panel fill, shared by every card on the page
EDGE = "#4a4f58"       # panel border
PINK = "#e88a9c"       # large pink areas; ROSE is for small accents

# ── vendored code ─────────────────────────────────────────────────────────────
# GitHub's language stats count every byte in the tree, including third-party
# code that was checked in wholesale. Video_Editor-MCP vendors `auto-subs`
# (its own MIT licence, dated 2023 — before this account existed), and every
# Rust, C++ and TypeScript file in that repository lives inside it. Counting
# them would credit ~1.4 MB of somebody else's work, so only the Python MCP
# tools that are actually authored here are kept.
VENDORED_KEEP = {"Video_Editor-MCP": {"Python"}}

# Markup and build glue are not a repository's main language.
IGNORE_LANGS = {"HTML", "CSS", "SCSS", "Batchfile", "Shell", "Makefile",
                "CMake", "NSIS", "PowerShell", "Dockerfile", "C"}


# ── data ──────────────────────────────────────────────────────────────────────

def _get(url, token=None, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={
        "User-Agent": "profile-panels", "Accept": accept,
        **({"Authorization": "Bearer " + token} if token else {})})
    return urllib.request.urlopen(req, timeout=45).read()


def _traffic_views_14d(token, repo_names):
    """Sum the 14-day view count across repos via the traffic API. This is
    REST-only (no GraphQL equivalent) and needs push access to each repo, so
    it's best-effort: any repo that 403s (no access, traffic disabled, etc.)
    is just skipped rather than failing the whole build.
    """
    total = 0
    for name in repo_names:
        try:
            body = json.loads(_get(
                "%s/repos/%s/%s/traffic/views" % (API, USER, name), token=token))
            total += body.get("count", 0)
        except Exception:
            continue
    return total


def _graphql(token, query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(API + "/graphql", data=body, headers={
        "User-Agent": "profile-panels", "Authorization": "Bearer " + token,
        "Content-Type": "application/json"})
    out = json.loads(urllib.request.urlopen(req, timeout=45).read())
    if "errors" in out:
        # A field the token lacks scope for (e.g. packages needs read:packages)
        # comes back as one entry in "errors" alongside otherwise-complete
        # "data", with that one field set to null. Failing the whole build
        # over one such field would take out both panels, so only a genuinely fatal response (no data at all) raises.
        print("GraphQL returned partial errors:", out["errors"])
        if not out.get("data"):
            raise RuntimeError(out["errors"])
    return out["data"]


GQL = """
query($login:String!,$from:DateTime!,$to:DateTime!){
  user(login:$login){
    createdAt
    repositories(first:100, ownerAffiliations:OWNER, isFork:false, privacy:PUBLIC,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      nodes{
        name stargazerCount isPrivate pushedAt
        releases{ totalCount }
        languages(first:25){ edges{ size node{ name } } }
      }
    }
    contributionsCollection(from:$from,to:$to){
      contributionCalendar{
        totalContributions
        weeks{ contributionDays{ date contributionCount } }
      }
    }
  }
}"""


def _collect_private(token):
    today = dt.date.today()
    u = _graphql(token, GQL, {
        "login": USER,
        "from": (today - dt.timedelta(days=364)).isoformat() + "T00:00:00Z",
        "to": today.isoformat() + "T23:59:59Z"})["user"]
    cal = u["contributionsCollection"]["contributionCalendar"]
    repos = [{"name": r["name"], "stars": r["stargazerCount"], "pushed": r.get("pushedAt"),
              "private": bool(r.get("isPrivate")),
              "releases": (r.get("releases") or {}).get("totalCount", 0),
              "langs": {e["node"]["name"]: e["size"] for e in r["languages"]["edges"]}}
             for r in u["repositories"]["nodes"]]
    return {"created": u["createdAt"][:10], "repos": repos,
            "days": {d["date"]: d["contributionCount"]
                     for w in cal["weeks"] for d in w["contributionDays"]},
            "total": cal["totalContributions"],
            "releases": sum(r["releases"] for r in repos),
            "views": _traffic_views_14d(token, [r["name"] for r in repos])}


def _collect_public():
    """No token: public REST plus the public contributions page."""
    user = json.loads(_get(API + "/users/" + USER))
    repos = [{"name": r["name"], "stars": r["stargazers_count"], "pushed": r.get("pushed_at"),
              "private": bool(r.get("private")),
              "langs": json.loads(_get(r["languages_url"]))}
             for r in json.loads(_get(API + "/users/" + USER + "/repos?per_page=100"))
             if not r["fork"]]

    html = _get("https://github.com/users/" + USER + "/contributions",
                accept="text/html").decode("utf8", "replace")
    dates = {}
    for cell in re.findall(r"<td[^>]*>", html):
        day = re.search(r'data-date="(\d{4}-\d{2}-\d{2})"', cell)
        cid = re.search(r'id="(contribution-day-component-\d+-\d+)"', cell)
        if day and cid:
            dates[cid[1]] = day[1]
    days = {day: 0 for day in dates.values()}
    for cid, tip in re.findall(r'<tool-tip[^>]*for="([^"]+)"[^>]*>([^<]*)</tool-tip>', html):
        m = re.match(r"([\d,]+)\s+contribution", tip.strip())
        if m and cid in dates:
            days[dates[cid]] = int(m[1].replace(",", ""))
    return {"created": user["created_at"][:10], "repos": repos, "days": days,
            "total": sum(days.values()), "releases": None, "views": None}


def collect(token):
    """Return one normalised dict regardless of which source was used."""
    d = _collect_private(token) if token else _collect_public()
    if not d["days"]:
        raise RuntimeError("no contribution data returned")
    d["days"] = {dt.date.fromisoformat(k): v for k, v in sorted(d["days"].items())}
    d["stars"] = sum(r["stars"] for r in d["repos"])

    counts = list(d["days"].values())
    d["active_days"] = sum(1 for v in counts if v)
    d["best_day"] = max(counts)
    run = d["streak_best"] = 0
    for v in counts:
        run = run + 1 if v else 0
        d["streak_best"] = max(d["streak_best"], run)
    d["streak_now"] = run
    return d


# ── drawing helpers ───────────────────────────────────────────────────────────

def _embed(name):
    return base64.b64encode((PARTS / name).read_bytes()).decode()


def _mix(a, b, t):
    """t of colour a over (1 - t) of colour b, as a solid hex."""
    return "#%02x%02x%02x" % tuple(
        round(int(a[i:i + 2], 16) * t + int(b[i:i + 2], 16) * (1 - t)) for i in (1, 3, 5))


def _text(x, y, size, s, fill=MUTED, weight=400, anchor="start"):
    return ('<text x="%.1f" y="%.1f" font-size="%s" font-weight="%d" fill="%s" text-anchor="%s">%s</text>'
            % (x, y, size, weight, fill, anchor, esc(s)))


def _poly(points):
    return "M" + "L".join("%.1f %.1f" % p for p in points) + "Z"


def _rounded(points, r=12):
    """A closed shape through the points, with every corner rounded by r."""
    out = []
    for i, q in enumerate(points):
        def toward(m):
            k = r / math.dist(q, m)
            return q[0] + (m[0] - q[0]) * k, q[1] + (m[1] - q[1]) * k
        a, b = toward(points[i - 1]), toward(points[(i + 1) % len(points)])
        out.append("%s%.1f %.1fQ%s %s %.1f %.1f" % ("L" if i else "M", *a, *q, *b))
    return "".join(out) + "Z"


def _svg(top, height, label, css, body):
    """The shared frame: embedded font, fade-in for text, and a still version
    for visitors who have animations turned off."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 %d %d %d" width="%d" height="%d" '
        'role="img" aria-label="%s"><style>'
        "@font-face{font-family:SG;font-weight:300 700;src:url(data:font/woff2;base64,%s) format('woff2')}"
        "text{font-family:SG,sans-serif}"
        ".in{opacity:0;animation:in .8s ease-out forwards}@keyframes in{to{opacity:1}}%s"
        "@media (prefers-reduced-motion:reduce){*{animation:none!important}"
        ".in{opacity:1!important}.b{transform:none!important}}"
        "</style>%s</svg>"
        % (top, W, height, W, height, esc(label), _embed("space-grotesk.woff2"), css, body))


# ── contributions ─────────────────────────────────────────────────────────────

# Block colour by contributions that day: greys up to white, rose from 25 on.
SHADES = [(1, _mix(WHITE, BG, .27)), (3, _mix(WHITE, BG, .46)), (6, _mix(WHITE, BG, .70)),
          (13, _mix(WHITE, BG, .95)), (25, ROSE)]
FLOOR = _mix(WHITE, BG, .065)
BODY = "#1b2028"


def _light_frames(rise=8, fall=13, loop=165, peak=.24):
    """Keyframes for the light on one block, as separate steps 1/15 s apart."""
    def ease(t):
        return (1 - math.cos(math.pi * t)) / 2
    levels = [ease(i / rise) for i in range(rise)] + [ease(1 - i / fall) for i in range(fall + 1)]
    return "".join("%.3f%%{opacity:%.3f}" % (100 * i / loop, peak * v)
                   for i, v in enumerate(levels)) + "100%{opacity:0}"


_LIGHT = _light_frames()


def build_contributions(d):
    """Six months as isometric blocks, one per day. They rise once, week by
    week; after that a faint light crosses the tops every eleven seconds."""
    end = max(d["days"])
    y, m = (end.year, end.month - 5) if end.month > 5 else (end.year - 1, end.month + 7)
    start = dt.date(y, m, 1)
    pad = (start.weekday() + 1) % 7                       # weeks start on Sunday
    cells = []
    for i in range((end - start).days + 1):
        day = start + dt.timedelta(i)
        cells.append(((i + pad) // 7, (i + pad) % 7, day, d["days"].get(day, 0)))
    weeks = cells[-1][0] + 1
    peak = max(c[3] for c in cells) or 1

    left, right, foot, max_h = 6, 874, .84, 58            # foot leaves the gap between blocks
    hw = (right - left) / (weeks + 7)
    hh = hw * .40
    w, q = hw * foot, hh * foot

    def centre(col, row):
        return left + 7 * hw + (col - row) * hw, 92 + (col + row + 1) * hh

    floor, clips, blocks, months = [], [], [], []
    for col, row, day, _ in cells:
        x, y = centre(col, row)
        floor.append(_poly([(x, y - q), (x + w, y), (x, y + q), (x - w, y)]))
        if day.day == 1:
            x, y = centre(col + (1 if row > 3 else 0), 6)
            months.append(_text(x - hw * .55, y + hh + 13, 12, day.strftime("%b"), DIM, anchor="middle"))

    for col, row, _, v in sorted(cells, key=lambda c: (c[0] + c[1], c[0])):   # back to front
        if not v:
            continue
        x, y = centre(col, row)
        h = max(5, max_h * math.sqrt(v / peak))
        h = min(h, y - q - 58)                            # keep the first weeks inside the frame
        colour = [c for least, c in SHADES if v >= least][-1]
        rose = colour == ROSE
        key = "k%d-%d" % (col, row)
        top = _poly([(x, y - h - q), (x + w, y - h), (x, y - h + q), (x - w, y - h)])
        clips.append('<clipPath id="%s"><path d="%s"/></clipPath>' % (key, _poly(
            [(x - w - 1, y - h - q - 2), (x + w + 1, y - h - q - 2), (x + w + 1, y),
             (x, y + q + .5), (x - w - 1, y)])))
        blocks.append(
            '<g clip-path="url(#%s)"><g class="b" style="--h:%.0fpx;animation-delay:%.2fs">'
            '<path d="%s" fill="%s"/><path d="%s" fill="%s"/><path d="%s" fill="%s"/>'
            '<path class="lt" d="%s" fill="#fff" style="animation-delay:%.2fs"/></g></g>'
            % (key, h + 2 * q, .25 + col * .062 + row * .025,
               _poly([(x - w, y - h), (x, y - h + q), (x, y + q), (x - w, y)]),
               _mix(colour, BODY, .42 if rose else .24),
               _poly([(x, y - h + q), (x + w, y - h), (x + w, y), (x, y + q)]),
               _mix(colour, BG, .28 if rose else .13),
               top, colour, top, 3.4 + col * 2 / 15))

    css = (".b{transform:translateY(var(--h));animation:b .8s cubic-bezier(.16,1,.3,1) forwards}"
           "@keyframes b{to{transform:none}}"
           # Drawn 15 times a second, with every block on the same clock, so that
           # phones redraw the graph a quarter as often as they otherwise would.
           ".lt{opacity:0;animation:lt 11s steps(1,end) infinite}@keyframes lt{%s}" % _LIGHT)
    label = "%d contributions in the last 6 months, on %d days" % (
        sum(c[3] for c in cells), sum(1 for c in cells if c[3]))
    # The heading sits at the foot of assets/opening.svg, beside the shoe.
    return _svg(56, 412, label, css, "<defs>%s</defs>" % "".join(clips)
                + '<path d="%s" fill="%s"/>' % ("".join(floor), FLOOR)
                + "".join(months) + "".join(blocks))


# ── stats ─────────────────────────────────────────────────────────────────────

ICONS = {
    "repo":     '<rect x="2" y="1.5" width="10" height="12" rx="1.5"/><path d="M7 1.5v12"/>',
    "star":     '<path d="M7 1.3 8.8 5l4.1.5-3 2.9.7 4.1L7 10.6 3.4 12.5l.7-4.1-3-2.9L5.2 5Z"/>',
    "release":  '<path d="M1.6 7.4 7 2h5a1 1 0 0 1 1 1v5l-5.4 5.4a1 1 0 0 1-1.4 0L1.6 8.8a1 1 0 0 1 0-1.4Z"/>'
                '<circle cx="10" cy="5" r="1"/>',
    "eye":      '<path d="M1 7s2.3-4.4 6-4.4S13 7 13 7s-2.3 4.4-6 4.4S1 7 1 7Z"/><circle cx="7" cy="7" r="2"/>',
    "pulse":    '<path d="M1 8h2.3l1.4-3.8 2 6.8 1.4-4.6.9 1.6H13"/>',
    "calendar": '<rect x="1.5" y="2.5" width="11" height="10" rx="1.5"/><path d="M1.5 5.5h11"/>'
                '<path d="M4 1v3M10 1v3"/>',
    "flame":    '<path d="M7 13c-2.7 0-4.6-1.7-4.6-4.1 0-1.9 1.1-2.9 1.8-4.4.3.9.8 1.5 1.5 1.5'
                '.2-2.3 1.2-3.6 2.4-4.5-.3 1.5.2 2.7 1.1 3.7 1 1.1 2.1 1.9 2.1 3.7'
                'C11.6 11.3 9.7 13 7 13Z"/>',
}


def _icon(name, x, y, colour):
    return ('<g transform="translate(%.1f,%.1f) scale(1.2)" fill="none" stroke="%s" stroke-width="1.15" '
            'stroke-linecap="round" stroke-linejoin="round">%s</g>' % (x, y, colour, ICONS[name]))


def _fade(i, body):
    return '<g class="in" style="animation-delay:%.2fs">%s</g>' % (.1 + i * .09, body)


def _main_language(repo):
    keep = VENDORED_KEEP.get(repo["name"])
    langs = {k: v for k, v in repo["langs"].items()
             if k not in IGNORE_LANGS and (keep is None or k in keep)} or repo["langs"]
    return max(langs, key=langs.get) if langs else None


def _ago(stamp):
    days = (dt.date.today() - dt.date.fromisoformat(stamp[:10])).days
    if days <= 0:
        return "today"
    n, unit = ((days, "day") if days < 30 else
               (days // 30, "month") if days < 365 else (days // 365, "year"))
    return "%d %s%s ago" % (n, unit, "" if n == 1 else "s")


def _plural(n, one, many=None):
    return one if n == 1 else many or one + "s"


def build_stats(d):
    """Three slanted panels: numbers, the figure, and recent repositories.
    The middle one sits lower, and the figure points up out of it."""
    top, base, drop = 96, 508, '<g transform="translate(-2 30)">'
    shapes = [_rounded(p) for p in (
        [(1, top), (318, top), (290, base), (1, base)],
        [(334, top), (574, top), (546, base), (306, base)],
        [(590, top), (879, top), (879, base), (562, base)])]
    side = '<path d="%s" fill="' + PANEL + '" stroke="' + EDGE + '" stroke-width="1.3"/>'
    o = [side % shapes[0], '%s<path d="%s" fill="%s"/></g>' % (drop, shapes[1], PINK), side % shapes[2]]

    def grid(rows, y0, delay, accent=None):
        for i, (icon, value, label) in enumerate(rows):
            x, y = (28, 160)[i % 2], y0 + (i // 2) * 52
            hot = i == accent
            o.append(_fade(i + delay, _icon(icon, x, y - 10, ROSE if hot else MUTED)
                           + _text(x + 26, y + 2, 17, value, ROSE if hot else WHITE, 600)
                           + _text(x + 26, y + 19, 12, label, DIM)))

    n = len(d["repos"])
    rows = [("repo", n, _plural(n, "repository", "repositories")),
            ("star", d["stars"], _plural(d["stars"], "star")),
            ("release", d["releases"], _plural(d["releases"], "release")),
            ("pulse", d["total"], "contributions"),
            ("calendar", d["created"][:4], "joined"),
            ("eye", d["views"], "views, 14 days")]
    o.append(_text(28, top + 40, 18, "Stats", WHITE, 600))
    grid([(i, "{:,}".format(v) if isinstance(v, int) else v, label)
          for i, v, label in rows if v is not None], top + 82, 0)

    def days(k):
        return "%d %s" % (k, _plural(k, "day"))
    o.append('<path d="M28 %d H282" stroke="%s"/>' % (top + 228, LINE))
    o.append(_text(28, top + 262, 18, "Streaks", WHITE, 600))
    grid([("flame", days(d["streak_best"]), "best"), ("pulse", days(d["streak_now"]), "current"),
          ("calendar", d["active_days"], "active days"), ("star", d["best_day"], "most in a day")],
         top + 304, 6, accent=0)

    # never list a private repository or this profile repository itself
    recent = sorted((r for r in d["repos"] if r["pushed"] and not r["private"]
                     and r["name"].lower() != USER.lower()),
                    key=lambda r: r["pushed"], reverse=True)[:5]
    x = 616
    o.append(_text(x, top + 40, 18, "Recently pushed", WHITE, 600))
    for i, r in enumerate(recent):
        y = top + 82 + i * 68
        name = r["name"] if len(r["name"]) <= 27 else r["name"][:26] + "\u2026"
        meta = " \u00b7 ".join(t for t in (_main_language(r), _ago(r["pushed"])) if t)
        o.append(_fade(i + 3, '<circle cx="%d" cy="%d" r="4" fill="%s"/>' % (x + 4, y - 5, "#5d5b64" if i else ROSE)
                       + _text(x + 20, y, 15, name, WHITE, 500) + _text(x + 20, y + 20, 12, meta, DIM)))
        if i < len(recent) - 1:
            o.append('<path d="M%d %d H852" stroke="%s"/>' % (x + 20, y + 41, LINE))

    # The figure may leave its panel at the top, but not at the sides or foot.
    o.append('<clipPath id="c"><path d="M300 0H590V%dH300z"/><path d="%s"/></clipPath>'
             '%s<image clip-path="url(#c)" x="303.8" y="%.1f" width="272.3" height="492.8" '
             'href="data:image/webp;base64,%s"/></g>'
             % (base - 12, shapes[1], drop, base - 492.8, _embed("figure.webp")))
    o.append('<image x="206" y="7.4" width="62.9" height="132" href="data:image/webp;base64,%s"/>'
             % _embed("cat.webp"))
    return _svg(0, 550, "GitHub stats, streaks and recently pushed repositories", "", "".join(o))


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    args = ap.parse_args()

    token = os.environ.get("METRICS_TOKEN") or os.environ.get("GITHUB_TOKEN")
    print("source:", "graphql" if token else "public (no token)")
    d = collect(token)

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, build in (("contributions", build_contributions), ("stats", build_stats)):
        p = out / (name + ".svg")
        p.write_text(build(d), encoding="utf8")
        print("  %-22s %7d bytes" % (p.name, p.stat().st_size))


if __name__ == "__main__":
    main()
