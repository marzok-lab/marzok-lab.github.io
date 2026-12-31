#!/usr/bin/env python3
"""Sync the publication list with ORCID and rebuild publications.html,
plus the "Recent publications" list on index.html.

data/publications.json is the master list. Entries there are never changed,
except that a missing DOI is filled in when ORCID has one for the same title.
Works found on ORCID but not in the list are added, with authors, volume and
pages taken from Crossref. To hide a work, keep its entry and set "hidden": true.
For a work without a DOI, set "url" to link its title to another page.

Uses only the Python standard library. Run:  python3 scripts/update_publications.py
"""
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ORCID_ID = "0000-0001-9332-4749"
ME = "Marzok"
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "publications.json"
PAGE = ROOT / "publications.html"
HOME = ROOT / "index.html"
RECENT = 5  # number of publications shown on the home page
START, END = "<!-- PUBLICATIONS:START -->", "<!-- PUBLICATIONS:END -->"
UA = "group-website-publication-sync/1.0"


def get_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def orcid_works():
    works = []
    for g in get_json(f"https://pub.orcid.org/v3.0/{ORCID_ID}/works")["group"]:
        s = g["work-summary"][0]
        doi = next((e["external-id-value"] for e in g["external-ids"]["external-id"]
                    if e["external-id-type"] == "doi"), None)
        year = ((s.get("publication-date") or {}).get("year") or {}).get("value")
        works.append({"title": s["title"]["title"]["value"], "doi": doi.lower() if doi else None,
                      "put_code": s["put-code"],
                      "year": int(year) if year else None,
                      "venue": (s.get("journal-title") or {}).get("value")})
    return works


def initials(given):
    parts = re.split(r"[\s.]+", given or "")
    return "".join(p[0] + "." for p in parts if p)


def orcid_authors(put_code):
    """Authors from the full ORCID record, turning "Family, I." into "I. Family"."""
    try:
        rec = get_json(f"https://pub.orcid.org/v3.0/{ORCID_ID}/work/{put_code}")
    except Exception as e:
        print(f"  ORCID record lookup failed for {put_code}: {e}", file=sys.stderr)
        return []
    names = [((c.get("credit-name") or {}).get("value") or "")
             for c in (rec.get("contributors") or {}).get("contributor", [])]
    return [" ".join(reversed([x.strip() for x in n.split(",", 1)])) if "," in n else n
            for n in names if n]


def from_crossref(w):
    """Build a list entry for an ORCID work, filled in from Crossref when it has a DOI."""
    entry = {"year": w["year"], "title": w["title"], "authors": [], "venue": w["venue"] or "", "doi": w["doi"]}
    if not w["doi"]:
        entry["authors"] = orcid_authors(w["put_code"])
        return entry
    try:
        m = get_json("https://api.crossref.org/works/" + urllib.parse.quote(w["doi"]))["message"]
    except Exception as e:  # keep the ORCID data if Crossref fails
        print(f"  Crossref lookup failed for {w['doi']}: {e}", file=sys.stderr)
        return entry
    entry["title"] = html.unescape(re.sub(r"<.*?>", "", (m.get("title") or [entry["title"]])[0]))
    entry["authors"] = [f"{initials(a.get('given'))} {a.get('family', '')}".strip()
                        for a in m.get("author", [])]
    for key in ("published-print", "published", "issued"):
        parts = (m.get(key) or {}).get("date-parts") or [[None]]
        if parts[0][0]:
            entry["year"] = parts[0][0]
            break
    venue = (m.get("container-title") or [entry["venue"]])[0]
    vol, issue = m.get("volume"), m.get("issue")
    pages = m.get("page") or m.get("article-number")
    bits = [venue]
    if vol:
        bits.append(vol + (f"({issue})" if issue else ""))
    if pages:
        bits.append(pages.replace("-", "–"))
    entry["venue"] = ", ".join(b for b in bits if b)
    return entry


def render_item(p, venue):
    esc = lambda s: html.escape(s, quote=True)
    title = esc(p["title"])
    link = f'https://doi.org/{p["doi"]}' if p.get("doi") else p.get("url")
    if link:
        title = f'<a href="{esc(link)}">{title}</a>'
    authors = ", ".join(f'<span class="me">{esc(a)}</span>' if ME in a else esc(a)
                        for a in p["authors"])
    return (f'        <li><span class="title">{title}</span><span class="authors">{authors}</span>'
            f'<span class="venue">{esc(venue)}</span></li>')


def render(pubs):
    out, years = [], sorted({p["year"] for p in pubs if p.get("year")}, reverse=True)
    for y in years:
        out.append(f'      <h2 class="year">{y}</h2>\n      <ol class="pubs">')
        out += [render_item(p, p["venue"]) for p in pubs if p.get("year") == y]
        out.append("      </ol>")
    return "\n".join(out)


def render_recent(pubs):
    """Newest works, with "Journal, year" instead of volume and pages."""
    newest = sorted((p for p in pubs if p.get("year")), key=lambda p: -p["year"])[:RECENT]
    items = [render_item(p, ", ".join(x for x in (re.sub(r",\s*\d.*$", "", p["venue"]), str(p["year"])) if x))
             for p in newest]
    return "\n".join(['      <ol class="pubs">', *items, "      </ol>"])


def replace_block(path, content):
    page = path.read_text(encoding="utf-8")
    if START not in page or END not in page:
        sys.exit(f"Publication markers not found in {path.name}")
    block = f"{START}\n{content}\n      {END}"
    path.write_text(re.sub(re.escape(START) + ".*?" + re.escape(END), lambda _: block, page, flags=re.S),
                    encoding="utf-8")


def main():
    pubs = json.loads(DATA.read_text())
    by_doi = {p["doi"].lower(): p for p in pubs if p.get("doi")}
    by_title = {norm(p["title"]): p for p in pubs}
    added = 0
    for w in orcid_works():
        match = by_doi.get(w["doi"]) if w["doi"] else None
        match = match or by_title.get(norm(w["title"]))
        if match:
            if w["doi"] and not match.get("doi"):
                match["doi"] = w["doi"]
            continue
        entry = from_crossref(w)
        if not entry["year"]:
            print(f"  skipped (no year): {w['title']}", file=sys.stderr)
            continue
        # New works go first within their year.
        idx = next((i for i, p in enumerate(pubs) if p["year"] <= entry["year"]), len(pubs))
        pubs.insert(idx, entry)
        by_title[norm(entry["title"])] = entry
        if entry["doi"]:
            by_doi[entry["doi"]] = entry
        added += 1
        print(f"  added: {entry['year']} {entry['title']}")
    DATA.write_text(json.dumps(pubs, indent=2, ensure_ascii=False) + "\n")

    visible = [p for p in pubs if not p.get("hidden")]
    replace_block(PAGE, render(visible))
    replace_block(HOME, render_recent(visible))
    print(f"{added} new publication(s); {len(pubs)} in the list.")


if __name__ == "__main__":
    main()
