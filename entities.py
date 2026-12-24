"""What an investigation starts from, and whether a page is about it.

A link-analysis tool works on typed things: a person, an email address, a phone
number, a social account, a domain, an organisation. The type decides which
lookups make sense (see lookups.py) and what counts as a match. A page is about
a person only when it has their whole name in one place, about a phone number
however it is punctuated, about an address or handle only when it has exactly
that one.

Nothing here touches the network or a model.
"""

import difflib
import re
import unicodedata
from dataclasses import dataclass

PERSON = "person"
ORGANISATION = "organisation"
EMAIL = "email"
PHONE = "phone"
ACCOUNT = "account"
DOMAIN = "domain"
# A name whose type nobody stated: a group, a product, a company.
NAME = "name"
# A CVE id or a file hash: matched exactly, with no lookups of its own.
ARTIFACT = "artifact"

KINDS = (PERSON, ORGANISATION, EMAIL, PHONE, ACCOUNT, DOMAIN, NAME)
KIND_LABELS = {
    PERSON: "Person", ORGANISATION: "Organisation", EMAIL: "Email address",
    PHONE: "Phone number", ACCOUNT: "Social account", DOMAIN: "Domain", NAME: "Name",
    ARTIFACT: "Identifier",
}
# The kinds that are one exact string, not words.
IDENTIFIERS = (EMAIL, PHONE, ACCOUNT, DOMAIN, ARTIFACT)

# "Topps Tiles plc" and "Topps Tiles" are one name.
_LEGAL_FORMS = {
    "plc", "ltd", "limited", "llc", "llp", "inc", "corp", "corporation", "co", "company",
    "spa", "srl", "sas", "gmbh", "ag", "kg", "se", "sa", "bv", "nv", "ab", "oy", "as",
}
_NAME_NOISE = _LEGAL_FORMS | {"the", "of", "and", "de", "di", "da", "del", "van", "von", "der"}

_WORD_RE = re.compile(r"[^\W_]+")

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@(?:[\w-]+\.)+[a-z]{2,24}(?![\w-])", re.I)
_PHONE_RE = re.compile(r"(?<![\w.+@/-])(?:\+|00)?\(?\d[\d ().\-/]{5,22}\d(?![\w@])")
_DATE_RE = re.compile(r"(?:19|20)\d{2}[-/. ]?\d{2}[-/. ]?\d{2}|\d{1,2}[-/. ]\d{1,2}[-/. ](?:19|20)\d{2}")
_ARTIFACT_RE = re.compile(r"\bCVE-\d{4}-\d{4,}\b|\b(?:[a-f0-9]{64}|[a-f0-9]{40}|[a-f0-9]{32})\b", re.I)
_IP_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
_HANDLE = r"[A-Za-z0-9_](?:[\w.-]{0,37}[A-Za-z0-9_])?"
_AT_HANDLE_RE = re.compile(r"(?<![\w.@/+-])@(" + _HANDLE + r")(?![\w@])")
_DOMAIN_RE = re.compile(r"(?<![\w@./-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}(?![\w@-])", re.I)

# Endings common enough to read "acme.com" as a domain and "john.doe" as not.
_TLDS = {
    "com", "net", "org", "info", "biz", "edu", "gov", "mil", "int", "app", "dev", "shop",
    "online", "site", "store", "tech", "cloud", "xyz", "club", "live", "news", "agency",
    "bank", "finance", "health", "group", "global", "digital", "media", "onion",
}

_PLATFORMS = {
    "instagram.com": "Instagram", "twitter.com": "X", "x.com": "X", "facebook.com": "Facebook",
    "linkedin.com": "LinkedIn", "tiktok.com": "TikTok", "github.com": "GitHub",
    "gitlab.com": "GitLab", "t.me": "Telegram", "telegram.me": "Telegram",
    "reddit.com": "Reddit", "youtube.com": "YouTube", "threads.net": "Threads",
    "threads.com": "Threads", "bsky.app": "Bluesky", "vk.com": "VK", "keybase.io": "Keybase",
    "twitch.tv": "Twitch", "snapchat.com": "Snapchat", "medium.com": "Medium",
    "pinterest.com": "Pinterest", "mastodon.social": "Mastodon",
}
_SOCIAL_URL_RE = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.|m\.|mobile\.|old\.)?(" +
    "|".join(re.escape(host) for host in _PLATFORMS) +
    r")/(?:in/|u/|user/|add/|profile/|c/)?@?(" + _HANDLE + r")/?", re.I)
# First path parts that are a site's own pages, not somebody's account.
_NOT_HANDLES = {
    "home", "explore", "search", "login", "signup", "share", "sharer", "intent", "hashtag",
    "watch", "p", "reel", "reels", "stories", "groups", "pages", "events", "company", "jobs",
    "joinchat", "s", "r", "i", "about", "help", "settings", "status", "channel", "playlist",
    "sharer.php", "profile.php", "dialog", "plugins", "tr", "privacy", "terms",
}


def fold(text):
    """Lowercase with accents removed; letters of every script are kept."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _words(text):
    return [fold(w) for w in _WORD_RE.findall(unicodedata.normalize("NFC", str(text or "")))]


def _digits(text):
    return re.sub(r"\D", "", str(text or ""))


def _phone_core(digits):
    """The part of a number that is the same however it is written: the last
    nine digits, which leaves out country codes and trunk zeros."""
    return digits.lstrip("0")[-9:]


@dataclass(frozen=True)
class Entity:
    """One typed thing: what an investigation starts from, or found."""

    kind: str
    value: str
    platform: str = ""

    @property
    def label(self):
        """How a person would write it."""
        if self.kind == ACCOUNT:
            return "@{}{}".format(self.value, " ({})".format(self.platform) if self.platform else "")
        return self.value

    @property
    def key(self):
        """Equal for two spellings of one thing."""
        if self.kind == PHONE:
            return (PHONE, _phone_core(_digits(self.value)))
        if self.kind in (PERSON, ORGANISATION, NAME):
            return (NAME, " ".join(self.words))
        return (self.kind, fold(self.value))

    @property
    def words(self):
        """The words of a name a page has to contain, legal forms left out."""
        # "S.p.A." is one legal form, not three words.
        text = re.sub(r"\b(?:[A-Za-z]\.){2,}", lambda m: m.group(0).replace(".", ""), self.value)
        words = _words(text)
        kept = [w for w in words if w not in _NAME_NOISE]
        return kept or words

    @property
    def phrase(self):
        """The name as others write it: "Topps Tiles plc" is reported on as
        "Topps Tiles", and a domain by its brand."""
        if self.kind == DOMAIN:
            return self.value.lower().split(".")[0]
        parts = self.value.split()
        while len(parts) > 1 and re.sub(r"[\W_]", "", fold(parts[-1])) in _LEGAL_FORMS:
            parts.pop()
        return " ".join(parts).strip(" ,;")

    def spans(self, text):
        """Where `text` (NFC-normalised) names this entity, as (start, end)."""
        text = str(text or "")
        if self.kind == EMAIL:
            return self._exact(text, r"(?<![\w.+-]){}(?![\w-]|\.\w)")
        if self.kind == ARTIFACT:
            return self._exact(text, r"(?<![\w-]){}(?![\w-])")
        if self.kind == ACCOUNT:
            return self._exact(text, r"(?<![\w.-]){}(?![\w-]|\.\w)")
        if self.kind == PHONE:
            core = _phone_core(_digits(self.value))
            return [m.span() for m in _PHONE_RE.finditer(text)
                    if core and len(_digits(m.group(0))) <= 15
                    and _digits(m.group(0)).endswith(core)]
        if self.kind == DOMAIN:
            found = self._exact(text, r"(?<![\w-]){}(?![\w-]|\.\w)")
            brand = self.value.lower().split(".")[0]
            return found or (_name_spans([brand], text, loose=True) if len(brand) >= 4 else [])
        return _name_spans(self.words, text, loose=self.kind != PERSON)

    def names(self, text):
        """Whether `text` is about this entity."""
        return bool(self.spans(unicodedata.normalize("NFC", str(text or ""))))

    def _exact(self, text, pattern):
        return [m.span() for m in
                re.finditer(pattern.format(re.escape(self.value)), text, re.I)]

    def queries(self):
        """The forms worth typing into a search engine, most exact first."""
        value = self.value.lower()
        if self.kind == EMAIL:
            # The mailbox name alone is worth a search only when it is unusual:
            # "max" finds everybody called Max.
            mailbox = value.split("@")[0]
            return [value] + ([mailbox] if len(mailbox) >= 8 or re.search(r"\d", mailbox) else [])
        if self.kind == PHONE:
            digits = _digits(self.value)
            national = digits.lstrip("0")
            forms = [("+" if self.value.strip().startswith("+") else "") + digits, digits]
            if len(national) > 10:
                forms.append(national[-10:])
            return list(dict.fromkeys(forms))
        return [value]

    def splits(self, query):
        """Whether a query has part of this name but not all of it.

        "verdi" alone finds everybody called Verdi. For an email, a name guessed
        from the address ("anna verdi" from anna@verdi.it) does the same; its
        whole domain or its whole username is a fair search.
        """
        if self.kind == EMAIL:
            local, _, domain = self.value.lower().partition("@")
            asked = query.lower()
            if domain in asked:
                return False
            # A short one ("anna") is a first name more often than a username.
            rest = " ".join(w for w in asked.split() if len(local) < 6 or w != local)
            pieces = set(_words(local)) | set(_words(domain.rpartition(".")[0]))
            return bool(pieces & set(_words(rest)))
        if self.kind in IDENTIFIERS or len(self.words) < 2:
            return False
        have = set(_words(query))
        squashed = "".join(self.words)
        if squashed in have:
            return False
        hits = sum(1 for w in self.words if w in have)
        return 0 < hits < len(self.words)


def _name_spans(words, text, loose):
    """Where every word of a name stands together, in any order.

    Together means within two words of each other's place, so a middle name or
    "Verdi, Anna" still counts and two strangers on one long list do not.
    Written as one word ("toppstiles", "annaverdi") counts too. `loose`
    lets a longer word stand for a company or group name ("commerzbankag"),
    never for a person's: Verdi is not Verdini.
    """
    if not words:
        return []
    tokens = [(fold(m.group(0)), m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    needed = set(words)
    window = len(words) + 2 if len(words) > 1 else 1
    squashed = {"".join(words), "".join(reversed(words))}

    def is_word(token, word):
        return token == word or (loose and len(word) >= 5 and token.startswith(word))

    found, i = [], 0
    while i < len(tokens):
        end = None
        joined = ""
        for j in range(i, min(i + 4, len(tokens))):
            joined += tokens[j][0]
            if joined in squashed or (loose and j == i and any(
                    len(s) >= 5 and joined.startswith(s) for s in squashed)):
                end = j
                break
        if end is None and any(is_word(tokens[i][0], w) for w in needed):
            missing = set(needed)
            for j in range(i, min(i + window, len(tokens))):
                missing -= {w for w in missing if is_word(tokens[j][0], w)}
                if not missing:
                    end = j
                    break
        if end is None:
            i += 1
            continue
        found.append((tokens[i][1], tokens[end][2]))
        i = end + 1
    return found


def _is_phone(raw):
    digits = _digits(raw)
    if not 8 <= len(digits) <= 15 or _DATE_RE.fullmatch(raw.strip()) or _IP_RE.fullmatch(raw.strip()):
        return False
    return raw.strip().startswith(("+", "00")) or len(digits) >= 9


def find_identifiers(text, strict_phones=False):
    """Every email, phone number, social account and domain in `text`.

    `strict_phones` keeps only numbers with a country code: on a page full of
    figures, anything else is a guess.
    """
    text = unicodedata.normalize("NFC", str(text or ""))
    found, taken = [], []

    def add(kind, value, span, platform=""):
        if any(span[0] < end and start < span[1] for start, end in taken):
            return
        taken.append(span)
        entity = Entity(kind, value, platform)
        if entity.key not in {e.key for e in found}:
            found.append(entity)

    for m in EMAIL_RE.finditer(text):
        add(EMAIL, m.group(0).lower(), m.span())
    for m in _ARTIFACT_RE.finditer(text):
        add(ARTIFACT, m.group(0), m.span())
    for m in _SOCIAL_URL_RE.finditer(text):
        handle = m.group(2)
        if handle.lower() not in _NOT_HANDLES:
            add(ACCOUNT, handle, m.span(), _PLATFORMS[m.group(1).lower()])
        else:
            taken.append(m.span())
    for m in _AT_HANDLE_RE.finditer(text):
        add(ACCOUNT, m.group(1), m.span())
    for m in _PHONE_RE.finditer(text):
        raw = m.group(0).strip()
        if _is_phone(raw) and (not strict_phones or raw.startswith("+")):
            add(PHONE, raw, m.span())
    for m in _DOMAIN_RE.finditer(text):
        ending = m.group(0).rsplit(".", 1)[-1].lower()
        if len(ending) == 2 or ending in _TLDS:
            add(DOMAIN, m.group(0).lower(), m.span())
    return found


def _typed_by_the_person(value, user_input):
    """Whether the words of `value` are the person's own, typing slips aside.

    A model that answers with a name nobody typed is not followed.
    """
    typed = _words(user_input)
    joined = "".join(typed)
    return bool(_words(value)) and all(
        w in typed or w in joined or difflib.get_close_matches(w, typed, 1, 0.75)
        for w in _words(value))


def starting_points(user_input, suggested=None):
    """What the question is about, as entities; [] for a general topic.

    Exact identifiers are read from the person's own words, so a model cannot
    lose or alter one. `suggested` is the model's reading, a list of
    {"type", "value", "platform"}: it is what tells a person from a company, and
    a bare username from a word. Returns None when neither says anything, so
    the caller can fall back to the searches themselves.
    """
    found = find_identifiers(user_input)
    said_topic = False
    names = []
    for item in suggested if isinstance(suggested, list) else [suggested]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "").strip().lower()
        kind = {"organization": ORGANISATION, "company": ORGANISATION, "username": ACCOUNT,
                "group": NAME}.get(kind, kind)
        value = re.sub(r"\s+", " ", str(item.get("value") or "")).strip().strip("\"'")[:120]
        if kind == "topic":
            said_topic = True
            continue
        if kind not in KINDS or not value or not _typed_by_the_person(value, user_input):
            continue
        if kind == ACCOUNT:
            value = value.lstrip("@")
            if not re.fullmatch(_HANDLE, value):
                continue
            # "john.doe" the model calls a username is not the domain it looks like.
            found = [e for e in found if not (e.kind == DOMAIN and e.value == value.lower())]
        elif kind in (EMAIL, PHONE, DOMAIN):
            continue  # Read from the input above, or not really there.
        entity = Entity(kind, value, str(item.get("platform") or "").strip()[:30])
        if entity.key not in {e.key for e in found + names}:
            names.append(entity)
    if found or names:
        # Exact identifiers first: they are the surest match.
        return (found + names)[:4]
    return [] if said_topic else None


def about_any(entities, text):
    """Whether `text` names at least one of the entities (True with none)."""
    if not entities:
        return True
    text = unicodedata.normalize("NFC", str(text or ""))
    return any(e.spans(text) for e in entities)


def goes_astray(entities, query):
    """Whether a search has a piece of a starting point and none of them whole."""
    return (any(e.splits(query) for e in entities)
            and not any(e.names(query) for e in entities))


def plan_queries(entities, suggested, limit):
    """The searches to run: every starting point itself, then the AI's ideas.

    A suggestion that has only half of somebody's name is dropped.
    """
    exact = [e.queries() for e in entities if e.kind in (EMAIL, PHONE, ACCOUNT)]
    kept = [q for q in suggested if not goes_astray(entities, q)]
    # One the AI already wrote into a search needs no search of its own.
    first = [q[0] for q in exact if not any(q[0].lower() in k.lower() for k in kept)]
    names = [e.queries()[0] for e in entities if e.kind == PERSON]
    rest = [q for forms in exact for q in forms[1:]]
    ordered, seen = [], set()
    for query in first + names + kept + rest or [e.queries()[0] for e in entities]:
        if query and query.lower() not in seen:
            seen.add(query.lower())
            ordered.append(query)
    return ordered[:limit]
