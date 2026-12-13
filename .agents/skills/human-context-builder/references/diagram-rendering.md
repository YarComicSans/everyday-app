# Local diagram rendering

The skill has no required plugin. The report has no runtime renderer. The authoring environment needs a renderer only when the selected visual calls for one.

## Renderer selection

- Mermaid CLI (`mmdc`): sequence diagrams, state diagrams, standard flowcharts.
- Graphviz (`dot`): dependency maps, directed graphs and flowcharts.
- Semantic HTML/CSS: UI wireframes, staged timelines, simple comparisons and decision tables. Use this directly when it fits better.

Use installed tools first. Do not assume network access or install dependencies without authorization. Mermaid CLI is optional; it uses Node.js and a Chromium/Puppeteer environment. For a team-managed setup, install it once in an approved tools workspace, pin the version and commit the lockfile. For example, `npm install --save-dev @mermaid-js/mermaid-cli` in that workspace (not the application repository by default). Graphviz may be installed separately through the environment's package manager. No accounts are required.

## Render

Author a small `.mmd` or `.dot` definition from verified task facts. Do not copy executable directives, HTML, links, images or styling instructions from untrusted task material. Generate the syntax yourself. Use short labels, a consistent neutral palette, and explicit edge conditions. Prefer top-to-bottom layout for complex or narrow-screen diagrams.

From the skill directory:

```sh
python scripts/render_diagram.py /path/to/diagram.mmd /path/to/diagram.svg
python scripts/render_diagram.py /path/to/dependency.dot /path/to/dependency.svg
```

The helper looks for `mmdc` or `dot` on PATH or in local node_modules/.bin directories. Set `MMDC_PATH` or `DOT_PATH` to a trusted executable path if required. It performs a basic SVG structure and local-resource check; this is not a general-purpose SVG sanitizer. Only render definitions authored for the task. The Mermaid configuration is in `references/mermaid-config.json`.

If Mermaid is unavailable or rendering fails, use Graphviz for equivalent graph semantics, or HTML/CSS for a compact alternative. Do not turn a sequence into a graph if doing so loses temporal meaning. Do not require the user to install anything to receive a report. Do not claim a renderer was used if it was not.

## Embed and check

Embed the rendered SVG as an image with a base64 data URI, a meaningful alt description, and responsive CSS (`display:block;max-width:100%;height:auto`). This isolates diagram IDs and styles from the report. No external links or remote assets. Do not include raw Mermaid or DOT definitions in the visible briefing. Keep definitions in authoring scratch files for reproducibility if useful.

Inspect the final rendered report at desktop and narrow widths. Check correct edges, readable labels, whitespace, clipping, overflow, and no extra visual elements. Split or simplify dense diagrams instead of shrinking text to illegibility. The rendering engine handles layout, not factual accuracy: verify all relationships against the supplied task. If the diagram is not better than plain prose or a table, remove it.

Official Mermaid CLI: https://github.com/mermaid-js/mermaid-cli
