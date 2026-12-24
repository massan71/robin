import unicodedata
import requests
import random, re, threading, time
from urllib.parse import urlparse, parse_qs, parse_qsl, urlencode, unquote, quote_plus
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Shared with the scraper, so the Tor proxy and body handling are defined once.
from scrape import (TOR_PROXIES, decode_capped, get_over_tor, no_redirect_target,
                    read_capped, scrub_untrusted_text)

import warnings
warnings.filterwarnings("ignore")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:137.0) Gecko/20100101 Firefox/137.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.7; rv:137.0) Gecko/20100101 Firefox/137.0",
    "Mozilla/5.0 (X11; Linux i686; rv:137.0) Gecko/20100101 Firefox/137.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.3 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36 Edg/135.0.3179.54",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36 Edg/135.0.3179.54"
]

# Checked with real searches over Tor on 2026-12-16: every engine here returned
# parsed .onion result links for unrelated queries.
#
# "form_token": the engine refuses a search that lacks the hidden field its own
# search form carries (Ahmia's anti-bot token) and answers with its homepage.
# fetch_search_results_detailed reads that field from the homepage first.
SEARCH_ENGINES = [
    {"name": "Ahmia", "url": "http://juhanurmihxlp77nkq76byazcldy2hlmovfu2epvl5ankdibsot4csyd.onion/search/?q={query}",
     "form_token": True},
    {"name": "OnionLand", "url": "http://3bbad7fauom4d6sgppalyqddsqbf5u5p56b5k5uk2zxsy3d6ey2jobad.onion/search?q={query}"},
    {"name": "Amnesia", "url": "http://amnesia7u5odx5xbwtpnqk3edybgud5bmiagu75bnqx2crntw5kry7ad.onion/search?query={query}"},
    {"name": "TorNet", "url": "http://tornetupfu7gcgidt33ftnungxzyfq2pygui5qdoyss34xbgx2qruzid.onion/search?q={query}"},
    {"name": "Find Tor", "url": "http://findtorroveq5wdnipkaojfpqulxnkhblymc7aramjzajcvpptd4rjqd.onion/search?q={query}"},
    {"name": "Onionway", "url": "http://oniwayzz74cv2puhsgx4dpjwieww4wdphsydqvf5q7eyz4myjvyw26ad.onion/search.php?s={query}"},
    {"name": "Tor66", "url": "http://tor66sewebgixwhcqfnp5inzp5x5uohhdy3kvtnyfxc2e5mxiuh34iid.onion/search?q={query}"},
    # Torgol moved its results from /?q= (now the landing page) to /search.
    {"name": "Torgol", "url": "http://torgolnpeouim56dykfob6jh5r2ps2j73enc42s2um4ufob3ny4fcdyd.onion/search?q={query}"},
    {"name": "The Deep Searches", "url": "http://searchgf7gdtauh7bhnbyed4ivxqmuoat3nm6zfrg3ymkq6mtnpye3ad.onion/search?q={query}"},
    {"name": "Torch", "url": "http://torchdeedp3i2jigzjdmfpn5ttjhthh5wbmda2rr3jvqjg5p77c54dqd.onion/search?query={query}&action=search"},
    {"name": "Tordex", "url": "http://tordexpmg4xy32rfp4ovnz7zq5ujoejwq2u26uxxtkscgo5u3losmeid.onion/search?query={query}"},
    {"name": "Not Evil", "url": "http://notevil2ebbr5xjww6nryjta7bycbriyi2vh7an3wcuovlznvobykmad.onion/search?search={query}"},
    # Added 2026-12-24 after returning different, matching results for two
    # unrelated searches.
    {"name": "TorLib", "url": "http://torlibsiup3f3kntcddqssgep7pomvg6lgdjrhiqkr2fs3rkub43eyid.onion/search/?q={query}"},
    {"name": "Torland", "url": "http://torlbmqwtudkorme6prgfpmsnile7ug2zm4u3ejpcncxuhpu4k2j4kyd.onion/index.php?a=search&q={query}"},
]

# Engines that were offline when last tried (2026-12-24). They are tested again
# on every connection (refresh_engines) and searched while they answer.
STANDBY_ENGINES = [
    {"name": "Haystak", "url": "http://haystak5njsmn2hqkewecpaxetahtwhsbsa64jom2k22z5afxhnpxfid.onion/?q={query}"},
    {"name": "Torgle", "url": "http://iy3544gmoeclh5de6gez2256v6pjh4omhpqdh2wpeeppjtvqmjhkfwad.onion/torgle/?query={query}"},
    {"name": "Kaizer", "url": "http://kaizerwfvp5gxu6cppibp7jhcqptavq3iqef66wbxenh6a2fklibdvid.onion/search?q={query}"},
    {"name": "Anima", "url": "http://anima4ffe27xmakwnseih3ic2y7y3l6e7fucwk4oerdn4odf7k74tbid.onion/search?q={query}"},
    {"name": "Tornado", "url": "http://tornadoxn3viscgz647shlysdy7ea5zqzwda7hierekeuokh5eh5b3qd.onion/search?q={query}"},
    {"name": "OSS", "url": "http://3fzh7yuupdfyjhwt3ugzqqof6ulbcl27ecev33knxe3u7goi3vfn2qqd.onion/oss/index.php?search={query}"},
]

# Tried and left out on purpose; do not add these back:
#   Excavator: opaque /out/<token> links, and abuse-material ads on its results.
#   Deep Dark Search Engine (Our Realm): returned links the abuse filter flagged.
#   Googlonion, TorSearch: the same links or adverts whatever is searched.
#   The many "haystak" lookalikes: clones of the one address above.

DEFAULT_SEARCH_ENGINES = [e["url"] for e in SEARCH_ENGINES]

# Connect and read timeouts. A slow engine can need most of 30 seconds to
# connect, and one that has not answered by then will not answer a retry.
ENGINE_TIMEOUT = (30, 40)

# Every engine is queried at once: each is a separate onion service, and with
# fewer workers than engines a dead one holds a worker for its whole timeout
# while live ones queue behind it (measured: 176 s with 4 workers, 16 engines).
ENGINE_WORKERS_MAX = 48

# Live engines answer in well under 5 s over Tor. A search stops waiting at
# this point and reports the stragglers as failed, rather than letting one
# hung engine (one took 126 s) set the pace of every search.
SEARCH_DEADLINE = 25


def get_tor_session():
    session = requests.Session()
    retry = Retry(
        total=3,
        read=3,
        connect=0,
        backoff_factor=0.5,
        status_forcelist=[500, 502, 503, 504]
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.proxies = dict(TOR_PROXIES)
    # Environment proxy variables would otherwise win over session.proxies and
    # route the engines (and health.py's pings, which borrow this) around Tor.
    session.trust_env = False
    # Never resolve redirects inside requests: it reads a 3xx body in full to
    # do so. get_over_tor follows them itself, unread (see scrape.py).
    session.get_redirect_target = no_redirect_target
    return session

ONION_URL_RE = re.compile(r'https?://[a-z0-9.-]+\.onion[^\s"\'<>]*', re.IGNORECASE)

# Hosts of the engines Robin queries: a result on one is another engine's page,
# not a target. Matched on host, not path, since /index.php and /search.php are
# also the landing paths of most PHP onion forums and markets.
_ENGINE_HOSTS = {
    (urlparse(e["url"]).hostname or "").lower() for e in SEARCH_ENGINES + STANDBY_ENGINES
}


def _is_onion_host(url):
    """True when the host a request would reach ends in .onion."""
    return (urlparse(url).hostname or "").lower().endswith(".onion")


def _extract_target_onion(href, engine_host):
    """Return the external .onion URL an anchor points at, or None."""
    if not href:
        return None

    parsed = urlparse(href)
    # A redirect wrapper is on the engine's host (or relative to it) and carries
    # the target in a query parameter. parse_qs splits on & and percent-decodes,
    # so the engine's own parameters do not end up glued onto the target.
    if not (parsed.hostname or "") or (parsed.hostname or "").lower() == engine_host:
        for values in parse_qs(parsed.query).values():
            for value in values:
                for nested in ONION_URL_RE.findall(value):
                    host = (urlparse(nested).hostname or "").lower()
                    if _is_onion_host(nested) and host != engine_host:
                        return nested

    candidates = [u for u in (ONION_URL_RE.findall(href)
                              or ONION_URL_RE.findall(unquote(href)))
                  if _is_onion_host(u)]
    if not candidates:
        return None

    for url in candidates:
        if (urlparse(url).hostname or "").lower() != engine_host:
            return url

    # Everything matched points back at the engine: unwrap a redirect target
    # from the query string if there is one, otherwise it is internal navigation.
    for values in parse_qs(urlparse(candidates[0]).query).values():
        for value in values:
            for nested in ONION_URL_RE.findall(unquote(value)):
                host = (urlparse(nested).hostname or "").lower()
                if _is_onion_host(nested) and host != engine_host:
                    return nested
    return None


MAX_TITLE_CHARS = 200


def _is_useful_title(title):
    """A title is usable if it has some length and any alphanumeric character."""
    return bool(title) and len(title) >= 4 and any(ch.isalnum() for ch in title)


def _trim_title(title):
    return title if len(title) <= MAX_TITLE_CHARS else title[:MAX_TITLE_CHARS].rstrip() + "..."


# The most of one engine result page Robin will read.
SEARCH_PAGE_MAX_BYTES = 2 * 1024 * 1024


# What one engine did with a query. "empty" is an engine that answered and
# parsed to nothing, which is a real answer and not the same as one that never
# answered at all.
ENGINE_OK = "ok"
ENGINE_EMPTY = "empty"
ENGINE_FAILED = "failed"

_ENGINE_NAMES = {engine["url"]: engine["name"] for engine in SEARCH_ENGINES + STANDBY_ENGINES}


def _engine_name(endpoint):
    return _ENGINE_NAMES.get(endpoint) or (urlparse(endpoint).hostname or str(endpoint))


def _engine_record(endpoint, status, links=None, http_status=None, error=""):
    links = list(links or [])
    return {"engine": _engine_name(endpoint), "status": status, "results": len(links),
            "http_status": http_status, "error": error, "links": links}


_FORM_TOKEN_ENDPOINTS = {e["url"] for e in SEARCH_ENGINES if e.get("form_token")}

# How long a form token read from an engine's homepage is reused. Ahmia's
# changes rarely; re-reading it on every query would double the requests.
FORM_TOKEN_TTL_SECONDS = 600
# Only a few short hidden fields are expected. These caps keep a hostile
# homepage from stuffing the query string.
_FORM_TOKEN_MAX_FIELDS = 5
_FORM_TOKEN_MAX_CHARS = 128
_form_token_cache = {}
_form_token_lock = threading.Lock()


def _form_token_params(session, url, headers):
    """The hidden fields of an engine's search form, read from its homepage.

    Returns a list of (name, value) pairs, or [] when there are none or the
    homepage cannot be read: the search then goes out without them.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    now = time.monotonic()
    with _form_token_lock:
        cached = _form_token_cache.get(host)
        if cached and now - cached[0] < FORM_TOKEN_TTL_SECONDS:
            return cached[1]

    home = "{}://{}/".format(parsed.scheme, parsed.netloc)
    try:
        response, _ = get_over_tor(session, home, allow_clearweb=False,
                                   headers=headers, timeout=ENGINE_TIMEOUT)
    except Exception:
        # No token is not fatal: the search itself still goes out and its
        # own outcome is what the engine record reports.
        return []
    try:
        if response.status_code != 200:
            return []
        html = decode_capped(response, read_capped(response, SEARCH_PAGE_MAX_BYTES))
    except Exception:
        return []
    finally:
        response.close()

    search_path = parsed.path.rstrip("/")
    fields = []
    for form in BeautifulSoup(html, "html.parser").find_all("form"):
        action = urlparse(form.get("action") or "").path.rstrip("/")
        if action and action != search_path:
            continue
        for field in form.find_all("input", type="hidden"):
            name, value = field.get("name") or "", field.get("value") or ""
            if name and len(name) <= _FORM_TOKEN_MAX_CHARS and len(value) <= _FORM_TOKEN_MAX_CHARS:
                fields.append((name, value))
        break
    fields = fields[:_FORM_TOKEN_MAX_FIELDS]
    if fields:
        with _form_token_lock:
            _form_token_cache[host] = (now, fields)
    return fields


def fetch_search_results_detailed(endpoint, query):
    """Query one engine and return a record of what came back.

    Keys: ``engine``, ``status`` (an ENGINE_* constant), ``results`` (a count),
    ``http_status``, ``error`` and ``links``.
    """
    url = endpoint.format(query=query)
    headers = {"User-Agent": random.choice(USER_AGENTS)}
    session = get_tor_session()

    try:
        if endpoint in _FORM_TOKEN_ENDPOINTS:
            token = _form_token_params(session, url, headers)
            if token:
                url += ("&" if "?" in url else "?") + urlencode(token)
        # Engines are onion services and nothing opts them into clearweb, so a
        # redirect off the onion space is refused (RedirectRefused lands in
        # the except below). An engine that moved to another onion is followed.
        response, _ = get_over_tor(session, url, allow_clearweb=False,
                                   headers=headers, timeout=ENGINE_TIMEOUT)
        try:
            if response.status_code != 200:
                return _engine_record(endpoint, ENGINE_FAILED,
                                      http_status=response.status_code,
                                      error="http {}".format(response.status_code))
            # Capped like every body on a Tor path: an engine is a remote
            # server, and a hostile or compromised one can answer with an
            # endless page. Result pages are tens of kilobytes.
            html = decode_capped(response, read_capped(response, SEARCH_PAGE_MAX_BYTES))
        finally:
            response.close()

        soup = BeautifulSoup(html, "html.parser")
        engine_host = (urlparse(url).hostname or "").lower()
        links = []

        for a in soup.find_all("a"):
            try:
                target = _extract_target_onion(a.get("href"), engine_host)
                if not target:
                    continue
                if (urlparse(target).hostname or "").lower() in _ENGINE_HOSTS:
                    continue
                # Anchor text is the engine's, so it is scrubbed on the way in.
                title = scrub_untrusted_text(a.get_text(strip=True)).strip()
                if not _is_useful_title(title):
                    continue
                links.append({"title": title, "link": target})
            except Exception:
                continue
        status = ENGINE_OK if links else ENGINE_EMPTY
        return _engine_record(endpoint, status, links, http_status=200)
    except Exception as exc:
        return _engine_record(endpoint, ENGINE_FAILED, error=str(exc)[:200])


# Parameters that identify a referrer or campaign rather than the content.
_TRACKING_PARAMS = {
    "utm", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "ref", "referrer", "fbclid", "gclid", "yclid", "msclkid", "src",
}


def _dedup_key(link):
    """Identity of a page, keeping the query string minus tracking parameters."""
    parsed = urlparse(link or "")
    kept = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    query = urlencode(sorted(kept), doseq=True)
    return "{}://{}{}{}".format(
        parsed.scheme,
        unquote(parsed.hostname or "").lower(),
        unquote(parsed.path).rstrip("/"),
        "?" + query if query else "",
    )


# How many results one onion host may contribute.
MAX_RESULTS_PER_HOST = 3


def _result_host(link):
    try:
        return unquote(urlparse(link or "").hostname or "").lower()
    except Exception:
        return ""


# Child sexual abuse material: never listed, filtered or scraped. Only
# unambiguous patterns, so an adult or leak title is not dropped with them.
_ABUSE_MATERIAL = re.compile(
    r"child\W{0,3}(?:porn|sex|rape|nud)"
    r"|(?:rape|porn|sex)\W{0,3}child"
    r"|\bpedo(?:phil\w*|s)?\b"
    r"|\bpthc\b|\bjailbait\b|\bpreteens?\b|\blolitas?\b|\bhurtcore\b"
    r"|\bkidflix|\bonly\W{0,3}kids"
    r"|\bkid(?:s|dy|die)?\W{0,3}(?:porn|sex|nud)"
    r"|\bunderage\W{0,3}(?:porn|sex|nud|girls?|boys?)"
    r"|\bcp\W{0,3}(?:porn|videos?|links?|archive|collection)\b"
    r"|\bcsam\b",
    re.IGNORECASE)


def is_abuse_material(result) -> bool:
    """True when a result's title or link names child sexual abuse material."""
    link = result.get("link") or ""
    text = "{} {} {}".format(result.get("title") or "", link, unquote(link))
    return bool(_ABUSE_MATERIAL.search(text))


TOR_BOOTSTRAP_MARK = "Bootstrapped 100%"


def tor_bootstrapped(log_path) -> bool:
    """True when Tor's log says it can build circuits, or there is no log to read.

    The SOCKS port opens about twenty seconds earlier, and a search started in
    that window loses engines.
    """
    if not log_path:
        return True
    try:
        with open(log_path, "r", errors="replace") as handle:
            return TOR_BOOTSTRAP_MARK in handle.read()
    except OSError:
        return True


def engines_unreachable(stats) -> bool:
    """True when no engine replied at all and at least one failed: a search
    that did not run, not an empty dark web."""
    return (stats.get("engines_answered", 0) + stats.get("engines_empty", 0) == 0
            and stats.get("engines_failed", 0) > 0)


def _deduplicate(results):
    """Collapse tracker-tagged and percent-encoded variants of one page."""
    seen_links = set()
    unique_results = []
    for res in results:
        link = res.get("link") or ""
        try:
            clean_link = _dedup_key(link)
        except Exception:
            clean_link = link.rstrip("/")
        if clean_link not in seen_links:
            seen_links.add(clean_link)
            unique_results.append(res)
    return unique_results


# Words that say nothing about what a result is about.
_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
    "has", "have", "not", "but", "you", "your", "our", "its", "all", "any",
    "can", "will", "about", "into", "over", "how", "what", "who", "why",
    "onion", "http", "https", "www", "html", "php", "index", "search",
}


# Words that say what kind of page is wanted, not whose. Half the dark web
# calls itself a "leak", so a title with only these words matches nothing in
# particular: they count a quarter as much as a name.
_GENERIC_TERMS = {
    "leak", "leaks", "leaked", "dump", "dumps", "breach", "breaches", "breached",
    "data", "database", "databases", "credentials", "creds", "passwords", "password",
    "hacked", "hack", "combolist", "combo", "sale", "sell", "selling", "forum", "forums",
    "market", "shop", "victims", "victim", "files", "accounts", "info", "information",
    "com", "net", "org", "example", "investigation", "news", "new", "latest", "recent",
}
_GENERIC_WEIGHT = 0.25


def _coverage(terms, words):
    """The weighted share of a query's terms a result contains."""
    if not terms:
        return 0.0
    weights = [(_GENERIC_WEIGHT if t in _GENERIC_TERMS else 1.0) for t in terms]
    return sum(w for t, w in zip(terms, weights) if _term_in(t, words)) / sum(weights)


def _terms(text):
    """Lowercase words of three or more characters, minus stopwords."""
    # Accents folded first, so "Nestlé" and "nestle" are the same word.
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return [w for w in re.findall(r"[a-z0-9]+", folded.lower())
            if len(w) >= 3 and w not in _STOPWORDS]


def _term_in(term, words):
    """A crude stem match: "leaks", "leaked" and "leak" all match "leak"."""
    stem = term[:5] if len(term) > 5 else term
    return any(w.startswith(stem) for w in words)


def _rank_results(results, query):
    """Merge duplicates and order the results most relevant first.

    A result scores for the query words in its title and address (most), for
    each extra engine that returned it (independent engines agreeing on a page
    is a strong signal), and for a high place in an engine's own list. Ties keep
    engine order. Input items carry `_engine` and `_pos`; output items do not.
    This runs before the user's result cap, so the cap keeps the best results
    rather than those of whichever engines answered first.
    """
    queries = [query] if isinstance(query, str) else list(query)
    term_sets = [list(dict.fromkeys(_terms(q))) for q in queries]
    term_sets = [t for t in term_sets if t] or [[]]
    groups = {}
    for item in results:
        link = item.get("link") or ""
        try:
            key = _dedup_key(link)
        except Exception:
            key = link.rstrip("/")
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "result": {k: v for k, v in item.items() if not k.startswith("_")},
                "engines": set(), "best": item.get("_pos", 0), "first": len(groups),
            }
        group["engines"].add(item.get("_engine"))
        group["best"] = min(group["best"], item.get("_pos", 0))

    def score(group):
        result = group["result"]
        words = _terms(result.get("title", "") + " " + unquote(urlparse(result.get("link", "")).path))
        coverage = max(_coverage(terms, words) for terms in term_sets)
        agreement = min(len(group["engines"]) - 1, 3)
        position = 1.0 / (1 + group["best"] / 5)
        return 3.0 * coverage + 1.0 * agreement + 0.5 * position

    ranked = sorted(groups.values(), key=lambda g: (-score(g), g["first"]))
    return [g["result"] for g in ranked]


def subject_terms(queries):
    """The name every query shares: what the question is about.

    "nestle leak", "nestle breach", "nestle.com" -> ["nestle"]. Generic words
    (leak, dump, forum) never count. A topic question whose queries share no
    name ("carding shop", "cvv dumps") has no subject and returns [].
    """
    queries = [q for q in queries if q]
    if not queries:
        return []
    per_query = [set(t for t in _terms(q) if t not in _GENERIC_TERMS and not t.isdigit())
                 for q in queries]
    counts = {}
    for terms in per_query:
        for term in terms:
            counts[term] = counts.get(term, 0) + 1
    # Shared by at least half the queries (all of them when there are two).
    need = max(1, (len(queries) + 1) // 2) if len(queries) > 2 else len(queries)
    # In the order they were written, so "topps tiles" stays that name.
    return [t for t in dict.fromkeys(w for q in queries for w in _terms(q))
            if counts.get(t, 0) >= need]


def merge_result_lists(result_lists, queries, per_host_limit=None):
    """Several finished searches as one ranked list (the AI's second round).

    A page found by more than one round counts as found by more than one
    engine: the rounds searched differently and agreed on it.
    """
    tagged = [dict(result, _engine="round%d" % n, _pos=pos)
              for n, results in enumerate(result_lists)
              for pos, result in enumerate(results)]
    limit = MAX_RESULTS_PER_HOST if per_host_limit is None else per_host_limit
    return _cap_per_host(_rank_results(tagged, queries), limit)


def _cap_per_host(results, per_host_limit):
    """Keep at most `per_host_limit` results per host, in the order given.

    Order is what makes this safe to apply after dedup: each host keeps the
    first hits an engine returned for it, which are the ones it ranked highest.
    """
    if not per_host_limit or per_host_limit <= 0:
        return list(results)
    kept = []
    counts = {}
    for res in results:
        host = _result_host(res.get("link"))
        if counts.get(host, 0) >= per_host_limit:
            continue
        counts[host] = counts.get(host, 0) + 1
        kept.append(res)
    return kept


def encode_query(refined_query):
    """Make a refined query safe to drop into an engine's URL template.

    Every engine takes its terms as a `+`-separated query parameter.
    """
    # quote_plus escapes a literal + (which would decode to a space) and an &
    # (which would split the engine's URL), so identifiers arrive verbatim.
    return quote_plus(refined_query or "")


def _merge_engine_records(endpoint, records):
    """One engine's record across several queries: it answered if any did."""
    links = [dict(link, _pos=pos) for record in records for pos, link in enumerate(record["links"])]
    statuses = [record["status"] for record in records]
    status = (ENGINE_OK if ENGINE_OK in statuses
              else ENGINE_EMPTY if ENGINE_EMPTY in statuses else ENGINE_FAILED)
    http_status = next((r["http_status"] for r in records if r.get("http_status")), None)
    error = "" if status != ENGINE_FAILED else next((r["error"] for r in records if r["error"]), "")
    return _engine_record(endpoint, status, links, http_status=http_status, error=error)


# --- Keeping the engine list current ---

# How long one test of the standby engines holds.
ENGINE_REFRESH_SECONDS = 600
_standby = {"live": [], "checked": None, "started": None}
_standby_lock = threading.Lock()


def active_engines():
    """Every engine to ask now: the regular ones and any standby one that is back."""
    return DEFAULT_SEARCH_ENGINES + [e for e in _standby["live"] if e not in DEFAULT_SEARCH_ENGINES]


def _engine_works(endpoint):
    """Whether an engine answers two unrelated searches with different results."""
    found = []
    for query in ("ransomware", "library"):
        record = fetch_search_results_detailed(endpoint, encode_query(query))
        found.append({link["link"] for link in record["links"]})
    return len(found[0]) >= 3 and found[0] != found[1]


def refresh_engines(deadline=60):
    """Test every standby engine over Tor and search with the ones that work.

    The regular engines need no test: every search asks all of them, live.
    Returns the names of the standby engines now in use.
    """
    executor = ThreadPoolExecutor(max_workers=len(STANDBY_ENGINES))
    try:
        futures = {executor.submit(_engine_works, e["url"]): e["url"] for e in STANDBY_ENGINES}
        done, _ = wait(futures, timeout=deadline)
        live = {futures[f] for f in done if not f.exception() and f.result()}
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    with _standby_lock:
        _standby["live"] = [e["url"] for e in STANDBY_ENGINES if e["url"] in live]
        _standby["checked"] = time.time()
    return [_engine_name(url) for url in _standby["live"]]


def refresh_in_background(max_age=ENGINE_REFRESH_SECONDS):
    """Refresh the engine list without making anyone wait, at most every `max_age` s."""
    with _standby_lock:
        now = time.time()
        if _standby["started"] is not None and now - _standby["started"] < max_age:
            return False
        _standby["started"] = now
    threading.Thread(target=refresh_engines, daemon=True).start()
    return True


def get_search_results_detailed(refined_query, max_workers=5, per_host_limit=None,
                                deadline=None):
    """The results, plus what the engines did to produce them.

    `refined_query` is one query or a list of them (the AI's search plan): every
    query goes to every engine at once, and the results are merged, so several
    phrasings cost no more time than one.

    Returns ``{"results": [...], "stats": {...}}``. The stats separate a thin
    search from a broken one and count what each filter removed, with one
    record per engine whatever the number of queries. Results come most
    relevant first (see `_rank_results`), so a caller that keeps only the first
    N keeps the best N.

    `max_workers` is a floor, not a cap, and the search returns after
    `deadline` seconds (default SEARCH_DEADLINE) with whatever has answered.
    """
    queries = [refined_query] if isinstance(refined_query, str) else [q for q in refined_query if q]
    if not queries:
        queries = [""]
    limit = MAX_RESULTS_PER_HOST if per_host_limit is None else per_host_limit
    deadline = SEARCH_DEADLINE if deadline is None else deadline
    endpoints = active_engines()
    order = {endpoint: index for index, endpoint in enumerate(endpoints)}
    tasks = [(endpoint, qi) for endpoint in endpoints for qi in range(len(queries))]
    workers = max(1, min(max(int(max_workers), len(tasks)), ENGINE_WORKERS_MAX))
    per_engine = {endpoint: [None] * len(queries) for endpoint in endpoints}
    # Not a `with` block: leaving one waits for every worker, which is exactly
    # the hung engine the deadline exists to stop waiting for. Stragglers end
    # on their own timeout in the background; their results are dropped.
    executor = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {executor.submit(fetch_search_results_detailed, endpoint,
                                   encode_query(queries[qi])): (endpoint, qi)
                   for endpoint, qi in tasks}
        done, pending = wait(futures, timeout=deadline)
        for future in done:
            endpoint, qi = futures[future]
            try:
                record = future.result()
            except Exception as exc:  # A worker that died is a failed engine.
                record = _engine_record(endpoint, ENGINE_FAILED, error=str(exc)[:200])
            per_engine[endpoint][qi] = record
        for future in pending:
            future.cancel()
            endpoint, qi = futures[future]
            per_engine[endpoint][qi] = _engine_record(
                endpoint, ENGINE_FAILED, error="no answer within {} s".format(deadline))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    # In engine order, each link tagged with its engine and its place in that
    # engine's list, so ranking does not depend on which engine finished first.
    records = []
    for endpoint in sorted(per_engine, key=lambda e: order.get(e, len(order))):
        got = [r for r in per_engine[endpoint] if r is not None]
        record = got[0] if len(got) == 1 else _merge_engine_records(endpoint, got)
        records.append((order.get(endpoint, len(order)), record))
    raw = [dict(link, _engine=record["engine"], _pos=link.get("_pos", pos))
           for _, record in records for pos, link in enumerate(record["links"])]

    clean = [dict(result, title=_trim_title(result["title"]))
             for result in raw if not is_abuse_material(result)]
    deduped = _rank_results(clean, queries)
    kept = _cap_per_host(deduped, limit)
    engines = [record for _, record in records]

    def count(status):
        return sum(1 for record in engines if record["status"] == status)

    return {
        "results": kept,
        "stats": {
            "engines_queried": len(endpoints),
            "engines_answered": count(ENGINE_OK),
            "engines_empty": count(ENGINE_EMPTY),
            "engines_failed": count(ENGINE_FAILED),
            "results_raw": len(raw),
            "results_dropped_abuse": len(raw) - len(clean),
            "results_after_dedup": len(deduped),
            "results_kept": len(kept),
            "distinct_hosts": len({_result_host(r.get("link")) for r in kept}),
            "per_host_limit": limit,
            # Per engine, in the order SEARCH_ENGINES lists them. The links
            # themselves are in "results", not repeated here.
            "engines": [{k: v for k, v in record.items() if k != "links"}
                        for record in engines],
        },
    }
