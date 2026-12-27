"""Builds the four pictures of the profile README that change every day.

    python .github/scripts/build_panels.py --out dist

    profile.svg         the name card, with the last six months under it
    activity.svg        commits by hour of the day
    languages.svg       languages by share of code, the LinkedIn button and the quote
    stats.svg           account stats, streaks and recently pushed repositories

With METRICS_TOKEN set it reads GitHub's GraphQL API, plus one REST call per
repository for traffic views. Without one it falls back to the public REST API
and the public contributions page, which is enough to work on the design; the
release and view counts need the token and are left out without it.

The font and pictures in parts/ are embedded into the SVGs, because an SVG shown
through an <img> tag cannot load anything from outside.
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


def _picture(name, x, y, width, height):
    return ('<image x="%.1f" y="%.1f" width="%.1f" height="%.1f" href="data:image/webp;base64,%s"/>'
            % (x, y, width, height, _embed(name)))


def _mix(a, b, t):
    """t of colour a over (1 - t) of colour b, as a solid hex."""
    return "#%02x%02x%02x" % tuple(
        round(int(a[i:i + 2], 16) * t + int(b[i:i + 2], 16) * (1 - t)) for i in (1, 3, 5))


def _text(x, y, size, s, fill=MUTED, weight=400, anchor="start"):
    return ('<text x="%.1f" y="%.1f" font-size="%s" font-weight="%d" fill="%s" text-anchor="%s">%s</text>'
            % (x, y, size, weight, fill, anchor, esc(s)))


def _poly(points):
    return "M" + "L".join("%.1f %.1f" % p for p in points) + "Z"


def _in(delay, body, how="in"):
    """Everything on the page starts dimmed and brightens once, from top to bottom,
    so the page is never empty while it loads: "in" only brightens, for thin lines
    and text; "up" also rises a little, for solid shapes."""
    return '<g class="%s" style="animation-delay:%.2fs">%s</g>' % (how, delay, body)


def _breeze(name, body, kind, values, times, begin, seconds):
    """A drawing that moves for a moment and then rests. Every 12 seconds a breeze goes
    down the page: the graph and the chime from 4 s, the clouds and the summit from 8 s,
    the record from 12 s. So only one picture moves at a time, and a resting picture is
    not redrawn. Visitors without animations get a still copy."""
    ease = ";".join([".4 0 .6 1"] * (len(times) - 1))
    return ('<defs><g id="%s">%s</g></defs><use class="still" href="#%s"/><g class="moving"><use href="#%s"/>'
            '<animateTransform attributeName="transform" type="%s" begin="%s" dur="%ss" values="%s" keyTimes="%s" '
            'calcMode="spline" keySplines="%s"/></g>'
            % (name, body, name, name, kind, begin, seconds, ";".join(values), ";".join(map(str, times)), ease))


def _svg(top, height, label, css, body):
    """The shared frame: embedded font, fade-in for text, and a still version
    for visitors who have animations turned off."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 %d %d %d" width="%d" height="%d" '
        'role="img" aria-label="%s"><style>'
        "@font-face{font-family:SG;font-weight:300 700;src:url(data:font/woff2;base64,%s) format('woff2')}"
        "text{font-family:SG,sans-serif}"
        ".in{animation:in .9s ease-out both}@keyframes in{from{opacity:.3}}"
        ".up{animation:up .9s cubic-bezier(.2,.7,.2,1) both}@keyframes up{from{opacity:.3;transform:translateY(8px)}}%s"
        ".still{display:none}@media (prefers-reduced-motion:reduce)"
        "{*{animation:none!important}.moving{display:none}.still{display:inline}}"
        "</style>%s</svg>"
        % (top, W, height, W, height, esc(label), _embed("space-grotesk.woff2"), css, body))


# ── opening and contributions ─────────────────────────────────────────────────

def _opening():
    """Name card: the name as wide as the card, with the figure sitting in front
    of it. Its foot hangs down into the empty corner of the graph, which is why
    both share one picture. The letters are outlines of the page's own font
    (parts/name-letters.svg); the lines behind them are a picture.

    The letters brighten one after another. A dark shape under the figure keeps
    the name from showing through while the figure itself is still dimmed."""
    def line(y, size, weight, colour, delay, s):
        return ('<text class="in" style="animation-delay:%.2fs" x="40" y="%d" font-size="%s" font-weight="%d" '
                'fill="%s" letter-spacing=".2">%s</text>' % (delay, y, size, weight, colour, s))
    letters = re.search(r"<svg[^>]*>(.*)</svg>", (PARTS / "name-letters.svg").read_text(encoding="utf8"), re.S)[1]
    order = iter(range(7, -1, -1))                        # drawn right to left, arriving left to right
    letters = re.sub(r'<g><g (transform="[^"]*")>(.*?)</g></g>',
                     lambda m: _in(.2 + next(order) * .05, "<g %s>%s</g>" % (m[1], m[2]), "up"), letters)

    return (
        '<clipPath id="card"><rect x="1" y="70" width="878" height="246" rx="16"/></clipPath>'
        '<g clip-path="url(#card)">%s%s</g>%s'
        % (_in(.1, '<image y="70" width="880" height="246" href="data:image/webp;base64,%s"/>' % _embed("name-lines.webp")),
           letters,
           '<rect class="in" style="animation-delay:.1s" x="1" y="70" width="878" height="246" rx="16" fill="none" '
           'stroke="%s" stroke-width="1.4"/><image x="458.9" y="-20.5" width="326.9" height="490.3" '
           'href="data:image/webp;base64,%s"/><image class="in" style="animation-delay:.1s" '
           'x="458.9" y="-20.5" width="326.9" height="490.3" href="data:image/webp;base64,%s"/>'
           % (LINE, _embed("opening-shade.webp"), _embed("opening-figure.webp")))
        + line(266, 20, 500, WHITE, .45, 'ML Engineer<tspan dx="10" fill="%s">\u00b7</tspan>'
               '<tspan dx="10">Creative Developer</tspan>' % DIM)
        + line(293, 15, 400, MUTED, .5, "Bengaluru, India"))


# Block colour by contributions that day: two greys, the page's pink
# from 25 on. Height shows the rest.
SHADES = [(1, _mix(WHITE, BG, .34)), (6, _mix(WHITE, BG, .78)), (25, ROSE)]
FLOOR = _mix(WHITE, BG, .065)
BODY = "#1b2028"


def _chime():
    """A wind chime hanging from the card. It sways when the light crosses the graph."""
    return _in(.3, _breeze(
        "chime", '<path d="M822 316.7V340" stroke="#8a8790" stroke-width="1.4"/>' + _picture("wind-chime.webp", 801.6, 338, 38, 93.7),
        "rotate", ["%s 822 316" % a for a in (0, 5, -4, 2.6, -1.4, 0)], (0, .16, .4, .62, .82, 1), "light.begin", 3.8))


def build_profile(d):
    """The opening, then six months as isometric blocks, one per day.

    The floor and its blocks come in together as one wave across the months, so
    the graph is never empty. After that a light crosses the tops, again and again.
    Browsers redraw the whole picture for every frame, about 30 times a second, so
    the light moves in whole diagonals and rests between two crossings."""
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
    last = max(c[0] + c[1] for c in cells) or 1
    wave = [[] for _ in range(last + 1)]                  # the blocks of every diagonal, back to front
    lit = [["", ""] for _ in range(last + 1)]             # the tops the light touches: grey ones, pink ones

    def when(diagonal):
        return .3 + .6 * diagonal / last

    for col, row, day, _ in cells:
        x, y = centre(col, row)
        while len(floor) <= (col + row) // 3:             # three diagonals at a time are fine enough here
            floor.append([])
        floor[(col + row) // 3].append(_poly([(x, y - q), (x + w, y), (x, y + q), (x - w, y)]))
        if day.day == 1:
            x, y = centre(col + (1 if row > 3 else 0), 6)
            months.append(_in(when(min(col + 6, last)), _text(x - hw * .55, y + hh + 13, 12, day.strftime("%b"), DIM, anchor="middle")))

    for col, row, _, v in sorted(cells, key=lambda c: (c[0] + c[1], c[0])):   # back to front
        if not v:
            continue
        x, y = centre(col, row)
        h = max(5, max_h * math.sqrt(v / peak))
        h = min(h, y - q - 326)                           # keep the first weeks clear of the card
        colour = [c for least, c in SHADES if v >= least][-1]
        tone = [c for _, c in SHADES].index(colour)
        band = wave[col + row]
        if tone:                                          # brighter days cast a soft light around their top
            band.append('<ellipse cx="%.1f" cy="%.1f" rx="%.1f" ry="%.1f" fill="url(#halo%d)"/>'
                        % (x, y - h, w * 1.45, q * 1.8, tone))
        band.append('<path d="%s" fill="%s"/><path d="%s" fill="%s"/><path d="%s" fill="url(#top%d)"/>' % (
            _poly([(x - w, y - h), (x, y - h + q), (x, y + q), (x - w, y)]), _mix(BODY, BG, .6),
            _poly([(x, y - h + q), (x + w, y - h), (x + w, y), (x, y + q)]), _mix(BODY, BG, .9),
            _poly([(x, y - h - q), (x + w, y - h), (x, y - h + q), (x - w, y - h)]), tone))
        lit[col + row][tone == 2] += _poly([(x, y - h - q), (x + w, y - h), (x, y - h + q), (x - w, y - h)])

    # Every diagonal follows the first one, and the first starts again after a rest.
    # Between crossings nothing changes, so nothing is redrawn.
    for i, (grey, pink) in enumerate(lit):
        begin = "4s;light.begin+12s" if not i else "light.begin+%.2fs" % (i * .07)
        paths = "".join('<path d="%s" fill="%s"/>' % (tops, colour)
                        for tops, colour in ((grey, WHITE), (pink, _mix(WHITE, ROSE, .55))) if tops)
        if paths or not i:
            wave[i].append('<g class="moving" opacity="0">%s<animate%s attributeName="opacity" begin="%s" dur="1s" '
                           'values="0;.6;0" keyTimes="0;.35;1" calcMode="spline" keySplines=".4 0 .6 1;.3 0 .5 1"/></g>'
                           % (paths, ' id="light"' if not i else "", begin))

    # One dark body for every block; only the top glows, from its middle outwards.
    tops = "".join('<radialGradient id="top%d"><stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/></radialGradient>'
                   '<radialGradient id="halo%d"><stop offset="0" stop-color="%s" stop-opacity="%s"/><stop offset="1" stop-color="%s" stop-opacity="0"/></radialGradient>'
                   % (i, c, _mix(c, BODY, .72 if i == 2 else .55), i, c, ".34" if i == 2 else ".15", c) for i, (_, c) in enumerate(SHADES))
    label = "%d contributions in the last 6 months, on %d days" % (
        sum(c[3] for c in cells), sum(1 for c in cells if c[3]))
    label = "Nishanth S, ML Engineer and Creative Developer, Bengaluru, India. " + label
    return _svg(3, 677, label, "", "<defs>%s</defs>" % tops + _opening()
                + "".join(_in(when(i * 3), '<path d="%s" fill="%s"/>' % ("".join(tiles), FLOOR)) for i, tiles in enumerate(floor))
                + "".join(months)
                + _chime()
                + (_hours_heading() if any(d.get("hours", ())) else "")
                + "".join(_in(when(i), "".join(blocks), "up") for i, blocks in enumerate(wave) if blocks))


# ── hours ─────────────────────────────────────────────────────────────────────

def _hours_heading():
    """Drawn into the graph's picture: the slanted graph leaves the corner above
    the first hours empty, and this is where their heading fits, with headphones
    on it. The month names never come down that far."""
    return _in(.3, _picture("headphones.webp", 62, 521, 70, 77.0)
               + _text(40, 616, 15, "Through the day", WHITE, 600)
               + _text(40, 634, 12, "Commits by hour, India time", DIM))


# A cloud made of two circles on a bar with round ends, 100 wide, standing on y = 0.
CLOUD = "M10 0A10 10 0 0 1 10 -20H18A15 15 0 0 1 41.67 -32.24A21 21 0 0 1 80.9 -20H90A10 10 0 0 1 90 0Z"


def _clouds(at, peak_x):
    """Clouds for the empty sky over the hours. at() gives points along the ridge.
    Every place is tried from the widest cloud to the smallest; the one with the
    most free sky under and beside it wins, until three are up or no gap is left.
    Like the ridge, a cloud is one outline with fainter ones nested inside."""
    top, clear, apart, out = 46, 27, 40, []

    def ground(a, b):
        """The highest point of the ridge between a and b."""
        return min(y for x, y in at if a - 14 <= x <= b + 14)       # the breeze moves them by 8

    for wide in (108, 84, 64, 54):                        # every cloud has its own size
        tall = wide * .43
        best = None
        for x in range(52, 828 - wide, 4):
            if any(x < b + apart and a < x + wide + apart for a, b, *_ in out) or x - 30 < peak_x < x + wide + 30:
                continue
            room = ground(x, x + wide) - clear - tall - top
            if room < 0:
                continue
            beside = min([x - 40, 840 - x - wide, abs(x + wide / 2 - peak_x)]
                         + [max(a - x - wide, x - b) for a, b, *_ in out])
            score = min(room, 50) + min(beside, 90) * .5
            if best is None or score > best[0]:
                best = score, x, room
        if best and len(out) < 3:
            _, x, room = best
            drop = min(room, 60) * (.45, .1, .7)[len(out)]          # not all at one height
            out.append((x, x + wide, top + tall + drop, wide / 100))

    def cloud(x, y, k, turned):
        lines = "".join('<path transform="translate(%g 0) scale(%g)" d="%s" fill="%s" stroke="%s" stroke-width="%.2f"/>'
                        % (50 - 50 * n, n, CLOUD, "url(#cloud)" if n == 1 else "none", _mix(WHITE, BG, tone), wide / k / n)
                        for n, tone, wide in ((1, .66, 1.3), (.74, .34, 1), (.48, .24, 1))[:3 if k > .8 else 2])
        return '<g transform="translate(%.1f %.1f) scale(%.2f %.2f)">%s</g>' % (x + 100 * k * turned, y, -k if turned else k, k, lines)

    return _breeze("clouds", "".join(cloud(a, y, k, i % 2) for i, (a, _, y, k) in enumerate(out)),
                   "translate", ("0", "8", "0"), (0, .45, 1), "8s;wind.begin+12s", 3.6).replace(
                       "<animateTransform", '<animateTransform id="wind"') if out else ""


def build_activity(d):
    """Commits by hour of the day as a mountain drawn in ink lines, pink around
    its summit, the busiest hour."""
    hours = d["hours"]
    if not any(hours):
        return _svg(40, 2, "", "", "")
    peak = max(hours)
    first, left, right, base, high, lines = hours.index(peak), 40, 840, 196, 138, 15
    step = (right - left) / 24

    def centre(h):
        return left + step * (h + .5)

    def clock(h):
        return "%d %s" % ((h - 1) % 12 + 1, "am" if h < 12 else "pm")

    points = ([(left, hours[0] / peak * .9)] + [(centre(h), n / peak) for h, n in enumerate(hours)]
              + [(right, hours[-1] / peak * .9)])
    # The slope at every point is chosen so that the smooth line never rises above
    # the busiest hour or dips below an empty one.
    slope = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in zip(points, points[1:])]
    lean = [0] + [2 * a * b / (a + b) if a * b > 0 else 0 for a, b in zip(slope, slope[1:])] + [0]

    def ridge(k):
        """The outline at k of its height."""
        at = [(x, base - v * high * k) for x, v in points]
        to = [-v * high * k for v in lean]
        path = "M%.1f %.1f" % at[0]
        for (x0, y0), (x1, y1), m0, m1 in zip(at, at[1:], to, to[1:]):
            third = (x1 - x0) / 3
            path += "C%.1f %.1f %.1f %.1f %.1f %.1f" % (x0 + third, y0 + m0 * third, x1 - third, y1 - m1 * third, x1, y1)
        return path

    # The same line as points, to find out where the sky is empty.
    sky = []
    for (x0, v0), (x1, v1), m0, m1 in zip(points, points[1:], lean, lean[1:]):
        for i in range(8):
            t, wide = i / 8, x1 - x0
            v = ((2 * t ** 3 - 3 * t * t + 1) * v0 + (t ** 3 - 2 * t * t + t) * wide * m0
                 + (3 * t * t - 2 * t ** 3) * v1 + (t ** 3 - t * t) * wide * m1)
            sky.append((x0 + wide * t, base - high * v))

    top, grey = centre(first), SHADES[1][1]
    body = ('<linearGradient id="ridge" gradientUnits="userSpaceOnUse" x1="%.0f" x2="%.0f" y1="0" y2="0">'
            '<stop offset="0" stop-color="%s"/><stop offset=".36" stop-color="%s"/><stop offset=".64" stop-color="%s"/>'
            '<stop offset="1" stop-color="%s"/></linearGradient><linearGradient id="hill" x1="0" x2="0" y1="0" y2="1">'
            '<stop offset="0" stop-color="#20242d"/><stop offset="1" stop-color="%s"/></linearGradient>'
            % (top - 70, top + 70, grey, ROSE, ROSE, grey, BG))
    body += ('<linearGradient id="cloud" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="-36" y2="0"><stop offset="0" stop-color="%s"/>'
             '<stop offset="1" stop-color="%s"/></linearGradient>' % ("#20242d", BG))
    body += _in(.55, _clouds(sky, top))
    body += _in(.35, '<path d="%sV%dH%dZ" fill="url(#hill)"/>' % (ridge(1), base, left) + "".join(
        '<path d="%s" fill="none" stroke="%s"/>' % (ridge(i / lines), _mix(WHITE, BG, .12 + .36 * i / lines))
        for i in range(1, lines)))
    body += _in(.45, '<path d="%s" fill="none" stroke="url(#ridge)" stroke-width="2.2" stroke-linejoin="round"/>'
                '<circle class="moving" cx="%.1f" cy="%d" r="4.5" fill="none" stroke="%s" stroke-width="1.2" opacity="0">'
                '<animate id="ring" attributeName="r" begin="8s;ring.begin+12s" dur="1.8s" repeatCount="2" values="4.5;15"/>'
                '<animate attributeName="opacity" begin="ring.begin" dur="1.8s" repeatCount="2" values=".9;0"/></circle>'
                '<circle cx="%.1f" cy="%d" r="4.5" fill="%s" stroke="%s" stroke-width="2"/>'
                % (ridge(1), top, base - high, ROSE, top, base - high, ROSE, BG))
    named = {h for h in (0, 4, 8, 12, 16, 20, 23) if abs(h - first) > 1} | {first}
    body += _in(.5, "".join(_text(centre(h), base + 22, 12, clock(h), WHITE if h == first else DIM,
                                  600 if h == first else 400, "middle") for h in sorted(named)))
    return _svg(40, 188, "Commits by hour of the day, most at %s" % clock(first),
                "", body)


# ── languages, button and quote ───────────────────────────────────────────────

def _shares(sizes):
    """Up to three languages with at least 3% each, the rest as Other, in whole
    percentages that add up to 100."""
    total = sum(sizes.values())
    if not total:
        return []
    rows = [(name, n / total) for name, n in sizes.most_common(3) if n / total >= .03]
    rest = 1 - sum(share for _, share in rows)
    if rest > .004:
        rows.append(("Other", rest))
    raw = [100 * share for _, share in rows]
    pct = [int(v) for v in raw]
    for i in sorted(range(len(raw)), key=lambda i: pct[i] - raw[i])[:100 - sum(pct)]:
        pct[i] += 1
    return [(name, p) for (name, _), p in zip(rows, pct)]


def _record(cx, cy, rows, tones):
    """A small vinyl record: every language has its share of each groove. The grooves
    keep still, as turning them makes their edges flicker; only a soft light goes round."""
    def dot(r, more):
        return '<circle cx="%d" cy="%d" r="%.2f" %s/>' % (cx, cy, r, more)

    def at(r, turn):
        return "%.2f %.2f" % (cx + r * math.sin(turn), cy - r * math.cos(turn))

    out, start = [dot(46, 'fill="#e2e1e5"'), dot(44.54, 'fill="#050608"')], 0
    gap = .09 if len(rows) > 1 else 0
    for (_, p), tone in zip(rows, tones):
        end = start + 2 * math.pi * p / 100
        a, b = start + gap / 2, max(start + gap / 2 + .012, end - gap / 2)
        out.append('<path d="%s" fill="none" stroke="%s" stroke-width="2.51"/>' % ("".join(
            "M%sA%.2f %.2f 0 0 1 %sA%.2f %.2f 0 0 1 %s" % (at(r, a), r, r, at(r, (a + b) / 2), r, r, at(r, b))
            for r in (20.91, 26.93, 32.95, 38.98)), tone))
        start = end
    shine = "".join('<path d="M%d %dL%sA41.5 41.5 0 0 1 %sZ"/>' % (cx, cy, at(41.5, side - a), at(41.5, side + a))
                    for a in (.52, .42, .32, .22, .12) for side in (.8, .8 + math.pi))
    out.append(_breeze("shine", '<g fill="#fff" fill-opacity=".055">%s</g>' % shine, "rotate",
                       ("0 %d %d" % (cx, cy), "360 %d %d" % (cx, cy)), (0, 1), "12s;turn.begin+12s", 3.4).replace(
                           "<animateTransform", '<animateTransform id="turn"'))
    return "".join(out) + dot(14.64, 'fill="%s"' % BODY) + dot(
        11.29, 'fill="none" stroke="%s" stroke-width="1.42"' % ROSE) + dot(2.51, 'fill="#e2e1e5"')


def build_languages(d):
    """One row in the columns of the stats below it: languages, the LinkedIn
    button over the figure's fingertip, and the quote. The whole picture is a
    link in the README. Without languages, that part is left out."""
    sizes = collections.Counter()
    for repo in d["repos"]:
        if not repo["private"]:
            sizes.update(_own_languages(repo))
    rows = _shares(sizes)
    tones = [_mix(WHITE, BG, t) for t in (.78, .44, .27, .17)]
    body = ""
    if rows:
        body += _in(.4, _text(40, 32, 15, "Languages", WHITE, 600) + _record(86, 108, rows, tones))
        key = ""
        for i, ((name, p), tone) in enumerate(zip(rows, tones)):
            y = 112.6 + (i - (len(rows) - 1) / 2) * 25
            name = {"Jupyter Notebook": "Jupyter"}.get(name, name)
            name = name if len(name) <= 10 else name[:9] + "\u2026"     # as wide as the column allows
            key += ('<circle cx="180" cy="%.1f" r="3.5" fill="%s"/>' % (y - 4.4, tone) + _text(198, y, 13, name)
                    + _text(298, y, 13, "%d%%" % p if p else "<1%", WHITE, 500, "end"))
        body += _in(.45, key)
    body += _in(.45, _text(440, 82, 18, "Let\u2019s build something", WHITE, 600, "middle")
                + '<rect x="376" y="100" width="128" height="38" rx="10" fill="none" stroke="#4a4f58" stroke-width="1.3"/>'
                + _text(431, 124, 14, "LinkedIn", WHITE, 600, "middle")
                + '<path d="M471 123L479 115M472.5 115H479V121.5" fill="none" stroke="%s" stroke-width="1.8" '
                  'stroke-linecap="round" stroke-linejoin="round"/>' % ROSE)
    body += _in(.5, _picture("straw-hat.webp", 653, 23.2, 128, 77.8)
                + _text(604, 109, 14, "It\u2019s not about whether I can or not.")
                + _text(604, 133, 14, "I\u2019m gonna do it because I want to.", WHITE, 600))
    return _svg(-8, 184, "Languages by share of code. Let\u2019s build something: LinkedIn. "
                "It\u2019s not about whether I can or not. I\u2019m gonna do it because I want to.",
                "", body)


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
    return _in(.4 + i * .03, body)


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
    top = 24
    o = []

    def grid(rows, y0, delay, accent=None):
        for i, (icon, value, label) in enumerate(rows):
            x, y = (40, 172)[i % 2], y0 + (i // 2) * 42
            hot = i == accent
            o.append(_fade(i + delay, _icon(icon, x, y - 10, ROSE if hot else MUTED)
                           + _text(x + 26, y + 2, 15, value, ROSE if hot else WHITE, 600)
                           + _text(x + 26, y + 17, 12, label, DIM)))

    n = len(d["repos"])
    rows = [("repo", n, _plural(n, "repository", "repositories")),
            ("star", d["stars"], _plural(d["stars"], "star")),
            ("release", d["releases"], _plural(d["releases"], "release")),
            ("pulse", d["total"], "contributions"),
            ("calendar", d["created"][:4], "joined"),
            ("eye", d["views"], "views, 14 days")]
    o.append(_fade(0, _text(40, top + 33, 15, "Stats", WHITE, 600)))
    grid([(i, "{:,}".format(v) if isinstance(v, int) else v, label)
          for i, v, label in rows if v is not None], top + 65, 0)

    def days(k):
        return "%d %s" % (k, _plural(k, "day"))
    o.append(_fade(5, '<path d="M40 %d H298" stroke="%s"/>' % (top + 185, LINE)
                   + _text(40, top + 214, 15, "Streaks", WHITE, 600)))
    grid([("flame", days(d["streak_best"]), "best"), ("pulse", days(d["streak_now"]), "current"),
          ("calendar", d["active_days"], "active days"), ("star", d["best_day"], "most in a day")],
         top + 246, 6, accent=0)

    # never list a private repository or this profile repository itself
    recent = sorted((r for r in d["repos"] if r["pushed"] and not r["private"]
                     and r["name"].lower() != USER.lower()),
                    key=lambda r: r["pushed"], reverse=True)[:5]
    x = 604
    o.append(_fade(0, _text(x, top + 33, 15, "Recently pushed", WHITE, 600)))
    for i, r in enumerate(recent):
        y = top + 65 + i * 56
        name = r["name"] if len(r["name"]) <= 27 else r["name"][:26] + "\u2026"
        meta = " \u00b7 ".join(t for t in (_main_language(r), _ago(r["pushed"])) if t)
        o.append(_fade(i * 2 + 1, '<circle cx="%d" cy="%d" r="4" fill="%s"/>' % (x + 4, y - 5, SHADES[0][1] if i else ROSE)
                       + _text(x + 20, y, 14, name, WHITE, 500) + _text(x + 20, y + 18, 12, meta, DIM)))
        if i < len(recent) - 1:
            o.append(_fade(i * 2 + 1, '<path d="M%d %d H840" stroke="%s"/>' % (x + 20, y + 33, LINE)))

    # The picture itself fades out at the waist, so it needs no box or mask.
    # Its fingertip is on the middle of the page, right under the button.
    o.append(_in(.4, _picture("figure.webp", 355.7, 4, 205.5, 372)))
    return _svg(0, 366, "GitHub stats, streaks and recently pushed repositories", "", "".join(o))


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
    for name, build in (("profile", build_profile), ("activity", build_activity),
                        ("languages", build_languages), ("stats", build_stats)):
        p = out / (name + ".svg")
        p.write_text(build(d), encoding="utf8")
        print("  %-22s %7d bytes" % (p.name, p.stat().st_size))


if __name__ == "__main__":
    main()
