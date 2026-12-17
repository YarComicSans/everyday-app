#!/usr/bin/env python3
"""Render a locally generated Mermaid or Graphviz definition as a standalone SVG."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def local_command(name):
    override = os.environ.get(name.upper() + '_PATH')
    candidates = ([Path(override)] if override else []) + [
        Path.cwd() / 'node_modules' / '.bin' / name,
        Path(__file__).resolve().parent.parent / 'node_modules' / '.bin' / name,
    ]
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.resolve())
    return shutil.which(name)


def validate_svg(path):
    root = ET.parse(path).getroot()
    if root.tag != '{http://www.w3.org/2000/svg}svg' or not root.get('viewBox'):
        raise ValueError('Expected an SVG with a viewBox')
    for element in root.iter():
        tag = element.tag.rsplit('}', 1)[-1]
        if tag in ('script', 'iframe', 'object', 'embed'):
            raise ValueError(f'Unexpected active content: {tag}')
        for key, value in element.attrib.items():
            key = key.rsplit('}', 1)[-1].lower()
            if key.startswith('on'):
                raise ValueError('Unexpected event handler')
            if key in ('href', 'src') and not value.startswith('#'):
                raise ValueError('Unexpected non-local resource: ' + value)
        values = list(element.attrib.values()) + ([element.text] if tag == 'style' and element.text else [])
        for value in values:
            if re.search(r'@import\b', value, re.I):
                raise ValueError('External CSS import is not allowed')
            for ref in re.findall(r'url\(\s*[\"\']?([^\)\"\']+)', value, re.I):
                if not ref.strip().startswith('#'):
                    raise ValueError('Unexpected non-local CSS resource: ' + ref)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Locally authored .mmd or .dot file')
    parser.add_argument('output', type=Path, help='Output .svg file')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if not source.is_file() or output.suffix.lower() != '.svg':
        parser.error('Provide an existing source file and an .svg output path.')
    if source.suffix.lower() in ('.mmd', '.mermaid'):
        name = 'mmdc'
    elif source.suffix.lower() in ('.dot', '.gv'):
        name = 'dot'
    else:
        parser.error('Supported source formats: .mmd, .mermaid, .dot, .gv')
    renderer = local_command(name)
    if not renderer:
        parser.exit(2, f'{name} is unavailable. See references/diagram-rendering.md; do not install automatically.\n')
    with tempfile.TemporaryDirectory(prefix='hcb-render-') as tmp:
        rendered = Path(tmp) / 'diagram.svg'
        if name == 'mmdc':
            config = Path(__file__).resolve().parent.parent / 'references' / 'mermaid-config.json'
            cmd = [renderer, '-i', str(source), '-o', str(rendered), '-c', str(config), '-b', 'transparent']
        else:
            cmd = [renderer, '-Tsvg', str(source), '-o', str(rendered)]
        subprocess.run(cmd, check=True, timeout=60)
        validate_svg(rendered)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(rendered, output)
    print(output)


if __name__ == '__main__':
    main()
