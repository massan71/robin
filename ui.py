
import base64
import html
import os
import re
import streamlit as st
import model_registry
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from scrape import scrape_multiple
from search import get_search_results_detailed, refresh_in_background
from llm_utils import (
    BufferedStreamingHandler,
    default_model,
    get_model_choices,
    local_models,
    suggest_model,
    get_model_display_names,
    resolve_model_config,
)
from llm import get_llm, answer_followup, build_followup_context
# The investigation lives in pipeline.py, which the MCP server calls too. This
# page supplies the widgets, the spinners and the panels.
from pipeline import ONION_ENGINES, PRESET_AUTO, PipelineError, followup_model, run_investigation
from prompts import PRESETS, PRESET_PROMPTS
from store import load_investigations
from entities import KIND_LABELS
from links import links_csv, links_dot
from sources import BREACH_LABEL, DOMAIN_LABEL, NEWS_LABEL, TRACKER_LABEL, subject_sources
from langchain_core.messages import HumanMessage, AIMessage
from config import DEPTH_LIMITS, RobinConfig
from health import check_llm_health, check_search_engines, check_tor_proxy


def _render_pipeline_error(stage: str, err: Exception) -> None:
    message = str(err).strip() or err.__class__.__name__
    lower_msg = message.lower()
    status = getattr(err, "status_code", None)
    hints = []

    if any(t in lower_msg for t in ("context length", "context_length", "too many tokens",
                                    "maximum context", "reduce the length", "token limit")):
        hints = ["- The investigation exceeded the model's context window. Lower "
                 "**Content per Page** or **Max Pages to Scrape**, or pick a model with a larger window.",
                 "- On Ollama, raise `OLLAMA_NUM_CTX` (see TROUBLESHOOTING.md)."]
    elif any(t in lower_msg for t in ("temperature", "top_p", "top_k", "reasoning_effort",
                                      "thinking_budget", "unsupported parameter", "unknown parameter",
                                      "unexpected keyword", "not supported", "deprecated parameter")):
        hints = ["- The selected model rejected a request setting. Update Robin and its "
                 "provider dependencies, or choose another model.",
                 "- Current models can require their default sampling settings; changing the API key will not fix this error."]
    elif status in (402, 429) or any(t in lower_msg for t in ("rate limit", "rate_limit", "429", "quota",
            "resource has been exhausted", "resource_exhausted", "credits are depleted", "too many requests")):
        hints = ["- The provider's rate limit or quota was reached. Check your billing and quota; "
                 "for temporary rate limits, wait and retry, or pick another model."]
    elif status in (401, 403) or any(t in lower_msg for t in ("invalid api key", "invalid_api_key",
            "authentication", "unauthorized", "permission denied", "api_key` is not set", "user not found")):
        hints = ["- Confirm the selected provider's API key is set in your `.env` or shell, "
                 "is valid, and has access to this model.",
                 "- Remove any spaces around the key and restart Robin after updating it."]
    elif "retired" in lower_msg or ((status == 404 or "model_not_found" in lower_msg)
                                    and any(t in lower_msg for t in ("deprecated", "shut down", "shutdown"))):
        hints = ["- The provider has retired this model. Select an active model from the sidebar.",
                 "- Restarting or refreshing cannot restore a retired model. Update Robin if it still appears in the picker."]
    elif any(t in lower_msg for t in ("model_not_found", "model not found", "does not exist")):
        hints = ["- Refresh the model list or restart Robin, then select a model your provider currently serves."]
    elif status == 400:
        hints = ["- The provider rejected the request. Check the error above for the setting "
                 "or input it rejected; update Robin and its provider dependencies if needed."]
    else:
        hints = ["- Check the provider error above. Retry or choose another model if the provider is unavailable."]

    st.error(
        "❌ Failed to {}.\n\nError: {}\n\n{}".format(
            stage,
            message,
            "\n".join(hints),
        )
    )
    st.stop()


def _unchecked(investigation) -> list:
    """The hint naming what did not answer, so that finding nothing is never
    read as an all-clear. Empty when everything was checked."""
    # The engines are counted below, so their entry is not repeated.
    missing = [m for m in investigation.unreachable if m != ONION_ENGINES]
    failed = int(investigation.search_stats.get("engines_failed") or 0)
    if failed:
        missing.append("{} onion search engine{}".format(failed, "" if failed == 1 else "s"))
    if not missing:
        return []
    return ["- **Not checked**, because it did not answer: {}. "
            "Try again in a few minutes.".format(", ".join(missing))]


def _render_no_results(headline: str, hints: list) -> None:
    """Stop the page and say plainly that nothing was found.

    An empty result is a real answer, so no report is built from whatever
    links happen to be left.
    """
    st.warning("🔍 {}\n\n{}".format(headline, "\n".join(hints)))
    st.stop()


# Every search is live. The pipeline takes these as injected callables; neither
# keeps anything, so asking twice asks the dark web twice.
def live_search(queries, threads: int):
    return get_search_results_detailed(queries, max_workers=threads)


def live_scrape(filtered: list, threads: int, content_chars: int):
    return scrape_multiple(filtered, max_workers=threads,
                           max_return_chars=content_chars)


_LOGO = Path(__file__).parent / "assets/robin_mark.png"

st.set_page_config(
    page_title="Robin",
    page_icon=str(_LOGO) if _LOGO.exists() else "🕵️",
    layout="centered",
    initial_sidebar_state="expanded",
)


@st.cache_resource(show_spinner=False)
def _logo_uri() -> str:
    """The logo as a data URI, so the HTML headers can show it inline."""
    try:
        return "data:image/png;base64," + base64.b64encode(_LOGO.read_bytes()).decode()
    except OSError:
        return ""


# The look: .streamlit/config.toml sets the theme (colours, font, radius); this
# styles Robin's own pieces. Colours match the theme.
st.html(
    """
<style>
:root {
  --robin-bg: #0D0F14; --robin-card: #141720; --robin-card-2: #1A1D27;
  --robin-border: #262A36; --robin-text: #E6E8EE; --robin-muted: #9AA1B0; --robin-faint: #6E7586;
  --robin-accent-text: #C9B6FF; --robin-accent-soft: rgba(139, 92, 246, .14);
  --robin-accent-line: rgba(139, 92, 246, .38);
}
[data-testid="stAppViewContainer"] {
  background: radial-gradient(1000px 440px at 50% -220px, rgba(124, 58, 237, .20), transparent 72%), var(--robin-bg);
}
[data-testid="stHeader"] { background: transparent; }
[data-testid="stDecoration"] { display: none; }
[data-testid="stMainBlockContainer"] { max-width: 60rem; padding-top: 2.4rem; padding-bottom: 8rem; }
[data-testid="stBottom"] > div { background: transparent; }

.robin-eyebrow { font-size: .72rem; font-weight: 650; letter-spacing: .09em; text-transform: uppercase; color: var(--robin-accent-text); }
.robin-label { font-size: .7rem; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: var(--robin-faint); }

.robin-hero { text-align: center; margin: 2.6rem 0 1.5rem; }
.robin-hero img { width: 84px; height: 84px; filter: drop-shadow(0 10px 28px rgba(124, 58, 237, .45)); }
.robin-hero h1 { font-size: 2.15rem; font-weight: 720; letter-spacing: -.025em; margin: .7rem 0 .45rem; padding: 0; }
.robin-hero p { color: var(--robin-muted); font-size: 1.02rem; line-height: 1.55; max-width: 36rem; margin: 0 auto; }
.robin-steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: .75rem; margin-top: 2.2rem; }
.robin-step { background: var(--robin-card); border: 1px solid var(--robin-border); border-radius: 12px; padding: .95rem 1.05rem; }
.robin-step i { font-style: normal; font-size: .7rem; font-weight: 700; letter-spacing: .07em; color: var(--robin-accent-text); }
.robin-step b { display: block; font-size: .95rem; margin: .2rem 0 .25rem; }
.robin-step span { display: block; color: var(--robin-muted); font-size: .85rem; line-height: 1.5; }

.st-key-searchbar [data-testid="stForm"] {
  background: var(--robin-card); border: 1px solid var(--robin-border); border-radius: 16px;
  padding: .45rem .45rem .45rem .7rem; box-shadow: 0 12px 36px rgba(0, 0, 0, .35);
  transition: border-color .15s, box-shadow .15s;
}
.st-key-searchbar [data-testid="stForm"]:focus-within {
  border-color: var(--robin-accent-line);
  box-shadow: 0 0 0 3px rgba(139, 92, 246, .16), 0 12px 36px rgba(0, 0, 0, .35);
}
.st-key-searchbar [data-baseweb="input"], .st-key-searchbar [data-baseweb="base-input"] { background: transparent; border-color: transparent; }
.st-key-searchbar input { font-size: 1.06rem; }
.st-key-searchbar [data-testid="InputInstructions"] { display: none; }
.st-key-searchbar button { min-height: 2.7rem; }
.st-key-searchbar button p { font-weight: 600; }
.st-key-options [data-testid="stWidgetLabel"] p { font-size: .7rem; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: var(--robin-faint); }

.st-key-examples { margin-top: .3rem; }
.st-key-examples button { border-radius: 999px; min-height: 0; padding: .28rem .85rem; background: transparent; }
.st-key-examples button p { font-size: .86rem; color: var(--robin-muted); }
.st-key-examples button:hover p { color: var(--robin-text); }

.robin-stat { background: var(--robin-card); border: 1px solid var(--robin-border); border-radius: 12px; padding: .75rem .95rem; min-height: 5rem; }
.robin-stat-value { font-size: 1.55rem; font-weight: 650; margin-top: .2rem; }
.robin-stat-value.is-text { font-size: .93rem; font-weight: 500; line-height: 1.4; }

.robin-title { font-size: 1.6rem; font-weight: 720; letter-spacing: -.015em; line-height: 1.25; margin: .25rem 0 .65rem; }
.robin-meta { display: flex; flex-wrap: wrap; gap: .4rem; }
.robin-chip { font-size: .78rem; color: #C9CDD6; background: var(--robin-card-2); border: 1px solid var(--robin-border); border-radius: 999px; padding: .14rem .62rem; white-space: nowrap; }
.robin-chip.accent { color: var(--robin-accent-text); background: var(--robin-accent-soft); border-color: var(--robin-accent-line); }

.st-key-answer { background: linear-gradient(180deg, rgba(124, 58, 237, .13), rgba(124, 58, 237, .04)); border: 1px solid var(--robin-accent-line); border-radius: 14px; padding: 1rem 1.25rem .4rem; }
.st-key-answer p, .st-key-answer li { font-size: 1.02rem; line-height: 1.6; }
.st-key-report h2, .st-key-report_live h2 { margin-top: 1.4rem; padding-bottom: .4rem; border-bottom: 1px solid var(--robin-border); }
.st-key-report p, .st-key-report li, .st-key-report_live p, .st-key-report_live li { line-height: 1.62; }
.st-key-report table { font-size: .88rem; }

.robin-src-group { display: flex; align-items: baseline; gap: .5rem; margin: 1.1rem 0 .5rem; }
.robin-src-group b { font-size: .72rem; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: var(--robin-muted); }
.robin-src-group span { font-size: .78rem; color: var(--robin-faint); }
.robin-src { display: flex; gap: .75rem; align-items: flex-start; padding: .65rem .85rem; margin-bottom: .45rem; background: var(--robin-card); border: 1px solid var(--robin-border); border-radius: 10px; }
.robin-src a { color: var(--robin-text) !important; font-weight: 550; text-decoration: none; }
.robin-src a:hover { color: var(--robin-accent-text) !important; }
.robin-src small { display: block; margin-top: .15rem; color: var(--robin-faint); font-size: .78rem; word-break: break-all; }
.robin-badge { flex: none; margin-top: .18rem; padding: .12rem .45rem; border-radius: 6px; font-size: .62rem; font-weight: 750; letter-spacing: .06em; text-transform: uppercase; }
.robin-badge.onion { background: rgba(139, 92, 246, .16); color: #C9B6FF; }
.robin-badge.claim { background: rgba(244, 63, 94, .14); color: #FDA4AF; }
.robin-badge.breach { background: rgba(251, 146, 60, .15); color: #FDBA74; }
.robin-badge.record { background: rgba(52, 211, 153, .13); color: #6EE7B7; }
.robin-badge.news { background: rgba(56, 189, 248, .13); color: #7DD3FC; }

.robin-facts { display: grid; grid-template-columns: 9.5rem 1fr; gap: .6rem 1rem; margin: .8rem 0 0; }
.robin-facts dt { color: var(--robin-faint); font-size: .82rem; padding-top: .1rem; }
.robin-facts dd { margin: 0; font-size: .92rem; line-height: 1.5; }
.robin-facts code { font-size: .8rem; margin-right: .3rem; }

.robin-section { margin: 2.4rem 0 .2rem; font-size: 1.08rem; font-weight: 650; }
.st-key-pivots button { border-radius: 999px; min-height: 0; padding: .3rem .9rem; }
.st-key-pivots button p { font-size: .88rem; }

.robin-brand { display: flex; align-items: center; gap: .65rem; margin: -.6rem 0 1rem; }
.robin-brand img { width: 38px; height: 38px; }
.robin-brand b { display: block; font-size: 1.12rem; letter-spacing: -.01em; }
.robin-brand span { display: block; font-size: .76rem; color: var(--robin-faint); }
[data-testid="stSidebar"] .robin-label { margin: 1.1rem 0 .15rem .35rem; }
.st-key-history [data-testid="stVerticalBlock"] { gap: .05rem; }
.st-key-history button { justify-content: flex-start; min-height: 2rem; padding: .25rem .6rem; border-color: transparent; }
.st-key-history button > div, .st-key-history button > div > span { justify-content: flex-start; width: 100%; min-width: 0; }
.st-key-history button [data-testid="stMarkdownContainer"] { width: 100%; min-width: 0; }
.st-key-history button p { font-size: .88rem; color: #C3C8D2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-align: left; }
.st-key-history button:hover { background: rgba(255, 255, 255, .05); }
.st-key-history [data-testid="stBaseButton-secondary"] { background: var(--robin-accent-soft); }
.st-key-history [data-testid="stBaseButton-secondary"] p { color: var(--robin-text); }
.robin-chips { display: flex; flex-wrap: wrap; gap: .35rem; margin: .2rem 0 .5rem; }
.robin-footer { margin-top: 1.8rem; font-size: .74rem; line-height: 1.5; color: var(--robin-faint); }
.robin-footer a { color: var(--robin-muted) !important; }
</style>
"""
)


def _env_is_set(value) -> bool:
    return bool(value and str(value).strip() and "your_" not in str(value))

# Seed session state from .env on first run. This must happen before
# get_model_choices.
_env_cfg = RobinConfig.from_env()
if "custom_api_url" not in st.session_state:
    st.session_state["custom_api_url"] = _env_cfg.custom_api_base_url or ""
if "custom_api_key" not in st.session_state:
    st.session_state["custom_api_key"] = _env_cfg.custom_api_key or ""
if "custom_api_model" not in st.session_state:
    st.session_state["custom_api_model"] = _env_cfg.custom_api_model or ""

# The config for this rerun is the environment, with whatever the user typed
# into the custom provider box layered on top.
_robin_cfg = replace(
    _env_cfg,
    custom_api_base_url=st.session_state["custom_api_url"].strip() or None,
    custom_api_key=st.session_state["custom_api_key"].strip() or None,
    custom_api_model=st.session_state["custom_api_model"].strip() or None,
)

model_options = get_model_choices(_robin_cfg)
model_display_names = get_model_display_names(model_options, _robin_cfg)

# Preselect the newest inexpensive model. The rule lives in llm_utils because
# robin_investigate needs the same answer when nobody names a model.
default_model_index = (model_options.index(default_model(model_options))
                       if model_options else 0)

if not model_options:
    # Distinguish "nothing configured" from "configured but unreachable": a
    # good key with an unreachable provider is a different fix.
    try:
        _configured = model_registry.configured_providers(_robin_cfg)
    except Exception:
        _configured = []
    # In the main area, not the sidebar: with the sidebar closed, the page would
    # otherwise be blank.
    if _configured:
        st.error(
            "⛔ **Could not load models for: {}.**\n\n"
            "Check the provider's availability and model access for this key, "
            "then refresh the model list. "
            "See TROUBLESHOOTING.md.".format(", ".join(_configured))
        )
    elif Path(__file__).with_name(".env").is_dir():
        # Docker mounts a .env that does not exist yet as an empty folder.
        st.error(
            "⛔ **`.env` is a folder, not a file, so no API keys were loaded.**\n\n"
            "Docker creates an empty folder when the `.env` you mount does not "
            "exist yet. Stop Robin, delete that folder, create a `.env` file with "
            "your API key in it (see `.env.example`), and start Robin again.\n\n"
            "See TROUBLESHOOTING.md."
        )
    else:
        st.error(
            "⛔ **No LLM models available.**\n\n"
            "No API keys or local providers are configured. "
            "Set at least one in your `.env` file and restart Robin.\n\n"
            "See TROUBLESHOOTING.md."
        )
    st.stop()

# Onion engines come and go: the ones that were offline are tested again on
# every connection, in the background, and searched when they are back.
refresh_in_background()

# "Auto" picks a model per question (see llm_utils.suggest_model). Offered
# only when there is a choice to make.
MODEL_AUTO = "__auto__"
_picker_options = ([MODEL_AUTO] + model_options) if len(model_options) > 1 else model_options

# Labels come from the preset catalog, so this page and the MCP tools name the
# research domains identically.
PRESET_AUTO_LABEL = "✨ Auto (from your question)"
preset_options = {PRESET_AUTO_LABEL: PRESET_AUTO}
preset_options.update({label: key for key, (label, _) in PRESETS.items()})
preset_placeholders = {
    PRESET_AUTO: "e.g. Only pages from the last year. Name the sellers.",
    "threat_intel": "e.g. Pay extra attention to cryptocurrency wallet addresses and exchange names.",
    "ransomware_malware": "e.g. Highlight any references to double-extortion tactics or known ransomware-as-a-service affiliates.",
    "personal_identity": "e.g. List which passwords to change first, most urgent at the top.",
    "corporate_espionage": "e.g. Prioritize any mentions of source code repositories, API keys, or internal Slack/email dumps.",
}

EXAMPLE_QUESTIONS = (
    "Is acme.com's customer data for sale?",
    "What has LockBit claimed this month?",
    "Is name@example.com in a breach?",
    "Are there leaks that mention Contoso?",
)
HISTORY_LIMIT = 40

# Inside the Mac app, API keys live in its Settings window, not in a .env.
_KEYS_HINT = ("Add or change API keys in **Robin › Settings** (⌘,)." if os.getenv("ROBIN_MAC_APP")
              else "Add API keys to your `.env` file and restart Robin.")


# --- Small helpers --------------------------------------------------------------

_MARKDOWN_SPECIALS = re.compile(r"([\\`*_\[\]{}<>#|~$])")


def _plain(text) -> str:
    """Text for a widget label, which Streamlit reads as Markdown: shown as typed."""
    return _MARKDOWN_SPECIALS.sub(r"\\\1", str(text))


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None


def _saved_time(inv: dict):
    """When an investigation ran: its timestamp, else the time in its file name."""
    when = _parse_time(inv.get("timestamp") or "")
    if when is None:
        match = re.search(r"(\d{8}_\d{6})", inv.get("_filename") or inv.get("file") or "")
        if match:
            when = datetime.strptime(match.group(1), "%Y%m%d_%H%M%S")
    return when


def _when_label(when, today) -> str:
    if when is None:
        return ""
    if when.date() == today:
        return when.strftime("Today, %H:%M")
    if when.date() == today - timedelta(days=1):
        return when.strftime("Yesterday, %H:%M")
    return f"{when.day} {when:%b %Y, %H:%M}"


def _history_group(when, today) -> str:
    if when is None:
        return "Older"
    if when.date() == today:
        return "Today"
    if when.date() == today - timedelta(days=1):
        return "Yesterday"
    if when.date() > today - timedelta(days=7):
        return "Previous 7 days"
    return "Older"


def _preset_key_of(saved: dict) -> str:
    """A saved investigation's preset key. Some files carry only its label."""
    if saved.get("preset_key") in PRESETS:
        return saved["preset_key"]
    label = saved.get("preset", "threat_intel")
    key = preset_options.get(label, label)
    return key if key in PRESETS else "threat_intel"


# --- Callbacks (they run before the page, so the page draws the new state) ------

def _open_saved(saved: dict) -> None:
    """Show a saved investigation: a click in the history list."""
    # The same keys a fresh run stores, with None where the file lacks a value:
    # the follow-up chat reads content_chars and max_scrape from either shape.
    st.session_state["active_investigation"] = {
        "query": saved.get("query", ""),
        "refined": saved.get("refined_query", ""),
        "question": saved.get("question", ""),
        "search_queries": list(saved.get("search_queries") or []),
        "focus": saved.get("focus", ""),
        "subjects": saved.get("subjects") or [],
        "links": saved.get("links") or [],
        "unreachable": saved.get("unreachable") or [],
        "model": saved.get("model", ""),
        "model_reason": "",
        "preset": _preset_key_of(saved),
        "preset_label": saved.get("preset", ""),
        "sources": saved.get("sources", []),
        "scraped": None,  # The raw scrape is not saved to disk.
        "summary": saved.get("summary", ""),
        "results_count": saved.get("results_count", len(saved.get("sources", []))),
        "scraped_count": saved.get("scraped_count"),
        "content_chars": saved.get("content_chars"),
        "max_scrape": saved.get("max_scrape"),
        "timestamp": saved.get("timestamp", ""),
        "file": saved.get("_filename", ""),
    }
    st.session_state["chat_history"] = []
    # The saved record carries the pivots, so a reloaded investigation offers
    # the same next searches as the run that wrote it.
    st.session_state["pivot_suggestions"] = list(saved.get("pivots") or [])


def _new_investigation() -> None:
    for key in ("active_investigation", "chat_history", "pivot_suggestions"):
        st.session_state.pop(key, None)
    st.session_state["query_input"] = ""


def _use_example(text: str) -> None:
    """Put an example question in the search box. It runs only when submitted."""
    st.session_state["query_input"] = text


# --- Sources ---------------------------------------------------------------------

_SOURCE_GROUPS = (
    ("claim", "Leak-site claims", "Claim"),
    ("breach", "Known breaches", "Breach"),
    ("onion", "Dark web pages", "Onion"),
    ("news", "Public reports", "News"),
    ("record", "Domain records", "Record"),
)
_TITLE_PREFIXES = ("Ransomware claim: ", "Public report: ", "Breach: ")
_KIND_OF_SOURCE = {TRACKER_LABEL: "claim", BREACH_LABEL: "breach", NEWS_LABEL: "news",
                   DOMAIN_LABEL: "record"}


def _source_kind(item: dict) -> str:
    return _KIND_OF_SOURCE.get(item.get("source", ""), "onion")


def _short_host(link: str) -> str:
    host = urlparse(link).hostname or ""
    if host.endswith(".onion") and len(host) > 30:
        return host[:10] + "…" + host[-14:]
    return host


def _sources_html(items, kind: str, badge: str) -> str:
    # Titles and links come from search engines and scraped pages: everything is
    # escaped, and only http(s) links are made clickable.
    rows = []
    for item in items:
        title = str(item.get("title") or "Untitled")
        for prefix in _TITLE_PREFIXES:
            if title.startswith(prefix):
                title = title[len(prefix):]
        if kind == "news":
            # "Headline (Outlet, date)": the line below the title already says it.
            title = re.sub(r"\s\([^()]*\)$", "", title)
        link = str(item.get("link") or "")
        detail = item.get("cite_as") or " · ".join(
            part for part in (_short_host(link), str(item.get("date") or "")) if part)
        if kind == "breach" and item.get("detail"):
            detail = " · ".join(x for x in (str(item.get("date") or ""), str(item["detail"])) if x)
        if link.startswith(("http://", "https://")):
            title_html = (f'<a href="{html.escape(link, quote=True)}" target="_blank" '
                          f'rel="noopener noreferrer">{html.escape(title)}</a>')
        else:
            title_html = html.escape(title)
        rows.append(f"<div class='robin-src'><span class='robin-badge {kind}'>{badge}</span>"
                    f"<div>{title_html}<small>{html.escape(str(detail))}</small></div></div>")
    return "".join(rows)


def _render_sources(sources) -> None:
    if not sources:
        st.caption("No sources were kept for this investigation.")
        return
    for kind, heading, badge in _SOURCE_GROUPS:
        items = [item for item in sources if _source_kind(item) == kind]
        if items:
            st.markdown(f"<div class='robin-src-group'><b>{heading}</b><span>{len(items)}</span></div>"
                        + _sources_html(items, kind, badge), unsafe_allow_html=True)


# --- The report ------------------------------------------------------------------

def _heading_key(heading: str) -> str:
    return re.sub(r"[^a-z ]", "", heading.lower()).strip()


def _report_sections(summary: str):
    """(heading, body) pairs split at the report's `## ` headings."""
    sections, heading, lines = [], "", []
    for line in summary.splitlines():
        if line.startswith("## "):
            if heading or any(text.strip() for text in lines):
                sections.append((heading, "\n".join(lines).strip()))
            heading, lines = line[3:].strip(), []
        else:
            lines.append(line)
    sections.append((heading, "\n".join(lines).strip()))
    return sections


def _render_report(summary: str) -> None:
    """The answer first, in its own card; then the rest of the report."""
    sections = _report_sections(summary)
    answer = next((body for heading, body in sections if _heading_key(heading) == "answer"), None)
    if answer is None:
        with st.container(key="report"):
            st.markdown(summary)
        return
    with st.container(key="answer"):
        st.markdown("<div class='robin-eyebrow'>Answer</div>", unsafe_allow_html=True)
        st.markdown(answer)
    with st.container(key="report"):
        for heading, body in sections:
            key = _heading_key(heading)
            # The question is the page's title already.
            if key in ("answer", "input query"):
                continue
            if not heading:
                if body:
                    st.markdown(body)
            elif key.startswith("source links"):
                with st.expander(heading, icon=":material/link:"):
                    st.markdown(body)
            else:
                st.markdown(f"## {heading}\n\n{body}")


def _report_file_name(inv: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (inv.get("query") or "").lower()).strip("-")[:40] or "report"
    when = _saved_time(inv) or datetime.now()
    return f"robin_{slug}_{when:%Y%m%d_%H%M}.md"


def _render_header(inv: dict) -> None:
    when = _when_label(_saved_time(inv), datetime.now().date())
    sources = inv.get("sources") or []
    chips = []
    if inv.get("preset_label"):
        chips.append(("accent", inv["preset_label"]))
    if inv.get("model"):
        chips.append(("", model_display_names.get(inv["model"], inv["model"])))
    chips.append(("", f"{inv.get('results_count') or 0} links found"))
    chips.append(("", f"{len(sources)} sources"))
    if inv.get("scraped_count") is not None:
        chips.append(("", f"{inv['scraped_count']} pages read"))
    head, actions = st.columns([5, 1.35], vertical_alignment="bottom")
    head.markdown(
        "<div class='robin-eyebrow'>Investigation{}</div>"
        "<div class='robin-title'>{}</div>"
        "<div class='robin-meta'>{}</div>".format(
            " · " + html.escape(when) if when else "",
            html.escape(inv.get("query") or "Untitled"),
            "".join(f"<span class='robin-chip {cls}'>{html.escape(str(text))}</span>"
                    for cls, text in chips)),
        unsafe_allow_html=True,
    )
    if inv.get("summary"):
        actions.download_button(
            "Download", data=inv["summary"], file_name=_report_file_name(inv),
            mime="text/markdown", icon=":material/download:", on_click="ignore",
            width="stretch", key="download_report", help="Save the report as a Markdown file.",
        )


def _render_facts(inv: dict) -> None:
    """How Robin read the question and what it searched for."""
    rows = []
    if inv.get("question"):
        rows.append(("Understood as", html.escape(inv["question"])))
    subjects = [s for s in inv.get("subjects") or [] if isinstance(s, dict) and s.get("value")]
    if subjects:
        rows.append(("Starting point", "<br>".join(
            "{} <small>{}</small>".format(html.escape(str(s["value"])),
                                          html.escape(KIND_LABELS.get(s.get("kind"), "")))
            for s in subjects)))
    queries = inv.get("search_queries") or ([inv["refined"]] if inv.get("refined") else [])
    if queries:
        rows.append(("Searched for", "".join(f"<code>{html.escape(q)}</code>" for q in queries)))
    if inv.get("focus"):
        rows.append(("Looked for", html.escape(inv["focus"])))
    if inv.get("model"):
        text = html.escape(model_display_names.get(inv["model"], inv["model"]))
        if inv.get("model_reason"):
            text += f"<br><small>Chosen automatically: {html.escape(inv['model_reason'])}</small>"
        rows.append(("Model", text))
    if inv.get("preset_label"):
        rows.append(("Research domain", html.escape(inv["preset_label"])))
    counts = f"{inv.get('results_count') or 0} links found, {len(inv.get('sources') or [])} kept"
    if inv.get("scraped_count") is not None:
        counts += f", {inv['scraped_count']} pages read"
    rows.append(("Results", counts))
    if inv.get("unreachable"):
        rows.append(("Did not answer", html.escape(", ".join(map(str, inv["unreachable"])))
                     + "<br><small>Not checked, which is not the same as nothing found.</small>"))
    if inv.get("file"):
        rows.append(("Saved as", f"<code>{html.escape(inv['file'])}</code>"))
    st.markdown("<dl class='robin-facts'>" + "".join(f"<dt>{name}</dt><dd>{value}</dd>"
                                                    for name, value in rows) + "</dl>",
                unsafe_allow_html=True)


def _render_links(rows: list) -> None:
    """What connects a company, group or domain to its sources, and where to go next."""
    st.graphviz_chart(links_dot(rows), width="content")
    onward = [r["to"] for r in rows if r.get("kind") in ("group", "domain")]
    onward = list(dict.fromkeys(onward))[:8]
    if onward:
        st.caption("Investigate one of these next. Each one runs a new, live search.")
        with st.container(horizontal=True, gap="small", key="linkpivots"):
            for i, name in enumerate(onward):
                if st.button(_plain(name), key=f"link_{i}", icon=":material/search:"):
                    st.session_state["pivot_query"] = name
                    st.rerun()
    st.download_button("Export links (CSV)", data=links_csv(rows), file_name="robin_links.csv",
                       mime="text/csv", icon=":material/download:", on_click="ignore",
                       key="download_links", help="For a spreadsheet or a graph tool. Robin never "
                                                  "reads this file back.")


def _render_investigation(inv: dict) -> None:
    """The header, then the report, its sources and how Robin searched, in tabs."""
    _render_header(inv)
    sources = inv.get("sources") or []
    links = [r for r in inv.get("links") or [] if isinstance(r, dict) and r.get("from") and r.get("to")]
    names = ["Report", f"Sources ({len(sources)})"] + (["Links"] if links else []) + ["How Robin searched"]
    report_tab, sources_tab, *links_tab, facts_tab = st.tabs(names)
    if links_tab:
        with links_tab[0]:
            _render_links(links)
    with report_tab:
        _render_report(inv.get("summary") or "")
    with sources_tab:
        _render_sources(sources)
    with facts_tab:
        _render_facts(inv)


# --- Follow-ups ------------------------------------------------------------------

def _followup_history_messages(chat_history, max_turns=5):
    """Convert the last `max_turns` Q&A turns into LangChain messages for the model."""
    recent = chat_history[-(max_turns * 2):] if chat_history else []
    msgs = []
    for turn in recent:
        if turn.get("role") == "user":
            msgs.append(HumanMessage(content=turn.get("content", "")))
        else:
            msgs.append(AIMessage(content=turn.get("content", "")))
    return msgs


def _render_chat_panel(inv):
    """Suggested next searches, chat history, clear control, and the follow-up input."""
    st.markdown("<div class='robin-section'>Dig deeper</div>", unsafe_allow_html=True)

    # One click on a suggested pivot runs it as a new investigation.
    pivots = st.session_state.get("pivot_suggestions", [])
    if pivots:
        st.caption("Suggested next searches. Each one runs as a new investigation.")
        with st.container(horizontal=True, gap="small", key="pivots"):
            for i, pq in enumerate(pivots):
                if st.button(_plain(pq), key=f"pivot_{i}", icon=":material/search:"):
                    st.session_state["pivot_query"] = pq
                    st.rerun()
    else:
        st.caption("Ask a follow-up below. Robin answers from this investigation's sources.")

    for turn in st.session_state.get("chat_history", []):
        with st.chat_message(turn.get("role", "assistant")):
            st.markdown(turn.get("content", ""))

    if st.session_state.get("chat_history"):
        if st.button("Clear chat", key="clear_chat", icon=":material/delete_sweep:", type="tertiary"):
            st.session_state["chat_history"] = []
            st.rerun()

    # A follow-up is answered from this investigation's context. The box sits in
    # a container: pinned to the window's foot, it would make Streamlit scroll
    # every report to its end, and a report should open on its answer.
    with st.container(key="followup"):
        followup = st.chat_input("Ask a follow-up about this investigation")
    if followup:
        with st.chat_message("user"):
            st.markdown(followup)
        # Budget the follow-up against the same amount of evidence the summary
        # saw. A fixed 12,000 would answer chat questions from a fraction of a
        # high-budget investigation while the report used all of it.
        _inv_budget = inv.get("content_chars") and inv.get("max_scrape")
        context = build_followup_context(
            inv.get("query", ""), inv.get("refined", ""),
            inv.get("sources", []), inv.get("scraped"), inv.get("summary", ""),
            char_budget=(inv["content_chars"] * inv["max_scrape"]) if _inv_budget else 12000,
        )
        history = _followup_history_messages(st.session_state.get("chat_history", []))
        with st.chat_message("assistant"):
            answer_slot = st.empty()
            acc = {"text": ""}

            def _emit(chunk: str):
                acc["text"] += chunk
                answer_slot.markdown(acc["text"])

            try:
                # The stored model is provenance. A report an agent saved
                # stores "host", which is not a model this page can build, so
                # the follow-up runs on the picked model instead.
                f_llm = get_llm(followup_model(
                    inv.get("model"), concrete_model,
                    lambda name: resolve_model_config(name, _robin_cfg) is not None,
                ), _robin_cfg)
                f_llm.callbacks = [BufferedStreamingHandler(ui_callback=_emit)]
                answer = answer_followup(
                    f_llm, followup, context, history=history,
                    preset=inv.get("preset", "threat_intel"),
                )
                # Reasoning models stream nothing, so fall back to the return value.
                if not acc["text"].strip() and answer:
                    acc["text"] = answer
                    answer_slot.markdown(answer)
            except Exception as e:
                acc["text"] = f"⚠️ Failed to answer follow-up: {e}"
                answer_slot.markdown(acc["text"])

        st.session_state.setdefault("chat_history", [])
        st.session_state["chat_history"].append({"role": "user", "content": followup})
        st.session_state["chat_history"].append({"role": "assistant", "content": acc["text"]})


# --- Progress --------------------------------------------------------------------

_STAGE_LABELS = {
    "load_llm": "Getting the model ready…",
    "refine": "Understanding your question…",
    "search": "Searching onion engines, leak-site trackers and the news…",
    "filter": "Picking the results that are about your question…",
    "scrape": "Reading the pages over Tor…",
    "summarize": "Writing the report…",
    "pivots": "Suggesting next searches…",
    "save": "Saving the investigation…",
}


class _StageIndicator:
    """One spinner at a time in the status slot, driven by the pipeline.

    The investigation is one blocking call, so the stage callback enters and
    closes the spinner's context managers by hand instead of a `with` block.
    """

    def __init__(self, slot):
        self._slot = slot
        self._stack = None

    def show(self, label: str) -> None:
        self.close()
        if not label:
            return
        stack = ExitStack()
        stack.enter_context(self._slot.container())
        stack.enter_context(st.spinner(label, show_time=True))
        self._stack = stack

    def close(self) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None


def _render_stat(slot, title, value) -> None:
    # Rendered as raw HTML, and the queries are model output that a pivot built
    # from scraped pages can steer: escape both, so no markup gets through.
    text = str(value)
    css = "robin-stat-value" if isinstance(value, int) or text == "…" else "robin-stat-value is-text"
    slot.markdown(
        f"<div class='robin-stat'><div class='robin-label'>{html.escape(str(title))}</div>"
        f"<div class='{css}'>{html.escape(text)}</div></div>",
        unsafe_allow_html=True,
    )


class _StatTiles:
    """The three counters: "…" while a tile's stage runs, its value once done."""

    _ORDER = tuple(_STAGE_LABELS)
    _TILES = (
        ("Searching for", "refine",
         lambda inv: " · ".join(getattr(inv, "search_queries", None) or [inv.refined])),
        ("Links found", "search", lambda inv: len(inv.results)),
        ("About your question", "filter", lambda inv: len(inv.filtered)),
    )

    def __init__(self, slots):
        self._slots = slots
        self._reached = -1

    def stage_started(self, stage: str, inv) -> None:
        if stage in self._ORDER:
            self._reached = self._ORDER.index(stage)
        self._render(inv, running=True)

    def finish(self, inv) -> None:
        self._render(inv, running=False)

    def fail(self) -> None:
        """Clear the tile whose stage failed, so no "…" is left behind."""
        for slot, (_, stage, _) in zip(self._slots, self._TILES):
            if self._ORDER.index(stage) == self._reached:
                slot.empty()

    def _render(self, inv, running: bool) -> None:
        for slot, (title, stage, value) in zip(self._slots, self._TILES):
            position = self._ORDER.index(stage)
            if position < self._reached or (position == self._reached and not running):
                _render_stat(slot, title, value(inv))
            elif position == self._reached:
                _render_stat(slot, title, "…")


# --- The page: search bar and options --------------------------------------------

_active = st.session_state.get("active_investigation")

hero_slot = st.empty()
with st.container(key="searchbar"):
    with st.form("search_form", clear_on_submit=True, border=False):
        col_input, col_button = st.columns([5, 1], vertical_alignment="center")
        query = col_input.text_input(
            "Ask in your own words",
            placeholder="Ask in your own words, e.g. is acme.com's customer data for sale?",
            label_visibility="collapsed",
            key="query_input",
        )
        run_button = col_button.form_submit_button(
            "Investigate", type="primary", icon=":material/travel_explore:", width="stretch")

with st.container(key="options"):
    col_model, col_domain, col_depth = st.columns([2.3, 2.1, 1.35], vertical_alignment="bottom")
    model = col_model.selectbox(
        "Model",
        _picker_options,
        format_func=lambda m: ("✨ Auto (picks one per question)" if m == MODEL_AUTO
                               else model_display_names.get(m, m)),
        index=0 if _picker_options[0] == MODEL_AUTO else default_model_index,
        key="model_select",
        help="Auto uses a fast model for simple lookups and the strongest one for analysis.",
    )
    _preset_keys = list(preset_options.values())
    selected_preset_label = col_domain.selectbox(
        "Research domain",
        list(preset_options.keys()),
        # Auto unless the .env names a domain.
        index=(_preset_keys.index(_env_cfg.default_preset)
               if _env_cfg.default_preset in _preset_keys
               and os.getenv("ROBIN_DEFAULT_PRESET") else 0),
        key="preset_select",
        help="What the report concentrates on. Auto picks it from your question.",
    )
    selected_preset = preset_options[selected_preset_label]
    _pages = st.session_state.get("max_scrape_slider", _env_cfg.default_max_scrape)
    with col_depth.popover(f"Depth · {_pages} pages", icon=":material/tune:", width="stretch"):
        # Starting values come from ROBIN_DEFAULT_* when set, already clamped into
        # these ranges by config.py; the ranges are the ones the MCP server advertises.
        max_scrape = st.slider(
            "Pages to read", *DEPTH_LIMITS["max_scrape"], _env_cfg.default_max_scrape,
            key="max_scrape_slider",
            help="How many of the relevant results Robin opens and reads over Tor.",
        )
        max_results = st.slider(
            "Results to consider", *DEPTH_LIMITS["max_results"], _env_cfg.default_max_results,
            key="max_results_slider",
            help="How many raw search results the model looks through to pick the relevant ones.",
        )
        content_chars = st.slider(
            "Characters read per page", *DEPTH_LIMITS["content_chars"],
            _env_cfg.default_content_chars, step=1000,
            key="content_chars_slider",
            help="How much of each page the model reads. Higher means richer reports and "
                 "more tokens per investigation. It does not slow down the Tor scrape.",
        )
        threads = st.slider(
            "Parallel connections", *DEPTH_LIMITS["threads"], _env_cfg.default_threads,
            key="thread_slider",
        )
        st.caption("About {:,} characters (~{:,} tokens) go to the model per investigation.".format(
            content_chars * max_scrape, (content_chars * max_scrape) // 4))

# The model for anything that has no question to pick by (health check,
# follow-ups on a report whose model is gone).
concrete_model = default_model(model_options) if model == MODEL_AUTO else model

examples_slot = st.empty()
progress_slot = st.empty()
stream_slot = st.empty()
result_slot = st.empty()


# --- Sidebar: history and settings ---------------------------------------------

with st.sidebar:
    _logo = _logo_uri()
    st.markdown(
        "<div class='robin-brand'>{}<div><b>Robin</b><span>Dark web OSINT</span></div></div>".format(
            f"<img src='{_logo}' alt=''>" if _logo else ""),
        unsafe_allow_html=True,
    )
    st.button("New investigation", icon=":material/add:", type="primary", width="stretch",
              key="new_investigation", on_click=_new_investigation)

    saved_investigations = load_investigations()
    with st.container(key="history"):
        if saved_investigations:
            _today = datetime.now().date()
            _active_file = (_active or {}).get("file")
            _group = None
            for _saved in saved_investigations[:HISTORY_LIMIT]:
                _when = _saved_time(_saved)
                if _history_group(_when, _today) != _group:
                    _group = _history_group(_when, _today)
                    st.markdown(f"<div class='robin-label'>{_group}</div>", unsafe_allow_html=True)
                _name = _saved.get("_filename", "")
                _label = " ".join(str(_saved.get("query") or "Untitled").split())
                st.button(
                    _plain(_label if len(_label) <= 44 else _label[:43] + "…"),
                    key=f"history_{_name}", help=_when_label(_when, _today) or None,
                    type="secondary" if _name and _name == _active_file else "tertiary",
                    width="stretch", on_click=_open_saved, args=(_saved,),
                )
            if len(saved_investigations) > HISTORY_LIMIT:
                st.caption("{} older investigations are in the investigations folder.".format(
                    len(saved_investigations) - HISTORY_LIMIT))
        else:
            st.markdown("<div class='robin-label'>History</div>", unsafe_allow_html=True)
            st.caption("Your investigations will appear here.")

    st.markdown("<div class='robin-label'>Settings</div>", unsafe_allow_html=True)
    with st.expander("Research instructions", icon=":material/edit_note:"):
        custom_instructions = st.text_area(
            "Custom instructions (optional)",
            placeholder=preset_placeholders[selected_preset],
            height=110,
            key="custom_instructions",
            help="Added to the report prompt of every investigation.",
        )
        st.caption(f"Prompt for {selected_preset_label}")
        st.code(PRESET_PROMPTS[selected_preset].strip() if selected_preset in PRESET_PROMPTS
                else "Robin reads your question and picks the research domain that fits, "
                     "then uses that domain's prompt. The choice is shown under "
                     "How Robin searched after a run.",
                language=None, wrap_lines=True, height=220)

    with st.expander("Model providers", icon=":material/hub:"):
        _providers = [
            ("OpenAI",      _robin_cfg.openai_api_key),
            ("Anthropic",   _robin_cfg.anthropic_api_key),
            ("Google",      _robin_cfg.google_api_key),
            ("Mistral",     _robin_cfg.mistral_api_key),
            ("OpenRouter",  _robin_cfg.openrouter_api_key),
            ("Ollama",      _robin_cfg.ollama_base_url),
            ("llama.cpp",   _robin_cfg.llama_cpp_base_url),
        ]
        _set = [name for name, value in _providers if _env_is_set(value)]
        _unset = [name for name, value in _providers if not _env_is_set(value)]
        if _set:
            st.markdown("<div class='robin-chips'>" + "".join(
                f"<span class='robin-chip accent'>✓ {html.escape(name)}</span>" for name in _set)
                + "</div>", unsafe_allow_html=True)
        if _unset:
            st.caption("Not set up: " + ", ".join(_unset) + ".")
        st.caption(_KEYS_HINT)
        st.markdown("<div class='robin-label' style='margin-top:.6rem'>Custom OpenAI-compatible API</div>",
                    unsafe_allow_html=True)
        st.text_input(
            "Base URL",
            key="custom_api_url",
            placeholder="https://api.groq.com/openai/v1",
            help="Base URL for any OpenAI-compatible API (Groq, Mistral, LM Studio, etc.)",
        )
        st.text_input(
            "API Key",
            key="custom_api_key",
            type="password",
            help="API key for the custom provider (leave blank if not required)",
        )
        st.text_input(
            "Model Name",
            key="custom_api_model",
            placeholder="llama-3.3-70b-versatile",
            help="Model to use. Required if the provider doesn't expose /v1/models for auto-discovery.",
        )

    with st.expander("Diagnostics", icon=":material/monitor_heart:"):
        _check_llm = st.button("Check model connection", icon=":material/bolt:", width="stretch")
        _check_engines = st.button("Check Tor and search engines", icon=":material/lan:",
                                   width="stretch")
        if _check_llm:
            with st.spinner(f"Testing {concrete_model}..."):
                result = check_llm_health(concrete_model, _robin_cfg)
            if result["status"] == "up":
                st.success(f"**{result['provider']}** connected ({result['latency_ms']} ms)")
            else:
                st.error(f"**{result['provider']}** failed\n\n{result['error']}")
        if _check_engines:
            with st.spinner("Checking Tor..."):
                tor_result = check_tor_proxy()
            if tor_result["status"] == "down":
                st.error(
                    f"**Tor** is not reachable\n\n{tor_result['error']}\n\n"
                    "Ensure Tor is running: `sudo systemctl start tor`"
                )
            elif tor_result["status"] != "up":
                st.warning(
                    f"**Tor** is still starting\n\n{tor_result['error']}\n\n"
                    "The engines cannot be reached until Tor has bootstrapped."
                )
            else:
                st.success(f"**Tor** connected ({tor_result['latency_ms']} ms)")
                with st.spinner("Pinging the search engines via Tor..."):
                    engine_results = check_search_engines()
                up_count = sum(1 for r in engine_results if r["status"] == "up")
                total = len(engine_results)
                if up_count == total:
                    st.success(f"**All {total} engines reachable**")
                elif up_count > 0:
                    st.warning(f"**{up_count} of {total} engines reachable**")
                else:
                    st.error(f"**None of the {total} engines is reachable**")
                st.markdown("\n".join(
                    f"- 🟢 **{r['name']}**, {r['latency_ms']} ms" if r["status"] == "up"
                    else f"- 🔴 **{r['name']}**: {r['error']}"
                    for r in engine_results))

    st.markdown(
        "<div class='robin-footer'>Robin by Max Sangalli.<br>Based on the "
        "<a href='https://github.com/apurvsinghgautam/robin' target='_blank' "
        "rel='noopener noreferrer'>original by Apurv Singh Gautam</a>.<br>"
        "For lawful investigative use only.</div>",
        unsafe_allow_html=True,
    )


# --- The page: start screen, run, results --------------------------------------

# A run is triggered by a submitted query OR a one-click pivot from the chat panel.
_pivot_query = st.session_state.pop("pivot_query", None)
_active_query = _pivot_query or query
_do_run = bool(_active_query) and (run_button or _pivot_query is not None)

if not _do_run and not _active:
    _logo = _logo_uri()
    hero_slot.markdown(
        "<div class='robin-hero'>{}<h1>What do you want to find out?</h1>"
        "<p>Start from a company, domain, name, email, phone number or username. Robin checks "
        "the dark web, leak-site claims, known breaches and the news, all live.</p>"
        "</div>".format(f"<img src='{_logo}' alt=''>" if _logo else ""),
        unsafe_allow_html=True,
    )
    with examples_slot.container():
        with st.container(horizontal=True, horizontal_alignment="center", gap="small",
                          key="examples"):
            for _i, _example in enumerate(EXAMPLE_QUESTIONS):
                st.button(_plain(_example), key=f"example_{_i}", on_click=_use_example,
                          args=(_example,))
        st.markdown(
            "<div class='robin-steps'>"
            "<div class='robin-step'><i>1 · ASK</i><b>Name what you are after</b>"
            "<span>A company, a domain, an email, a threat actor, or a question in your own words.</span></div>"
            "<div class='robin-step'><i>2 · SEARCH</i><b>Robin looks everywhere at once</b>"
            "<span>Onion search engines, leak-site claims, known breaches and public news, live and in parallel.</span></div>"
            "<div class='robin-step'><i>3 · ANSWER</i><b>Get a sourced answer</b>"
            "<span>What is confirmed, what is only claimed, and how the dark web compares with public reports.</span></div>"
            "</div>",
            unsafe_allow_html=True,
        )

if _do_run:
    query = _active_query
    for k in ["active_investigation", "chat_history", "pivot_suggestions"]:
        st.session_state.pop(k, None)

    with progress_slot.container():
        status_slot = st.empty()
        p1, p2, p3 = [col.empty() for col in st.columns(3)]
        model_note = st.empty()
    _indicator = _StageIndicator(status_slot)
    _tiles = _StatTiles((p1, p2, p3))
    _summary_view = {"slot": None, "text": ""}

    def _on_stage(stage: str, inv) -> None:
        # The report streams in as the summary starts.
        if stage == "summarize" and _summary_view["slot"] is None:
            with stream_slot.container(key="report_live"):
                st.markdown("<div class='robin-eyebrow'>Writing the report</div>",
                            unsafe_allow_html=True)
                _summary_view["slot"] = st.empty()
        _tiles.stage_started(stage, inv)
        _indicator.show(_STAGE_LABELS.get(stage, ""))

    def _on_token(chunk: str) -> None:
        _summary_view["text"] += chunk
        if _summary_view["slot"] is not None:
            _summary_view["slot"].markdown(_summary_view["text"])

    run_model, model_reason = model, ""
    if model == MODEL_AUTO:
        run_model, model_reason = suggest_model(model_options, query, local_models(_robin_cfg))
        run_model = run_model or concrete_model
        model_note.caption("Model: **{}**, because {}.".format(
            _plain(model_display_names.get(run_model, run_model)), _plain(model_reason)))

    try:
        investigation = run_investigation(
            _robin_cfg, query, run_model,
            preset=selected_preset,
            custom_instructions=custom_instructions,
            max_results=max_results,
            max_scrape=max_scrape,
            content_chars=content_chars,
            threads=threads,
            on_stage=_on_stage,
            on_token=_on_token,
            search_fn=live_search,
            scrape_fn=live_scrape,
            preset_label=selected_preset_label,
            extra_sources=subject_sources,
        )
    except PipelineError as e:
        _tiles.fail()
        _render_pipeline_error(e.action, e.original)
    finally:
        _indicator.close()

    _tiles.finish(investigation)

    if investigation.status == "engines_unreachable":
        _render_no_results(
            "No search engine answered, so nothing was searched.",
            [
                "- This is not an empty result: the search never ran.",
                "- Run **Diagnostics › Check Tor and search engines** in the sidebar to see which are down.",
                "- Confirm Tor is running and reachable on `socks5h://127.0.0.1:9050`.",
            ],
        )

    if investigation.status == "no_results":
        _render_no_results(
            "No dark web results came back for this query.",
            _unchecked(investigation) + [
                "- Try broader or differently worded search terms.",
                "- Run **Diagnostics › Check Tor and search engines** in the sidebar; onion engines have irregular uptime.",
                "- Confirm Tor is running and reachable on `socks5h://127.0.0.1:9050`.",
            ],
        )

    if investigation.status == "nothing_relevant" and investigation.subject:
        _subject = html.escape(" or ".join(investigation.subject))
        _missing = _unchecked(investigation)
        _render_no_results(
            "Nothing on the dark web pages Robin found is about **{}**.".format(_subject),
            [
                "- Searched: " + ", ".join(f"`{q}`" for q in investigation.search_queries) + ".",
                "- {} links came back; {} named it in their title, and no page Robin "
                "opened mentions it.".format(len(investigation.results),
                                             investigation.search_stats.get("on_subject", 0)),
                ("- Nothing was found in what Robin could check. " if _missing else
                 "- That is a real answer: no current listing, leak or mention was found. ")
                + "Try another name, a domain or an email address.",
            ] + _missing,
        )
    elif investigation.status == "nothing_relevant":
        _render_no_results(
            "Found {} raw links, but none of them matched this query.".format(
                len(investigation.results)
            ),
            [
                "- The engines that responded returned nothing relevant to these terms.",
                "- Try broader terms, or a different phrasing of the same question.",
                "- Robin stops here on purpose rather than summarizing unrelated pages.",
            ],
        )

    if investigation.status == "nothing_readable":
        _render_no_results(
            "Found {} relevant results, but none of the pages could be read "
            "over Tor right now.".format(len(investigation.filtered)),
            [
                "- Onion services have irregular uptime; the same pages often answer a few minutes later.",
                "- Retry this investigation in a few minutes.",
                "- Run **Diagnostics › Check Tor and search engines** in the sidebar to confirm Tor is healthy.",
                "- Raise **Depth › Pages to read** so more candidates are tried.",
            ],
        )

    # Kept as the active investigation, so it survives chat reruns. The page is
    # then drawn again from it, the same way as one opened from the history,
    # and the history lists the new investigation.
    st.session_state["active_investigation"] = {
        "query": query,
        "refined": investigation.refined,
        "question": investigation.question,
        "search_queries": list(investigation.search_queries or []),
        "focus": investigation.focus,
        "subjects": [{"kind": e.kind, "value": e.value} for e in investigation.subjects],
        "links": investigation.links,
        "unreachable": investigation.unreachable,
        "model": run_model,
        "model_reason": model_reason,
        "preset": investigation.preset,
        "preset_label": investigation.preset_label,
        "sources": investigation.filtered,
        "scraped": investigation.scraped,
        "summary": investigation.summary,
        "results_count": len(investigation.results),
        "scraped_count": len(investigation.scraped),
        "content_chars": content_chars,
        "max_scrape": max_scrape,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "file": Path(investigation.saved_as).name if investigation.saved_as else "",
    }
    st.session_state["chat_history"] = []
    st.session_state["pivot_suggestions"] = investigation.pivots
    st.session_state["just_finished"] = "saved" if investigation.saved_as else "not_saved"
    st.rerun()

elif _active:
    _finished = st.session_state.pop("just_finished", None)
    if _finished == "saved":
        st.toast("Investigation saved", icon=":material/bookmark_added:")
    with result_slot.container():
        if _finished == "not_saved":
            # The report is on the page and downloadable; only the copy on disk
            # is missing, and that is a mount permission problem with a known fix.
            st.warning(
                "The investigation could not be saved to disk.\n\n"
                'See "Saved investigations fail with permission denied on Linux" in '
                "TROUBLESHOOTING.md."
            )
        _render_investigation(_active)
    _render_chat_panel(_active)
