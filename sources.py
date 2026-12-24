"""Lookups beside the keyword engines, chosen by what the question is about.

A company gets leak-site claims and public news, a domain its DNS, registration
and certificates as well, an email address the known breaches that include it.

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
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import quote

from entities import ACCOUNT, DOMAIN, EMAIL, NAME, ORGANISATION, PERSON, PHONE
from scrape import get_over_tor
from search import get_tor_session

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


class LookupFailed(Exception):
    """A source that did not answer, which is not the same as finding nothing."""


class Found(list):
    """Lookup results, plus the names of the sources that did not answer."""

    def __init__(self, items=(), unreachable=()):
        super().__init__(items)
        self.unreachable = list(unreachable)


def _read_json(session, url, max_bytes=TRACKER_MAX_BYTES):
    """(HTTP status, parsed body) of one lookup over Tor; the body is None when
    it is too large or not JSON."""
    response, _ = get_over_tor(session, url, allow_clearweb=True, timeout=TRACKER_TIMEOUT)
    with response:
        body = response.raw.read(max_bytes + 1, decode_content=True)
    if len(body) > max_bytes:
        return response.status_code, None
    try:
        return response.status_code, json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return response.status_code, None


def ransomware_victims(entity, session=None):
    """Results for every ransomware leak-site claim that names the entity.

    Each result carries the record as `source_text`, so the report has the
    claim even when the group's own leak site is down. Raises LookupFailed
    when the tracker does not answer.
    """
    status, records = _read_json(session or get_tor_session(),
                                 RANSOMWARE_LIVE_SEARCH.format(quote(entity.phrase)))
    if status == 404:  # Its answer when no victim matches.
        return []
    if status != 200 or not isinstance(records, list):
        raise LookupFailed("HTTP {}".format(status))

    results = []
    for record in records:
        if not isinstance(record, dict):
            continue
        # The tracker's search is fuzzy; only a record that names the subject
        # in the victim's name or domain counts.
        named = "%s %s" % (record.get("victim") or "", record.get("domain") or "")
        if not entity.names(named):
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
            "links": [{"relation": "claimed by", "kind": "group", "value": record["group"]}]
                     if record.get("group") else [],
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


def public_reports(entity, session=None):
    """Public news about the entity being breached, hacked or leaked in the
    last year, as results that are read from the feed, not fetched.

    These are what the dark web claims are checked against: a breach the
    company confirmed, a group the press names, a ransom figure.
    """
    query = '"{}" (ransomware OR breach OR hacked OR leak OR "data leak") when:1y'.format(entity.phrase)
    response, _ = get_over_tor(session or get_tor_session(), NEWS_SEARCH.format(quote(query)),
                               allow_clearweb=True, timeout=TRACKER_TIMEOUT)
    with response:
        if response.status_code != 200:
            raise LookupFailed("HTTP {}".format(response.status_code))
        body = response.raw.read(NEWS_MAX_BYTES + 1, decode_content=True)
    if len(body) > NEWS_MAX_BYTES:
        raise LookupFailed("the feed is too large")
    feed = body.decode("utf-8", "replace")

    results, labels = [], set()
    for block in _ITEM_RE.findall(feed):
        title, link = _tag(block, "title"), _tag(block, "link")
        outlet, published = _tag(block, "source") or "unknown outlet", _tag(block, "pubDate")
        if not (title and link.startswith("https://")) or not entity.names(title):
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
            "links": [{"relation": "reported by", "kind": "outlet", "value": outlet}],
            "source_text": "Source: {} (open internet, not the dark web).\nHeadline: {}\n"
                           "Outlet: {}\nPublished: {}\nOnly the headline is used; the "
                           "article itself was not read.".format(NEWS_LABEL, title, outlet,
                                                                 date or "unknown"),
        })
        if len(results) >= NEWS_MAX_ITEMS:
            break
    return results


# --- Breach index: which known breaches include an email address ---

BREACH_INDEX = "https://api.xposedornot.com/v1/breach-analytics?email={}"
BREACH_LABEL = "XposedOrNot breach index"
BREACH_MAX = 30
_PASSWORD_RISK = {
    "plaintext": "stored readable, so treat the password as known",
    "easytocrack": "weakly protected, so treat the password as known",
    "hardtocrack": "strongly protected",
}


def known_breaches(entity, session=None):
    """The breaches that include an address: their names, years and the kinds
    of data exposed. The index never returns the data itself."""
    status, body = _read_json(session or get_tor_session(), BREACH_INDEX.format(quote(entity.value)))
    if status not in (200, 404) or not isinstance(body, dict) or not (
            "ExposedBreaches" in body or str(body.get("Error")).lower() == "not found"):
        raise LookupFailed("HTTP {}".format(status))
    exposed = body.get("ExposedBreaches")
    details = (exposed or {}).get("breaches_details") if isinstance(exposed, dict) else None
    details = [d for d in details or [] if isinstance(d, dict) and d.get("breach")]
    link = "https://xposedornot.com/"
    if not details:
        return [{
            "title": "Breach index: no known breach", "link": link, "source": BREACH_LABEL,
            "cite_as": BREACH_LABEL, "fetch": False, "links": [],
            "source_text": "Source: {}.\nAddress checked: {}\nThe index lists no breach with this "
                           "address. It covers publicly known breaches only.".format(
                               BREACH_LABEL, entity.value),
        }]
    details.sort(key=lambda d: str(d.get("xposed_date") or ""), reverse=True)
    results = []
    for d in details[:BREACH_MAX]:
        name, year = str(d["breach"])[:80], str(d.get("xposed_date") or "")[:10]
        kinds = ", ".join(k.strip() for k in str(d.get("xposed_data") or "").split(";")
                          if k.strip())[:400] or "not stated"
        lines = ["Source: {} (an index of known breaches).".format(BREACH_LABEL),
                 "Address checked: {}".format(entity.value), "Breach: {}".format(name),
                 "Year of the breach: {}".format(year or "unknown"),
                 "Kinds of data exposed: {}".format(kinds)]
        risk = _PASSWORD_RISK.get(str(d.get("password_risk") or "").lower())
        if risk and "password" in kinds.lower():
            lines.append("Passwords in this breach were {}.".format(risk))
        results.append({
            "title": "Breach: {}".format(name), "date": year, "detail": kinds,
            # The page is the same for all; the fragment keeps each one distinct.
            "link": "{}#{}".format(link, quote(name)), "source": BREACH_LABEL,
            "cite_as": "{}: {}{}".format(BREACH_LABEL, name, ", " + year if year else ""),
            "fetch": False, "source_text": "\n".join(lines), "links": [],
        })
    return results


# --- Domain records: who runs a domain and what is under it ---

DOMAIN_LABEL = "domain records"
DNS_LOOKUP = "https://dns.google/resolve?name={}&type={}"
RDAP_LOOKUP = "https://rdap.org/domain/{}"
CERTIFICATES = "https://crt.sh/?q={}&output=json"
SUBDOMAINS_MAX = 40


def _domain_result(entity, what, link, lines, links):
    return {
        "title": "{}: {}".format(what, entity.value), "link": link, "source": DOMAIN_LABEL,
        "cite_as": "{} for {}".format(what, entity.value), "fetch": False, "links": links,
        "source_text": "\n".join(["Source: {} (public infrastructure data).".format(what),
                                  "Domain: {}".format(entity.value)] + lines),
    }


def dns_records(entity, session=None):
    """Where a domain points and who handles its mail."""
    session, lines, links, answered = session or get_tor_session(), [], [], False
    for kind, relation, node in (("A", "resolves to", "address"), ("MX", "mail handled by", "host"),
                                 ("NS", "name server", "host")):
        try:
            _, body = _read_json(session, DNS_LOOKUP.format(quote(entity.value), kind))
        except Exception as exc:
            logger.info("DNS lookup failed: %s", exc)
            continue
        answered = answered or isinstance(body, dict)
        answers = [str(a.get("data", "")).split()[-1].rstrip(".")
                   for a in (body or {}).get("Answer", []) if str(a.get("data", "")).strip(" .0")]
        answers = [a for a in dict.fromkeys(answers) if a][:6]
        if answers:
            lines.append("{} records: {}".format(kind, ", ".join(answers)))
            links += [{"relation": relation, "kind": node, "value": a} for a in answers]
    if not answered:
        raise LookupFailed("no DNS answer")
    return [_domain_result(entity, "DNS", "https://dns.google/query?name=" + quote(entity.value),
                           lines, links)] if lines else []


def registration(entity, session=None):
    """The registrar and dates of a domain (the successor to WHOIS). People
    named in the record are left out."""
    link = RDAP_LOOKUP.format(quote(entity.value))
    status, body = _read_json(session or get_tor_session(), link)
    if status == 404:
        return []
    if status != 200 or not isinstance(body, dict):
        raise LookupFailed("HTTP {}".format(status))
    lines, links = [], []
    for party in body.get("entities") or []:
        if "registrar" in (party.get("roles") or []):
            for item in (party.get("vcardArray") or [None, []])[1]:
                if len(item) > 3 and item[0] == "fn" and item[3]:
                    lines.append("Registrar: {}".format(item[3]))
                    links.append({"relation": "registered with", "kind": "registrar", "value": str(item[3])})
    for event in body.get("events") or []:
        if event.get("eventAction") in ("registration", "expiration", "last changed"):
            lines.append("{}: {}".format(event["eventAction"].capitalize(), str(event.get("eventDate"))[:10]))
    if body.get("status"):
        lines.append("Status: {}".format(", ".join(map(str, body["status"]))))
    return [_domain_result(entity, "Domain registration", link, lines, links)] if lines else []


def subdomains(entity, session=None):
    """Names under a domain that public certificates were issued for."""
    link = CERTIFICATES.format(quote(entity.value))
    status, body = _read_json(session or get_tor_session(), link, max_bytes=8_000_000)
    if status != 200 or not isinstance(body, list):
        raise LookupFailed("HTTP {}".format(status))
    root = entity.value.lower()
    names = {n.strip().lower().lstrip("*.") for row in body if isinstance(row, dict)
             for n in str(row.get("name_value") or "").splitlines()}
    names = sorted(n for n in names if n.endswith("." + root))[:SUBDOMAINS_MAX]
    if not names:
        return []
    return [_domain_result(entity, "Certificates", "https://crt.sh/?q=" + quote(entity.value),
                           ["Names with public certificates: " + ", ".join(names)],
                           [{"relation": "subdomain", "kind": "domain", "value": n} for n in names[:12]])]


# --- Which lookups suit which starting point ---

# A person's name goes only to the sources that say whether it was exposed, and
# an email address only to the breach index. Neither is looked up across sites.
LOOKUPS = {
    EMAIL: (known_breaches,),
    PHONE: (),
    ACCOUNT: (),
    PERSON: (ransomware_victims, public_reports),
    ORGANISATION: (ransomware_victims, public_reports),
    NAME: (ransomware_victims, public_reports),
    DOMAIN: (ransomware_victims, public_reports, dns_records, registration, subdomains),
}
LOOKUP_NAMES = {
    ransomware_victims: TRACKER_LABEL, public_reports: NEWS_LABEL, known_breaches: BREACH_LABEL,
    dns_records: "DNS", registration: "domain registration", subdomains: "certificate index (crt.sh)",
}
# Under pipeline.EXTRA_SOURCE_WAIT, so one slow lookup never loses the others.
LOOKUP_DEADLINE = 26


def subject_sources(entities, deadline=LOOKUP_DEADLINE):
    """Every lookup that suits what the question is about, asked at once and
    live: nothing here is cached. The sources that did not answer are named in
    the result's `unreachable`, so a report never takes silence for an all-clear."""
    tasks = [(lookup, entity) for entity in entities for lookup in LOOKUPS.get(entity.kind, ())]
    if not tasks:
        return Found()
    executor = ThreadPoolExecutor(max_workers=len(tasks))
    try:
        futures = [executor.submit(lookup, entity) for lookup, entity in tasks]
        done, _ = wait(futures, timeout=deadline)
        results, seen = Found(), set()
        for (lookup, _), future in zip(tasks, futures):
            if future not in done or future.exception():
                name = LOOKUP_NAMES.get(lookup, lookup.__name__)
                logger.info("%s did not answer: %s", name,
                            future.exception() if future in done else "too slow")
                if name not in results.unreachable:
                    results.unreachable.append(name)
                continue
            for result in future.result():
                if result["link"] not in seen:
                    seen.add(result["link"])
                    results.append(result)
        return results
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
