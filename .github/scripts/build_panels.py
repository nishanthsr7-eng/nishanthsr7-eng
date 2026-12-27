"""Builds the three panels of the profile README that change every day.

    python .github/scripts/build_panels.py --out dist

    profile.svg         the name card, with the last six months under it
    activity.svg        commits by hour of the day, and languages by share of code
    stats.svg           account stats, streaks and recently pushed repositories

With METRICS_TOKEN set it reads GitHub's GraphQL API, plus one REST call per
repository for traffic views. Without one it falls back to the public REST API
and the public contributions page, which is enough to work on the design; the
release and view counts need the token and are left out without it.

The other cards (quote, lets-build) never change, so they are plain files in
assets/. The font and pictures in parts/ are embedded into the SVGs,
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

IST = dt.timedelta(hours=5, minutes=30)      # commit times are shown in India time

W = 880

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
        # over one such field would take out every panel, so
        # only a genuinely fatal response (no data at all) raises.
        print("GraphQL returned partial errors:", out["errors"])
        if not out.get("data"):
            raise RuntimeError(out["errors"])
    return out["data"]


GQL = """
query($login:String!,$from:DateTime!,$to:DateTime!,$since:GitTimestamp!){
  user(login:$login){
    createdAt
    repositories(first:100, ownerAffiliations:OWNER, isFork:false, privacy:PUBLIC,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      nodes{
        name stargazerCount isPrivate pushedAt
        releases{ totalCount }
        languages(first:25){ edges{ size node{ name } } }
        defaultBranchRef{ target{ ... on Commit{
          history(first:100, since:$since){ ...commits } } } }
      }
    }
    contributionsCollection(from:$from,to:$to){
      contributionCalendar{
        totalContributions
        weeks{ contributionDays{ date contributionCount } }
      }
    }
  }
}
fragment commits on CommitHistoryConnection{
  pageInfo{ hasNextPage endCursor }
  nodes{ committedDate author{ user{ login } } }
}"""

GQL_MORE = """
query($login:String!,$name:String!,$since:GitTimestamp!,$after:String!){
  repository(owner:$login,name:$name){
    defaultBranchRef{ target{ ... on Commit{
      history(first:100, since:$since, after:$after){
        pageInfo{ hasNextPage endCursor }
        nodes{ committedDate author{ user{ login } } }
      } } } }
  }
}"""


def _history(repo):
    return ((repo.get("defaultBranchRef") or {}).get("target") or {}).get("history")


def _commit_times(token, repos, since):
    """When every commit of the last year was made, in the public projects.
    Commits by other people, and this profile repository, do not count."""
    times = []
    for repo in repos:
        if repo["name"].lower() == USER.lower() or repo.get("isPrivate"):
            continue
        page = _history(repo)
        while page:
            for c in page["nodes"]:
                who = ((c.get("author") or {}).get("user") or {}).get("login")
                if who is None or who.lower() == USER.lower():
                    times.append(c["committedDate"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            more = _graphql(token, GQL_MORE, {"login": USER, "name": repo["name"], "since": since,
                                              "after": page["pageInfo"]["endCursor"]})
            page = _history(more.get("repository") or {})
    return times


def _collect_private(token):
    today = dt.date.today()
    since = (today - dt.timedelta(days=364)).isoformat() + "T00:00:00Z"
    u = _graphql(token, GQL, {
        "login": USER, "since": since,
        "from": since,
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
            "commits": _commit_times(token, u["repositories"]["nodes"], since),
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

    since = (dt.date.today() - dt.timedelta(days=364)).isoformat() + "T00:00:00Z"
    commits = []
    for r in repos:                                       # the newest hundred of each are enough to design with
        if r["name"].lower() != USER.lower():
            commits += [c["commit"]["committer"]["date"] for c in json.loads(_get(
                "%s/repos/%s/%s/commits?author=%s&since=%s&per_page=100" % (API, USER, r["name"], USER, since)))]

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
            "total": sum(days.values()), "commits": commits, "releases": None, "views": None}


def collect(token):
    """Return one normalised dict regardless of which source was used."""
    d = _collect_private(token) if token else _collect_public()
    if not d["days"]:
        raise RuntimeError("no contribution data returned")
    d["days"] = {dt.date.fromisoformat(k): v for k, v in sorted(d["days"].items())}
    d["stars"] = sum(r["stars"] for r in d["repos"])

    d["hours"] = [0] * 24
    for stamp in d["commits"]:
        d["hours"][(dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) + IST).hour] += 1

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


def _svg(top, height, label, css, body):
    """The shared frame: embedded font, fade-in for text, and a still version
    for visitors who have animations turned off."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 %d %d %d" width="%d" height="%d" '
        'role="img" aria-label="%s"><style>'
        "@font-face{font-family:SG;font-weight:300 700;src:url(data:font/woff2;base64,%s) format('woff2')}"
        "text{font-family:SG,sans-serif}"
        ".in{opacity:0;animation:in .9s ease-in-out .2s forwards}@keyframes in{to{opacity:1}}%s"
        "@media (prefers-reduced-motion:reduce){*{animation:none!important}"
        ".in{opacity:1!important}}"
        "</style>%s</svg>"
        % (top, W, height, W, height, esc(label), _embed("space-grotesk.woff2"), css, body))


# ── opening and contributions ─────────────────────────────────────────────────

def _opening(samples):
    """Name card: the name as wide as the card, with the figure sitting in front
    of it. Its foot hangs down into the empty corner of the graph, which is why
    both share one picture. The letters are outlines of the page's own font
    (parts/name-letters.svg); the lines behind them are a picture.

    The outlines draw themselves, then the letters turn solid one after another
    and grow their depth."""
    def line(y, size, weight, colour, delay, s):
        return ('<text class="in" style="animation-delay:%.2fs" x="40" y="%d" font-size="%s" font-weight="%d" '
                'fill="%s" letter-spacing=".2">%s</text>' % (delay, y, size, weight, colour, s))
    letters = re.search(r"<svg[^>]*>(.*)</svg>", (PARTS / "name-letters.svg").read_text(encoding="utf8"), re.S)[1]
    letters = letters.replace('<path id="g', '<path pathLength="100" id="g')
    outlines = []

    def build(m):
        """One letter: its face first, then its side in four steps, nearest first."""
        i, place, uses = int(m[2]), m[1], re.findall(r"<use [^>]*/>", m[0])
        start = SOLID + .06 + i * .085
        outlines.append('<g %s><use class="ol" style="animation-delay:%.2fs" href="#g%d" fill="none" stroke="%s" '
                        'stroke-width="1.6"/></g>' % (place, SOLID - .8 + i * .06, i, WHITE))
        parts = [uses[k:k + 3] for k in range(0, len(uses) - 1, 3)]
        return "<g %s>%s%s</g>" % (place, "".join(
            '<g class="on" style="animation-delay:%.2fs">%s</g>' % (start + .08 + (len(parts) - k) * .07, "".join(part))
            for k, part in enumerate(parts)), '<g class="on" style="animation-delay:%.2fs">%s</g>' % (start, uses[-1]))
    letters = re.sub(r'<g><g (transform="[^"]*")><use href="#g(\d)".*?</g></g>', build, letters)
    letters += "".join(outlines)

    # Browsers prepare each kind of shape the first time it is painted, which would
    # stall the motion. So one of each is painted during the still half second at the
    # start: solid behind the picture of the card, and once more all but clear.
    place = re.search(r'transform="[^"]*"', letters)[0]
    samples = "<g %s>%s</g>%s" % (place, "".join(
        '<use href="#g%d" x="4" y="3" fill="#5c5f63"/><use href="#g%d" fill="url(#l)"/>'
        '<use href="#g%d" fill="none" stroke="%s" stroke-width="1.6" stroke-dasharray="100" stroke-dashoffset="50"/>'
        % (i, i, i, WHITE) for i in (0, 2, 4)), samples)
    warm = '<g class="ws">%s</g>' % samples
    clear = "".join('<g class="wm">%s</g>' % part for part in re.findall(r"<(?:use|path|ellipse)[^>]*/>", samples))
    clear = "<g %s>%s</g>" % (place, clear)
    return (
        '<clipPath id="card"><rect x="1" y="70" width="878" height="246" rx="16"/></clipPath>'
        '<g clip-path="url(#card)">%s<image y="70" width="880" height="246" href="data:image/webp;base64,%s"/>'
        '%s</g>'
        '<rect x="1" y="70" width="878" height="246" rx="16" fill="none" stroke="%s" stroke-width="1.4"/>'
        '<image x="458.9" y="-20.5" width="326.9" height="490.3" href="data:image/webp;base64,%s"/>'
        % (warm, _embed("name-lines.webp"), letters + clear, LINE, _embed("opening-figure.webp"))
        + line(266, 20, 500, WHITE, SOLID + .45, 'ML Engineer<tspan dx="10" fill="%s">\u00b7</tspan>'
               '<tspan dx="10">Creative Developer</tspan>' % DIM)
        + line(293, 15, 400, MUTED, SOLID + .6, "Bengaluru, India"))


# Block colour by contributions that day: two greys, the page's pink
# from 25 on. Height shows the rest.
SHADES = [(1, _mix(WHITE, BG, .34)), (6, _mix(WHITE, BG, .78)), (25, ROSE)]
SOLID = 1.35           # when the first letter turns solid, in seconds; the rest follows it
OPENING = (
    ".ol{opacity:0;stroke-dasharray:100;animation:ol 2.4s ease-in-out both}"
    "@keyframes ol{0%{opacity:1;stroke-dashoffset:100}48%{opacity:1;stroke-dashoffset:0}75%{opacity:1;stroke-dashoffset:0}100%{opacity:0;stroke-dashoffset:0}}"
    # quick, but running on for a second: a change shorter than a frame can be missed
    ".on{animation:on 1s linear both}@keyframes on{from{opacity:0}7%,to{opacity:1}}"
    ".dr{animation:dr .62s both}"
    "@keyframes dr{0%{opacity:0;transform:translateY(-54px);animation-timing-function:cubic-bezier(.5,0,.9,.6)}"
    "20%{opacity:1}55%{transform:none;animation-timing-function:ease-out}"
    "75%{transform:translateY(-5px);animation-timing-function:ease-in}100%{transform:none}}"
    ".wm{opacity:0;animation:wm .5s linear}@keyframes wm{from,to{opacity:.003}}"
    ".ws{opacity:0;animation:ws .5s linear}@keyframes ws{from,to{opacity:1}}")

FLOOR = _mix(WHITE, BG, .065)
BODY = "#1b2028"


def build_profile(d):
    """The opening, then six months as isometric blocks, one per day.

    The blocks drop in as one wave, a diagonal at a time, and the days in pink
    land last. Browsers redraw the whole picture for every frame, about 30 times
    a second, so what moves is short, moves as whole groups, and then rests."""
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

    left, right, foot, max_h = 6, 874, .84, 46            # foot leaves the gap between blocks
    hw = (right - left) / (weeks + 7)
    hh = hw * .36
    w, q = hw * foot, hh * foot

    def centre(col, row):
        return left + 7 * hw + (col - row) * hw, 366 + (col + row + 1) * hh

    floor, months = [], []
    drops = []                                            # [diagonal or None for a pink day, delay, blocks]
    landed = SOLID + 2.1                                  # the wave starts, crosses the graph, and settles
    last = max(c[0] + c[1] for c in cells) or 1
    pink = sorted((c for c in cells if c[3] >= SHADES[-1][0]), key=lambda c: -c[3])[:4]
    pink.sort(key=lambda c: c[0] + c[1])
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
        h = min(h, y - q - 326)                           # keep the first weeks clear of the card
        colour = [c for least, c in SHADES if v >= least][-1]
        tone = [c for _, c in SHADES].index(colour)
        star = next((i for i, c in enumerate(pink) if c[:2] == (col, row)), None)
        if star is not None:
            drops.append([None, landed + star * .16, []])
        elif not drops or drops[-1][0] != col + row:
            drops.append([col + row, SOLID + .45 + (col + row) / last * 1.3, []])
        band = drops[-1][2]
        if tone:                                          # brighter days cast a soft light around their top
            band.append('<ellipse cx="%.1f" cy="%.1f" rx="%.1f" ry="%.1f" fill="url(#halo%d)"/>'
                        % (x, y - h, w * 1.45, q * 1.8, tone))
        band.append('<path d="%s" fill="%s"/><path d="%s" fill="%s"/><path d="%s" fill="url(#top%d)"/>' % (
            _poly([(x - w, y - h), (x, y - h + q), (x, y + q), (x - w, y)]), _mix(BODY, BG, .6),
            _poly([(x, y - h + q), (x + w, y - h), (x + w, y), (x, y + q)]), _mix(BODY, BG, .9),
            _poly([(x, y - h - q), (x + w, y - h), (x, y - h + q), (x - w, y - h)]), tone))

    # One dark body for every block; only the top glows, from its middle outwards.
    tops = "".join('<radialGradient id="top%d"><stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/></radialGradient>'
                   '<radialGradient id="halo%d"><stop offset="0" stop-color="%s" stop-opacity="%s"/><stop offset="1" stop-color="%s" stop-opacity="0"/></radialGradient>'
                   % (i, c, _mix(c, BODY, .72 if i == 2 else .55), i, c, ".34" if i == 2 else ".15", c) for i, (_, c) in enumerate(SHADES))
    # one block of each colour, moved up behind the name card
    first = drops[:1] + [d for d in drops if "#top1)" in "".join(d[2])][:1] + [d for d in drops if d[0] is None][:1]
    samples = '<g transform="translate(0 -230)">%s</g>' % "".join("".join(d[2]) for d in first)
    label = "%d contributions in the last 6 months, on %d days" % (
        sum(c[3] for c in cells), sum(1 for c in cells if c[3]))
    label = "Nishanth S, ML Engineer and Creative Developer, Bengaluru, India. " + label
    return _svg(3, 695, label, OPENING, "<defs>%s</defs>" % tops + _opening(samples)
                + '<path d="%s" fill="%s"/>' % ("".join(floor), FLOOR)
                + "".join(months) + "".join(
                    '<g class="dr" style="animation-delay:%.2fs">%s</g>' % (delay, "".join(blocks))
                    for _, delay, blocks in drops))


# ── hours and languages ───────────────────────────────────────────────────────

def _hours(hours, y):
    """A stack of small slanted blocks for every hour. One block is one commit,
    until the busiest hour has more than fit; then one block stands for several."""
    peak, most = max(hours), 23
    per = -(-peak // most)
    base, step, wide, first = y + 158, 4.6, 24, hours.index(peak)

    def centre(h):
        return 40 + 800 / 24 * (h + .5)

    def clock(h):
        return "%d %s" % ((h - 1) % 12 + 1, "am" if h < 12 else "pm")

    out = [_text(40, y + 22, 17, "Through the day", WHITE, 600),
           _text(40, y + 42, 13, "Each block is %s, India time"
                 % ("one commit" if per == 1 else "%d commits" % per), DIM)]
    layers = [{} for _ in range(-(-peak // per))]         # stacked up one layer after another
    for h, n in enumerate(hours):
        x = centre(h) - wide / 2
        colour = ROSE if n == peak else SHADES[1][1] if n >= peak / 2 else SHADES[0][1]
        for i in range(-(-n // per)):
            layers[i].setdefault(colour, []).append("M%.1f %.1fh%dl-1 %.1fh-%dz" % (
                x + 1, base - (i + 1) * step + 1.2, wide, step - 1.2, wide))
    for i, layer in enumerate(layers):
        out.append('<g class="on" style="animation-delay:%.2fs">%s</g>' % (.4 + i * .055, "".join(
            '<path d="%s" fill="%s"/>' % ("".join(blocks), colour) for colour, blocks in layer.items())))
    for h in sorted({h for h in (0, 4, 8, 12, 16, 20, 23) if abs(h - first) > 1} | {first}):
        out.append(_text(centre(h), base + 20, 12, clock(h), WHITE if h == first else DIM,
                         600 if h == first else 400, "middle"))
    return "".join(out)


def _languages(sizes, y):
    """One thin slanted bar split by share of the code, and a key under it. Up to
    three languages with at least 3% each; the rest is one part called Other."""
    total = sum(sizes.values())
    rows = [(name, n / total) for name, n in sizes.most_common(3) if n / total >= .03]
    rest = 1 - sum(share for _, share in rows)
    if rest > .004:
        rows.append(("Other", rest))
    raw = [100 * share for _, share in rows]              # whole percentages that add up to 100
    pct = [int(v) for v in raw]
    for i in sorted(range(len(raw)), key=lambda i: pct[i] - raw[i])[:100 - sum(pct)]:
        pct[i] += 1

    tones = [SHADES[1][1], SHADES[0][1], _mix(WHITE, BG, .19), _mix(WHITE, BG, .11)]
    top, high, slant, gap = y + 58, 10, 4, 3
    room = 800 - slant - gap * (len(rows) - 1)
    out = [_text(40, y + 20, 17, "Languages", WHITE, 600), _text(40, y + 40, 13, "Share of the code", DIM)]
    x = key = 40
    for i, ((name, share), p) in enumerate(zip(rows, pct)):
        wide = room * share
        out.append('<path class="fl" style="animation-delay:%.2fs;animation-duration:%.2fs" d="M%.1f %dH%.1fL%.1f %dH%.1fZ" fill="%s"/>'
                   % (.6 + (x - 40) / 800, .2 + share * .8, x + slant, top, x + wide + slant, x + wide, top + high, x, tones[i]))
        x += wide + gap
        value = "%d%%" % p if p else "<1%"
        out.append('<g class="in" style="animation-delay:%.2fs"><path d="M%.1f %dh7l-3 8h-7z" fill="%s"/>'
                   '<text x="%.1f" y="%d" font-size="13" fill="%s">%s<tspan dx="6" font-weight="600" fill="%s">%s'
                   '</tspan></text></g>' % (.8 + i * .18, key + 3, top + high + 17, tones[i], key + 16,
                                            top + high + 26, MUTED, esc(name), WHITE, esc(value)))
        key += len(name) * 7.1 + len(value) * 8 + 52
    return "".join(out)


def build_activity(d):
    """Commits by hour of the day, then languages. A part without data is left out."""
    sizes = collections.Counter()
    for repo in d["repos"]:
        if not repo["private"]:
            sizes.update(_own_languages(repo))
    body, y, label = "", 0, []
    if any(d["hours"]):
        body += _hours(d["hours"], y)
        y += 200
        label.append("Commits by hour of the day")
    if sum(sizes.values()):
        body += _languages(sizes, y)
        y += 100
        label.append("Languages by share of code")
    css = (".on{animation:on 1s linear both}@keyframes on{from{opacity:0}14%,to{opacity:1}}"
           ".fl{transform-box:fill-box;transform-origin:0 50%;animation:fl .6s linear both}"
           "@keyframes fl{from{transform:scaleX(0)}}")
    return _svg(-14, y + 20, ". ".join(label), css, body)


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
    return '<g class="in" style="animation-delay:%.2fs">%s</g>' % (.2 + i * .09, body)


def _own_languages(repo):
    keep = VENDORED_KEEP.get(repo["name"])
    return {k: v for k, v in repo["langs"].items()
            if k not in IGNORE_LANGS and (keep is None or k in keep)}


def _main_language(repo):
    langs = _own_languages(repo) or repo["langs"]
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
    """Numbers on the left, recent repositories on the right, and the figure
    between them, pointing up. No panels: everything sits on the page itself."""
    top, base = 84, 412
    o = []

    def grid(rows, y0, delay, accent=None):
        for i, (icon, value, label) in enumerate(rows):
            x, y = (40, 172)[i % 2], y0 + (i // 2) * 42
            hot = i == accent
            o.append(_fade(i + delay, _icon(icon, x, y - 10, ROSE if hot else MUTED)
                           + _text(x + 26, y + 2, 17, value, ROSE if hot else WHITE, 600)
                           + _text(x + 26, y + 17, 12, label, DIM)))

    n = len(d["repos"])
    rows = [("repo", n, _plural(n, "repository", "repositories")),
            ("star", d["stars"], _plural(d["stars"], "star")),
            ("release", d["releases"], _plural(d["releases"], "release")),
            ("pulse", d["total"], "contributions"),
            ("calendar", d["created"][:4], "joined"),
            ("eye", d["views"], "views, 14 days")]
    o.append(_text(40, top + 33, 17, "Stats", WHITE, 600))
    grid([(i, "{:,}".format(v) if isinstance(v, int) else v, label)
          for i, v, label in rows if v is not None], top + 65, 0)

    def days(k):
        return "%d %s" % (k, _plural(k, "day"))
    o.append('<path d="M40 %d H298" stroke="%s"/>' % (top + 185, LINE))
    o.append(_text(40, top + 214, 17, "Streaks", WHITE, 600))
    grid([("flame", days(d["streak_best"]), "best"), ("pulse", days(d["streak_now"]), "current"),
          ("calendar", d["active_days"], "active days"), ("star", d["best_day"], "most in a day")],
         top + 246, 6, accent=0)

    # never list a private repository or this profile repository itself
    recent = sorted((r for r in d["repos"] if r["pushed"] and not r["private"]
                     and r["name"].lower() != USER.lower()),
                    key=lambda r: r["pushed"], reverse=True)[:5]
    x = 604
    o.append(_text(x, top + 33, 17, "Recently pushed", WHITE, 600))
    for i, r in enumerate(recent):
        y = top + 65 + i * 56
        name = r["name"] if len(r["name"]) <= 27 else r["name"][:26] + "\u2026"
        meta = " \u00b7 ".join(t for t in (_main_language(r), _ago(r["pushed"])) if t)
        o.append(_fade(i + 3, '<circle cx="%d" cy="%d" r="4" fill="%s"/>' % (x + 4, y - 5, SHADES[0][1] if i else ROSE)
                       + _text(x + 20, y, 15, name, WHITE, 500) + _text(x + 20, y + 18, 12, meta, DIM)))
        if i < len(recent) - 1:
            o.append('<path d="M%d %d H840" stroke="%s"/>' % (x + 20, y + 33, LINE))

    # The picture itself fades out at the waist, so it needs no box or mask.
    o.append('<image x="328.4" y="%.1f" width="220.8" height="399.6" href="data:image/webp;base64,%s"/>'
             % (base + 24 - 399.6, _embed("figure.webp")))
    return _svg(6, 438, "GitHub stats, streaks and recently pushed repositories", "", "".join(o))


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
    for name, build in (("profile", build_profile), ("activity", build_activity), ("stats", build_stats)):
        p = out / (name + ".svg")
        p.write_text(build(d), encoding="utf8")
        print("  %-22s %7d bytes" % (p.name, p.stat().st_size))


if __name__ == "__main__":
    main()
