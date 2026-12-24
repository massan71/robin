"""The investigation: refine, search, filter, scrape, summarize, pivots, save."""
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, List, Optional

import store
from config import (
    DEFAULT_CONTENT_CHARS,
    DEFAULT_MAX_RESULTS,
    DEFAULT_MAX_SCRAPE,
    DEFAULT_PRESET,
    DEFAULT_THREADS,
    RobinConfig,
    redact_secrets,
)
from llm import (
    MAX_PLAN_QUERIES,
    filter_results,
    generate_summary,
    get_llm,
    plan_query,
    refine_query,
    review_search,
    suggest_pivots,
)
from llm_utils import BufferedStreamingHandler, response_text
from prompts import PRESETS
from scrape import scrape_multiple
from entities import NAME, Entity, about_any, goes_astray, plan_queries
from links import build_links
from search import (engines_unreachable, get_search_results_detailed, merge_result_lists,
                    subject_terms)

logger = logging.getLogger(__name__)

# The Research Domain setting that lets the AI choose from the question.
PRESET_AUTO = "auto"

# How long a structured source may hold the run after the engines answered.
EXTRA_SOURCE_WAIT = 30
# Named when the lookups as a whole gave no answer, or the engines did not.
ALL_LOOKUPS = "leak-site, breach, domain and news lookups"
ONION_ENGINES = "onion search engines"

STATUS_OK = "ok"
STATUS_NO_RESULTS = "no_results"
# Told apart from no_results: nothing was found out, rather than nothing exists.
STATUS_ENGINES_UNREACHABLE = "engines_unreachable"
STATUS_NOTHING_RELEVANT = "nothing_relevant"
# The filter kept results and the scraper could not read a single one of them:
# every onion service down, slow or refusing. Stopping here is the same honesty
# as nothing_relevant.
STATUS_NOTHING_READABLE = "nothing_readable"

# Stage name -> the phrase a caller puts after "Failed to ..." in the UI's
# error box and the MCP server's failure reply.
STAGE_ACTIONS = {
    "load_llm": "load the selected LLM",
    "refine": "refine the query",
    "search": "search the dark web",
    "filter": "filter the search results",
    "scrape": "scrape the selected pages",
    "summarize": "generate the investigation summary",
}


# Model names that record who wrote a report rather than a model Robin can
# build: robin_save_investigation stores "host", and a run through MCP
# sampling stores "host sampling".
HOST_MODEL_MARKERS = frozenset({"host", "host sampling"})


def followup_model(stored: Optional[str], selected: str,
                   resolvable: Callable[[str], bool]) -> str:
    """The model a follow-up question about a saved report runs on.

    The report's own model when `resolvable` accepts it, so a follow-up sounds
    like the report; otherwise `selected`. A resolver that raises means "no".
    """
    name = (stored or "").strip()
    if not name or name.lower() in HOST_MODEL_MARKERS:
        return selected
    try:
        return name if resolvable(name) else selected
    except Exception:
        return selected


class PipelineError(RuntimeError):
    """A stage failed. Carries which one, and the error underneath."""

    def __init__(self, stage: str, original: Exception):
        self.stage = stage
        self.action = STAGE_ACTIONS.get(stage, stage)
        self.original = original
        super().__init__("Failed to {}: {}".format(self.action, original))


@dataclass
class Investigation:
    """Everything one investigation produced, and what it ran with."""

    query: str
    status: str = STATUS_OK
    refined: str = ""
    # The AI's search plan: every query searched (the refined one first, then
    # any the review round added), the question as it understood it, and what
    # the answer should concentrate on.
    search_queries: List[str] = field(default_factory=list)
    question: str = ""
    focus: str = ""
    # What the question is about, as typed entities ([] for a topic).
    subjects: List[Entity] = field(default_factory=list)
    # Lookups that did not answer, so their silence is not read as "nothing".
    unreachable: List[str] = field(default_factory=list)
    results: List[dict] = field(default_factory=list)
    # What the engines did, when the search reported it: an empty result
    # list means nothing found only if an engine actually answered.
    search_stats: dict = field(default_factory=dict)
    filtered: List[dict] = field(default_factory=list)
    scraped: dict = field(default_factory=dict)
    summary: str = ""
    pivots: List[str] = field(default_factory=list)
    model: str = ""
    preset: str = DEFAULT_PRESET
    preset_label: str = ""
    custom_instructions: str = ""
    # The depth this run actually used, not the defaults it might have used.
    max_results: int = DEFAULT_MAX_RESULTS
    max_scrape: int = DEFAULT_MAX_SCRAPE
    content_chars: int = DEFAULT_CONTENT_CHARS
    threads: int = DEFAULT_THREADS
    started_at: str = ""
    finished_at: str = ""
    # The file `store.save_investigation` wrote, or None when it could not.
    saved_as: Optional[str] = None

    def to_record(self) -> dict:
        """The JSON body written to disk.

        The first seven keys keep their original names so older Robin versions
        can still open these files. Raw scraped text is not persisted.
        """
        return {
            "timestamp": self.started_at,
            "query": self.query,
            "refined_query": self.refined,
            "model": self.model,
            "preset": self.preset_label or self.preset,
            "sources": self.filtered,
            "summary": self.summary,
            "status": self.status,
            "preset_key": self.preset,
            "custom_instructions": self.custom_instructions,
            "results_count": len(self.results),
            "scraped_count": len(self.scraped or {}),
            "max_results": self.max_results,
            "max_scrape": self.max_scrape,
            "content_chars": self.content_chars,
            "threads": self.threads,
            "pivots": self.pivots,
            "finished_at": self.finished_at,
            "search_queries": self.search_queries,
            "question": self.question,
            "focus": self.focus,
            "subjects": [{"kind": e.kind, "value": e.value, "platform": e.platform}
                         for e in self.subjects],
            "links": self.links,
            "unreachable": self.unreachable,
        }

    @property
    def subject(self) -> List[str]:
        """The subjects as a person would write them."""
        return [e.label for e in self.subjects]

    @property
    def links(self) -> List[dict]:
        """What connects a company, domain or group to the kept sources."""
        return build_links(self.subjects, self.filtered)


def _preset_label(preset: str) -> str:
    if preset == PRESET_AUTO:
        return "Auto"
    entry = PRESETS.get(preset)
    return entry[0] if entry else preset


def _fetchable(results):
    """The results whose pages are read; a news headline is not."""
    return [r for r in results if r.get("fetch", True)]


def _query_arg(queries):
    """One query as a string (what a single search always took), several as a tuple."""
    return queries[0] if len(queries) == 1 else tuple(queries)


def _now() -> str:
    return datetime.now().isoformat()


def run_investigation(cfg: Optional[RobinConfig],
                      query: str,
                      model: str,
                      preset: str = DEFAULT_PRESET,
                      custom_instructions: str = "",
                      max_results: int = DEFAULT_MAX_RESULTS,
                      max_scrape: int = DEFAULT_MAX_SCRAPE,
                      content_chars: int = DEFAULT_CONTENT_CHARS,
                      threads: int = DEFAULT_THREADS,
                      on_stage: Optional[Callable[[str, Investigation], None]] = None,
                      on_token: Optional[Callable[[str], None]] = None,
                      search_fn: Optional[Callable] = None,
                      scrape_fn: Optional[Callable] = None,
                      investigations_dir=None,
                      preset_label: Optional[str] = None,
                      llm_factory: Optional[Callable[[], object]] = None,
                      extra_sources: Optional[Callable[[List[str]], List[dict]]] = None,
                      save: bool = True) -> Investigation:
    """Run one investigation start to finish and return it."""
    def build_llm():
        return llm_factory() if llm_factory is not None else get_llm(model, cfg)
    def stage(name):
        if on_stage:
            on_stage(name, inv)
    def search(queries, workers):
        if search_fn is not None:
            return search_fn(queries, workers)
        return get_search_results_detailed(queries, max_workers=workers)

    inv = Investigation(
        query=query,
        model=model,
        preset=preset,
        preset_label=preset_label or _preset_label(preset),
        custom_instructions=custom_instructions or "",
        max_results=max_results,
        max_scrape=max_scrape,
        content_chars=content_chars,
        threads=threads,
        started_at=_now(),
    )

    # Stage 1 - the model
    stage("load_llm")
    try:
        llm = build_llm()
    except Exception as exc:
        raise PipelineError("load_llm", exc) from exc

    # Stage 2 - refine the query
    stage("refine")
    try:
        plan = plan_query(llm, query)
    except Exception as exc:
        raise PipelineError("refine", exc) from exc
    subjects = plan.subjects
    if subjects is None:
        # The model did not say: the name every search shares is the subject.
        shared = subject_terms(plan.queries)
        subjects = [Entity(NAME, " ".join(shared))] if shared else []
    inv.subjects = subjects
    inv.search_queries = plan_queries(subjects, plan.queries, MAX_PLAN_QUERIES)
    inv.refined = inv.search_queries[0]
    inv.question = plan.question
    inv.focus = plan.focus
    if inv.preset == PRESET_AUTO:
        inv.preset = plan.domain or DEFAULT_PRESET
        inv.preset_label = "{} (auto)".format(_preset_label(inv.preset))
    # The lookups that suit the subject (leak-site claims, breaches, domain
    # records) run while the engines search, so they add no waiting.
    extra = {"results": []}
    extra_thread = None
    if extra_sources is not None and subjects:
        def _ask_extra():
            try:
                # Not `or []`: an empty answer still says who did not reply.
                found = extra_sources(subjects)
                found = [] if found is None else found
                extra["unreachable"] = list(getattr(found, "unreachable", ()))
                extra["results"] = list(found)
            except Exception as exc:
                logger.info("Extra source failed (%s).", exc)
        extra_thread = threading.Thread(target=_ask_extra, daemon=True)
        extra_thread.start()

    # What the report and the result filter should concentrate on: the focus
    # the AI read in the question, plus anything the user typed themselves.
    focus = "; ".join(x for x in (inv.focus, (custom_instructions or "").strip()) if x)

    # Stage 3 - search. The `+` encoding lives in the search layer, so this
    # hands over the refined query verbatim.
    stage("search")
    try:
        outcome = search(_query_arg(inv.search_queries), threads)
        inv.results = list(outcome["results"])
        inv.search_stats = dict(outcome["stats"])
    except Exception as exc:
        raise PipelineError("search", exc) from exc

    # The AI looks at what came back. When the results do not look like they
    # answer the question, or reveal a better lead (an alias, a group, a breach
    # name), it searches once more. One extra round at most, so a search stays
    # quick; a failed review or second round just keeps the first.
    if inv.results and not engines_unreachable(inv.search_stats):
        more = review_search(llm, inv.question or query, inv.search_queries, inv.results)
        # Half of a name finds other people and companies.
        more = [q for q in more if not goes_astray(subjects, q)]
        if more:
            inv.search_queries.extend(more)
            stage("search")
            try:
                second = search(_query_arg(more), threads)
                inv.results = merge_result_lists([inv.results, list(second["results"])],
                                                 inv.search_queries)
                inv.search_stats["review_queries"] = more
                inv.search_stats["results_kept"] = len(inv.results)
            except Exception as exc:
                logger.warning("Second search round failed (%s); keeping the first.", exc)

    # The lookups can hold the answer when the onion engines return nothing (a
    # known breach of an email, say), so they are collected before Robin
    # decides that a search came back empty.
    if extra_thread is not None:
        extra_thread.join(timeout=EXTRA_SOURCE_WAIT)
        inv.unreachable = list(extra.get("unreachable", [ALL_LOOKUPS]))
    if not inv.results and not extra["results"]:
        return _finish(inv, STATUS_ENGINES_UNREACHABLE
                       if engines_unreachable(inv.search_stats) else STATUS_NO_RESULTS)

    if engines_unreachable(inv.search_stats):
        inv.unreachable.append(ONION_ENGINES)

    # The user's cap applies before the model is asked to rank anything.
    if len(inv.results) > max_results:
        inv.results = inv.results[:max_results]

    # Stage 4 - filter. When the question names something (a company, a
    # group, an email), results that name it in their title or address are
    # the ones worth opening; the AI chooses among those alone, so a page that
    # only matched "leak" cannot crowd them out. When none names it, the AI
    # sees everything and the report says nothing named it.
    # Claims from a structured source name the subject by construction: they
    # are read whatever the filter picks, first, and keep their record text so
    # the report has the claim even when the group's own site is down.
    source_texts = {}
    # The name a report cites each sourced page by: its link, or a short label
    # where the link is a long redirect (a news feed's).
    cite_as = {}
    sourced = []
    # Leak-site claims count against the page budget; news headlines are
    # read from the feed and do not.
    claims = [r for r in extra["results"] if r.get("fetch", True)][:max_scrape]
    headlines = [r for r in extra["results"] if not r.get("fetch", True)]
    for record in claims + headlines:
        text = record.get("source_text") or ""
        link = record.get("link")
        if link and link not in source_texts:
            source_texts[link] = text
            cite_as[link] = record.get("cite_as") or link
            sourced.append({k: v for k, v in record.items() if k != "source_text"})
    if sourced:
        inv.search_stats["extra_source_results"] = len(sourced)
        known = set(source_texts)
        inv.results = sourced + [r for r in inv.results if r.get("link") not in known]

    # The records are kept whatever the AI picks, so it chooses among the dark
    # web pages alone. Counting a record as "names the subject" would leave
    # every page unopened, since a record always does.
    candidates = [r for r in inv.results if r.get("link") not in source_texts]
    if subjects:
        named = [r for r in candidates
                 if about_any(subjects, "%s %s" % (r.get("title", ""), r.get("link", "")))]
        inv.search_stats["on_subject"] = len(named)
        if named:
            candidates = named
    stage("filter")
    try:
        inv.filtered = list(filter_results(llm, inv.refined, candidates,
                                           limit=max_scrape, question=inv.question or query,
                                           focus=focus) or [])
    except Exception as exc:
        raise PipelineError("filter", exc) from exc

    if sourced:
        picked = [r for r in inv.filtered if r.get("link") not in source_texts]
        budget = max(0, max_scrape - sum(1 for r in sourced if r.get("fetch", True)))
        inv.filtered = sourced + picked[:budget]
    else:
        inv.filtered = inv.filtered[:max_scrape]

    if not inv.filtered:
        # Nothing on topic. Robin stops here on purpose rather than summarizing
        # unrelated pages.
        return _finish(inv, STATUS_NOTHING_RELEVANT)

    # Stage 5 - scrape
    stage("scrape")
    try:
        if scrape_fn is not None:
            inv.scraped = dict(scrape_fn(_fetchable(inv.filtered), threads, content_chars) or {})
        else:
            inv.scraped = scrape_multiple(_fetchable(inv.filtered), max_workers=threads,
                                          max_return_chars=content_chars) or {}
    except Exception as exc:
        raise PipelineError("scrape", exc) from exc

    # A sourced claim's record goes with its page, or stands in for it when
    # the leak site did not answer.
    fetchable = {r.get("link") for r in sourced if r.get("fetch", True)}
    for link, text in source_texts.items():
        page = (inv.scraped or {}).get(link, "")
        if link not in fetchable:
            inv.scraped[cite_as[link]] = text
        else:
            inv.scraped[link] = text + (
                "\n\nThe leak-site page itself:\n" + page if page else
                "\n\n(The leak-site page itself could not be read over Tor.)")

    # Pages whose text never names the subject are dropped before the report.
    # When not one names it, there is nothing about the subject to report:
    # Robin stops and says so instead of describing unrelated leaks.
    if subjects and inv.scraped:
        on_subject = {url: text for url, text in inv.scraped.items()
                      if about_any(subjects, text)}
        inv.search_stats["pages_off_subject"] = len(inv.scraped) - len(on_subject)
        inv.search_stats["pages_opened"] = len(set(inv.scraped) - set(source_texts)
                                               - set(cite_as.values()))
        if not on_subject:
            inv.scraped = {}
            return _finish(inv, STATUS_NOTHING_RELEVANT)
        dropped = set(inv.scraped) - set(on_subject)
        inv.scraped = on_subject
        inv.filtered = [r for r in inv.filtered if r.get("link") not in dropped]

    if not inv.scraped:
        # Not one kept page could be read over Tor. No summary, no pivots, no
        # save: there is nothing to write them from.
        return _finish(inv, STATUS_NOTHING_READABLE)

    # Stage 6 - summarize, streaming through the caller's callback
    stage("summarize")
    streamed = {"text": ""}

    def _emit(chunk: str) -> None:
        streamed["text"] += chunk
        if on_token:
            on_token(chunk)

    llm.callbacks = [BufferedStreamingHandler(ui_callback=_emit)]
    guidance = focus
    opened = inv.search_stats.get("pages_opened")
    if sourced and opened:
        off = inv.search_stats.get("pages_off_subject", 0)
        guidance = "; ".join(x for x in (focus, "Robin also opened {} dark web pages and {} of them "
                                         "name the subject, so say that where the dark web is "
                                         "discussed".format(opened, opened - off)) if x)
    if inv.unreachable:
        guidance = "; ".join(x for x in (guidance, "these sources did not answer, so say they could "
                             "not be checked and never that they found nothing: "
                             + ", ".join(inv.unreachable)) if x)
    try:
        returned = generate_summary(llm, query, inv.scraped, preset=inv.preset,
                                    custom_instructions=guidance)
    except Exception as exc:
        raise PipelineError("summarize", exc) from exc

    # Reasoning models (OpenAI o1, DeepSeek R1 and similar) may stream no answer
    # tokens, leaving the streamed buffer empty; generate_summary's return value
    # still holds the answer, so it is the fallback.
    streamed_text = response_text(streamed["text"])
    inv.summary = streamed_text if streamed_text.strip() else response_text(returned)
    if not inv.summary.strip():
        raise PipelineError("summarize", RuntimeError("the model returned an empty report"))

    # Pivots are a convenience and never block a finished investigation. A
    # fresh client, so the structured JSON is not streamed to the caller.
    stage("pivots")
    try:
        inv.pivots = list(suggest_pivots(build_llm(), query, inv.scraped,
                                         preset=inv.preset, summary=inv.summary,
                                         searched=inv.search_queries) or [])
    except Exception as exc:
        logger.warning("Pivot suggestions failed (%s).", redact_secrets(exc, cfg)[:200])
        inv.pivots = []

    # The MCP server passes save=False and saves the finished run itself,
    # through the same scrubbing, bounds and per-session allowance as its save
    # tool. The UI keeps the default and saves here.
    if not save:
        return _finish(inv, STATUS_OK)

    stage("save")
    _finish(inv, STATUS_OK)
    return store.save_investigation(inv, investigations_dir=investigations_dir, cfg=cfg)


def _finish(inv: Investigation, status: str) -> Investigation:
    inv.status = status
    inv.finished_at = _now()
    return inv
