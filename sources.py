"""Sources beside the keyword engines: structured records that name a subject.

The engines match words in page titles, so a company named on a ransomware
group's leak page rarely surfaces through them. A victim tracker indexes those
leak pages by victim, with the date and the group, which is the record an
investigation of a company needs first.

Every request goes over Tor, like the engines. The tracker's text is third-party
data: it reaches the model fenced, like any scraped page.
"""
import html
import json
import logging
import re
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from scrape import get_over_tor
from search import get_tor_session, mentions_subject

logger = logging.getLogger(__name__)

RANSOMWARE_LIVE_SEARCH = "https://api.ransomware.live/v2/searchvictims/{}"
TRACKER_TIMEOUT = (15, 25)
TRACKER_MAX_BYTES = 2_000_000
TRACKER_MAX_RECORDS = 10
TRACKER_LABEL = "ransomware.live victim tracker"


def _record_text(record):
    """One tracker record as plain text for the report."""
    lines = [
        "Source: {} (independent index of ransomware leak sites).".format(TRACKER_LABEL),
        "Victim: {}".format(record.get("victim") or "?"),
        "Claimed by ransomware group: {}".format(record.get("group") or "?"),
        "Date of the claim: {}".format((record.get("attackdate") or "")[:10] or "?"),
        "First seen by the tracker: {}".format((record.get("discovered") or "")[:10] or "?"),
    ]
    for key, label in (("domain", "Domain"), ("country", "Country"), ("activity", "Sector"),
                       ("data_size", "Data size claimed"), ("ransom", "Ransom"),
                       ("claim_url", "Leak-site post"), ("url", "Tracker entry")):
        if record.get(key):
            lines.append("{}: {}".format(label, record[key]))
    if record.get("description"):
        lines.append("Group's description of the leak:\n" + str(record["description"])[:3000])
    return "\n".join(lines)


def ransomware_victims(subject, session=None):
    """Results for every ransomware leak-site claim that names the subject.

    `subject` is the list from search.subject_terms. Each result carries the
    record as `source_text`, so the report has the claim even when the group's
    own leak site is down. Returns [] on any failure: an extra source never
    blocks a search.
    """
    if not subject:
        return []
    term = max(subject, key=len)
    try:
        session = session or get_tor_session()
        response, _ = get_over_tor(session, RANSOMWARE_LIVE_SEARCH.format(quote(term)),
                                   allow_clearweb=True, timeout=TRACKER_TIMEOUT)
        with response:
            if response.status_code != 200:
                logger.info("Victim tracker answered HTTP %s.", response.status_code)
                return []
            body = response.raw.read(TRACKER_MAX_BYTES + 1, decode_content=True)
        if len(body) > TRACKER_MAX_BYTES:
            return []
        records = json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:
        logger.info("Victim tracker lookup failed: %s", exc)
        return []
    if not isinstance(records, list):
        return []

    results = []
    for record in records:
        if not isinstance(record, dict):
            continue
        # The tracker's search is fuzzy; only a record that names the subject
        # in the victim's name or domain counts.
        named = "%s %s" % (record.get("victim") or "", record.get("domain") or "")
        if not mentions_subject(named, subject):
            continue
        link = record.get("claim_url") or record.get("url") or ""
        if not link:
            continue
        results.append({
            "title": "Ransomware claim: {} by {} on {}{}".format(
                record.get("victim") or "?", record.get("group") or "?",
                (record.get("attackdate") or "")[:10] or "unknown date",
                ", {}".format(record["data_size"]) if record.get("data_size") else ""),
            "link": link,
            "source": TRACKER_LABEL,
            "source_text": _record_text(record),
            "date": (record.get("attackdate") or "")[:10],
        })
    results.sort(key=lambda r: r["date"], reverse=True)
    return results[:TRACKER_MAX_RECORDS]


# --- Public reporting: what the open internet says about the same subject ---

NEWS_SEARCH = ("https://news.google.com/rss/search?q={}&hl=en-US&gl=US&ceid=US:en")
NEWS_MAX_BYTES = 1_500_000
NEWS_MAX_ITEMS = 8
NEWS_LABEL = "public news reports"
_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.S)


def _tag(block, name):
    match = re.search(r"<{0}[^>]*>(.*?)</{0}>".format(name), block, re.S)
    text = match.group(1) if match else ""
    text = re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", text.strip(), flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", " ", text)).strip()


def _iso_date(published):
    """A feed's RFC 822 date as YYYY-MM-DD, or "" when it cannot be read."""
    try:
        return parsedate_to_datetime(published).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def public_reports(subject, session=None):
    """Public news about the subject being breached, hacked or leaked in the
    last year, as results that are read from the feed, not fetched.

    These are what the dark web claims are checked against: a breach the
    company confirmed, a group the press names, a ransom figure.
    """
    if not subject:
        return []
    term = max(subject, key=len)
    query = '"{}" (ransomware OR breach OR hacked OR leak OR "data leak") when:1y'.format(term)
    try:
        session = session or get_tor_session()
        response, _ = get_over_tor(session, NEWS_SEARCH.format(quote(query)),
                                   allow_clearweb=True, timeout=TRACKER_TIMEOUT)
        with response:
            if response.status_code != 200:
                logger.info("News feed answered HTTP %s.", response.status_code)
                return []
            body = response.raw.read(NEWS_MAX_BYTES + 1, decode_content=True)
        if len(body) > NEWS_MAX_BYTES:
            return []
        feed = body.decode("utf-8", "replace")
    except Exception as exc:
        logger.info("News lookup failed: %s", exc)
        return []

    results, labels = [], set()
    for block in _ITEM_RE.findall(feed):
        title, link = _tag(block, "title"), _tag(block, "link")
        outlet, published = _tag(block, "source") or "unknown outlet", _tag(block, "pubDate")
        if not (title and link.startswith("https://")) or not mentions_subject(title, subject):
            continue
        # Feed titles end with " - Outlet"; the outlet is shown on its own.
        if title.endswith(" - " + outlet):
            title = title[:-len(" - " + outlet)].strip()
        date = _iso_date(published)
        # What the report cites instead of the feed's long redirect URL. The
        # link itself stays on the result, for the Sources panel.
        label = "{}, {}".format(outlet, date or "undated")
        n = 2
        while label in labels:
            label = "{}, {} ({})".format(outlet, date or "undated", n)
            n += 1
        labels.add(label)
        results.append({
            "title": "Public report: {} ({}, {})".format(title, outlet, date or "undated"),
            "link": link,
            "cite_as": label,
            "source": NEWS_LABEL,
            "fetch": False,
            "source_text": "Source: {} (open internet, not the dark web).\nHeadline: {}\n"
                           "Outlet: {}\nPublished: {}\nOnly the headline is used; the "
                           "article itself was not read.".format(NEWS_LABEL, title, outlet,
                                                                 date or "unknown"),
        })
        if len(results) >= NEWS_MAX_ITEMS:
            break
    return results


def subject_sources(subject):
    """Every structured source, asked at once: dark web claims and public reports."""
    if not subject:
        return []
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = pool.submit(ransomware_victims, subject)
        news = pool.submit(public_reports, subject)
        return claims.result() + news.result()
