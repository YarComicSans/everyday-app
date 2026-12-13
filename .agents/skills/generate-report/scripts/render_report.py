from report_common import *

a = args()
s = sources(a)
pv = prepared(a, s)
b = fallback(s) if a.fallback else load(a.output / "brief.json")
out = a.output / "report.html"
require(not out.exists(), "Output exists; use a new output directory")
out.write_text(render(a, s, b, pv))
save(
    a.output / "report.json",
    {
        "reviewSha256": digest(s[1] / "review.json"),
        "reportSha256": digest(out),
        "decisionsSha256": digest(a.decisions) if a.decisions else None,
        "fallback": a.fallback,
        "counts": s[2]["counts"],
    },
)
print(out)
