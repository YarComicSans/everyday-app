from report_common import *

a = args()
s = sources(a)
root, p, r, items, cs, pairs, decisions = s
a.output.mkdir(parents=True, exist_ok=True)
require(not (a.output / "report.html").exists(), "Output report already exists")
require(len(set(a.preview)) == len(a.preview) <= 4, "At most four unique previews")
meta = []
for n, eid in enumerate(a.preview):
    require(eid in items and "path" in items[eid], "Not an indexed image")
    b = preview(root, items[eid])
    if b is None:
        continue
    f = a.output / f"preview-{n}.jpg"
    f.write_bytes(b)
    meta.append(
        {
            "id": eid,
            "file": f.name,
            "originalPath": items[eid]["path"],
            "originalSha256": items[eid]["sha256"],
            "previewSha256": digest(f),
            "transform": "sips -Z 1200 jpeg quality 65",
        }
    )
save(a.output / "previews.json", meta)
save(a.output / "author-packet.json", packet(r, cs, pairs, decisions))
print("Prepared", len(pairs), "results;", len(meta), "previews")
