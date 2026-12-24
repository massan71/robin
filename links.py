"""What connects a company, domain or group to the sources about it.

The link view of an investigation: who claims the leak, who reported it, which
onion sites name it, and what its public records point to. It is built only for
organisations, groups and domains. A person, an email address, a phone number
or an account gets no map of connections.
"""

import csv
import io
from urllib.parse import urlparse

from entities import DOMAIN, NAME, ORGANISATION

MAPPED_KINDS = (ORGANISATION, NAME, DOMAIN)
MAX_LINKS = 60


def build_links(subjects, sources):
    """The connections, as {"from", "relation", "to", "kind", "source"} rows."""
    mapped = [e for e in subjects if e.kind in MAPPED_KINDS]
    if not mapped or len(mapped) != len(subjects):
        return []
    rows, seen = [], set()

    def add(start, relation, end, kind, source):
        key = (start.lower(), relation, str(end).lower())
        if end and key not in seen and len(rows) < MAX_LINKS:
            seen.add(key)
            rows.append({"from": start, "relation": relation, "to": str(end)[:120],
                         "kind": kind, "source": source})

    for item in sources or []:
        about = " ".join(str(item.get(k) or "") for k in ("title", "link", "cite_as"))
        start = next((e for e in mapped if e.names(about)), mapped[0]).label
        link = str(item.get("link") or "")
        if "links" in item:
            for edge in item.get("links") or []:
                add(start, edge.get("relation", ""), edge.get("value"), edge.get("kind", ""), link)
        elif ".onion" in link:
            add(start, "named on", urlparse(link).hostname, "onion", link)
    return rows


def links_csv(rows):
    """The connections as CSV, for a spreadsheet or a graph tool. This is an
    export only: Robin never reads it back."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["From", "Relation", "To", "Type", "Source"])
    for row in rows:
        # A leading = + - @ would run as a formula in a spreadsheet.
        writer.writerow(["'" + v if v[:1] in "=+-@" else v for v in
                         (str(row.get(k) or "") for k in ("from", "relation", "to", "kind", "source"))])
    return out.getvalue()


_NODE_COLOURS = {"group": "#F87171", "onion": "#A78BFA", "outlet": "#60A5FA", "domain": "#34D399",
                 "host": "#34D399", "address": "#94A3B8", "registrar": "#FBBF24"}


def _quoted(text):
    """A Graphviz string. Names come from third parties: nothing in one may
    close the string or be read as markup."""
    text = "".join(c for c in str(text) if c.isprintable())
    text = text if len(text) <= 34 else text[:14] + "\u2026" + text[-18:]
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def links_dot(rows):
    """The connections as a Graphviz graph."""
    ids, lines = {}, []

    def node(name, kind):
        if name not in ids:
            ids[name] = "n{}".format(len(ids))
            colour = _NODE_COLOURS.get(kind, "#7C3AED")
            fill = "#2A1F4D" if kind == "subject" else "#171A23"
            lines.append("{} [label={}, color=\"{}\", fillcolor=\"{}\"];".format(
                ids[name], _quoted(name), colour, fill))
        return ids[name]

    for row in rows:
        start = node(row["from"], "subject")
        end = node(row["to"], row["kind"])
        lines.append("{} -> {} [label={}];".format(start, end, _quoted(row["relation"])))
    return ("digraph { rankdir=LR; bgcolor=\"transparent\"; nodesep=0.18; ranksep=1.1; "
            "node [shape=box, style=\"rounded,filled\", fontname=\"Helvetica\", fontsize=11, "
            "fontcolor=\"#E6E8EE\"]; edge [color=\"#4B5168\", fontcolor=\"#8B90A3\", "
            "fontname=\"Helvetica\", fontsize=9]; " + " ".join(lines) + " }")
