# Evidence-led briefing and editorial quality

These local rules adapt useful concepts from Data (report composition, validation and visual selection), No AI Slop (minimal editorial editing) and Mermaid Chart (declarative diagrams and rendered inspection). No plugin is necessary.

## Evidence and composition

- Identify the reader's decision: understand the expected task before implementation or review. Do not add business analysis, KPIs or recommendations unless supplied as part of the task.
- Extract atomic claims with their source passage and classify each as expected behaviour, scope, technical constraint, documented decision, example, observable acceptance condition or test procedure. Preserve source revision, exact strings, units, platforms, conditions and exceptions. Merge only equivalent claims; do not silently resolve conflicts.
- Keep an internal mapping of each material claim to a report location. Keep detailed test procedures out of the default briefing; retain observable acceptance conditions and material testability decisions. Do not expose the mapping or source navigation in the report.
- Put the outcome first, then the visual and behavioural context; put limitations beside their consequence. Prefer exact lookup tables for conditions and outcomes. Use headings only when they aid scanning. One main scenario; group exceptions. No mandatory executive summary, appendix, or report-generation commentary.
- Choose the relationship before the rendering technology. For quantitative input, preserve units, bases, missing values, uncertainty and comparable groups; never manufacture a quantitative chart for qualitative requirements. Do not invent a fade curve or time proportions.

## Editorial gate

- Read the entire draft. Preserve source vocabulary and technical precision. Cut filler, repetition, fake insights, abstract nouns, unsupported rationale, redundant captions, generic recaps and overformatted prose. Prefer active voice and specific verbs. Use short paragraphs without forcing every sentence into an identical rhythm.
- Keep examples on a separate blue line and inline UI symbols conspicuous in prose only. Keep the actual wireframe controls faithful to the specification.
- Never delete a unique condition for brevity. A rationale is included only when documented or directly entailed; do not turn the briefing into a spec critique.

## Final gate

- Re-read the source independently of the draft. Match every material item to its final location; check exact strings, numbers, scope, conditions, platform restrictions, and negative requirements. Check scenario arithmetic independently. Repair and recheck affected material.
- Check that diagrams encode the same relationships as the prose, with meaningful edge labels, readable text, no invented nodes, no duplicate explanations and no misleading scale. Prefer declarative renderers for structured graphs. Keep the source definition separately for regeneration, not in the human-facing report.
- Validate SVG structure and local resources before embedding. Inspect actual desktop and narrow-screen output; check clipping, overlaps, missing marks, overflow and legibility. Test offline delivery. If rendering fails, simplify or replace the visual. State unavailable checks in the delivery message, not in the briefing.
- Do not report a fabricated completeness score or claim to have measured reading time. Distinguish source fidelity from external verification of the technical claims.


## Context-switching presentation

The reader first needs a mental model, not the entire implementation contract. Lead with a compact before/expected outcome and the primary visual. Show specified controls as schematic wireflow steps, conditions as an outcome matrix, time as a labelled schematic timeline, and continuation/reset/termination as distinct lifecycle groups when those relationships matter. For other tasks choose a boundary map or before/after comparison only if supported. Prefer short labels and diagram-specific annotations over paragraph cards. Keep the complete approved wording in native expandable sections, and avoid repeating it in the quick view. Check the visible reading volume, clarity of visual sequence, exact UI copy, and mobile layout. The visual layer gets an independent fidelity and editorial audit; it must not invent facts or imply that schematic UI is a verified app screenshot.
