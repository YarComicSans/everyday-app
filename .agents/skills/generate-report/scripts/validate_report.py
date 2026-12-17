from report_common import *
from html.parser import HTMLParser


class Scan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.records = []
        self.ids = []
        self.links = []

    def handle_starttag(self, t, a):
        d = dict(a)
        if "id" in d:
            self.ids.append(d["id"])
        if t == "a":
            self.links.append(d["href"])
        if any(k.startswith("data-") for k in d):
            self.records.append(d)


a = args()
s = sources(a)
root, p, r, items, cs, pairs, decisions = s
m = load(a.output / "report.json")
a.fallback = m["fallback"]
pv = prepared(a, s)
b = fallback(s) if a.fallback else load(a.output / "brief.json")
out = a.output / "report.html"
text = out.read_text()
require(text == render(a, s, b, pv), "HTML differs from fixed renderer")
q = Scan()
q.feed(text)


def eq(actual, expected, name):
    require(collections.Counter(actual) == collections.Counter(expected), name + " mismatch")


eq(
    [
        (d["data-claim"], d["data-platform"], d["data-status"])
        for d in q.records
        if "data-claim" in d and "data-status" in d
    ],
    [(c, k, v["status"]) for (c, k), v in pairs.items()],
    "Claim statuses",
)
eq(
    [
        (d["data-requirement"], d["data-platform"], d["data-status"])
        for d in q.records
        if "data-requirement" in d
    ],
    [
        (x["id"], k, v)
        for x in r["requirements"]
        for k, v in {"overall": x["overall"], **x["platforms"]}.items()
    ],
    "Requirement statuses",
)
eq(
    [
        (d["data-claim"], d["data-platform"], d["data-disposition"], d["data-owner"])
        for d in q.records
        if "data-disposition" in d
    ],
    [(c, k, v["disposition"], v["owner"]) for (c, k), v in decisions.items()],
    "Dispositions",
)
eq(
    [
        (d["data-count-scope"], d["data-platform"], d["data-status"], int(d["data-count"]))
        for d in q.records
        if "data-count" in d
    ],
    [("requirements", "overall", k, v) for k, v in r["counts"]["requirements"].items()]
    + [
        ("claims", p, k, v)
        for p, cs in r["counts"]["claims"].items()
        for k, v in cs.items()
        if k != "passedFraction"
    ],
    "Counts",
)
eq(
    [d["data-feature-passed"] for d in q.records if "data-feature-passed" in d],
    [str(r["featurePassed"]).lower()],
    "Feature verdict",
)
eq(
    [
        (d["data-followup"], d["data-capability"], d["data-objective"])
        for d in q.records
        if "data-followup" in d
    ],
    [(x["claim"], x["capability"], x["objective"]) for x in r["followUps"]],
    "Follow-ups",
)
require(
    len(q.ids) == len(set(q.ids)) and all(x[1:] in q.ids for x in q.links if x.startswith("#")),
    "Broken internal links",
)
require(
    m["reportSha256"] == digest(out)
    and m["reviewSha256"] == digest(p / "review.json")
    and m["decisionsSha256"] == (digest(a.decisions) if a.decisions else None)
    and m["counts"] == r["counts"],
    "Report metadata mismatch",
)
print(
    "PASS: source identity, canonical HTML, all status/count/disposition records, follow-ups, previews and links"
)
