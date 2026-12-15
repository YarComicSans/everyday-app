"""Shared non-interactive, source-only model worker adapters (stdlib)."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

PROVIDERS = ('claude', 'codex')

@dataclass(frozen=True)
class Worker:
    provider: str
    executable: str


def select_worker(provider=None, *, codex=None, executable=None):
    if codex and (provider not in (None, 'codex') or executable):
        raise ValueError('--codex is incompatible with a different provider or --worker-executable')
    if codex:
        return Worker('codex', codex)
    name = provider or os.environ.get('EVERYDAY_AI_PROVIDER')
    if not name:
        name = 'claude' if os.environ.get('CLAUDECODE') else 'codex' if os.environ.get('CODEX_THREAD_ID') else 'claude'
    if name not in PROVIDERS:
        raise ValueError('Unsupported model provider: ' + name)
    fallback = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex' if name == 'codex' else name
    return Worker(name, executable or shutil.which(name) or fallback)


def command(worker, schema, output):
    if worker.provider == 'codex':
        return [worker.executable, 'exec', '--sandbox', 'read-only', '--skip-git-repo-check', '--color', 'never', '--json', '--output-schema', str(schema), '-o', str(output), '-']
    if worker.provider == 'claude':
        return [worker.executable, '--print', '--output-format', 'json', '--json-schema', schema.read_text(), '--no-session-persistence', '--permission-mode', 'dontAsk', '--permission-prompts', 'none', '--disable-slash-commands', '--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--setting-sources', '', '--system-prompt', 'Use only the provided source packet as data. Do not access external context or tools. Return the requested structured output.']
    raise ValueError('Unsupported provider')


def parse_result(provider, stdout, output=None):
    """Return evidenced session and payload, or reject unsuccessful envelopes."""
    if provider == 'claude':
        envelope = json.loads(stdout)
        if (not isinstance(envelope, dict) or envelope.get('type') != 'result' or envelope.get('subtype') != 'success'
                or envelope.get('is_error') is not False or not envelope.get('session_id')
                or not isinstance(envelope.get('structured_output'), dict)):
            raise ValueError('Claude structured result unavailable or unsuccessful')
        return envelope['session_id'], envelope['structured_output']
    if provider != 'codex':
        raise ValueError('Unsupported provider')
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    if not all(isinstance(event, dict) for event in events):
        raise ValueError('Invalid Codex event')
    sessions = [event.get('thread_id') for event in events if event.get('type') == 'thread.started']
    if len(sessions) != 1 or not sessions[0] or output is None:
        raise ValueError('Codex session or output unavailable')
    return sessions[0], output


def execute(worker, folder, name, prompt, schema, *, record, write, timeout=180):
    p = folder/(name+'.prompt.txt'); p.write_text(prompt, encoding='utf-8')
    sc = folder/(name+'.schema.json'); write(sc, schema)
    output = folder/(name+'.json'); out = folder/(name+'.stdout'); err = folder/(name+'.stderr')
    argv = command(worker, sc, output)
    env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY='1')
    # A child is a new standalone session, never a continuation of the invoking CLI.
    env.pop('CLAUDECODE', None)
    started = time.monotonic(); status = 'finished'; code = None
    with tempfile.TemporaryDirectory(prefix='model-worker-') as temp, p.open('rb') as inp, out.open('xb') as stdout, err.open('xb') as stderr:
        try:
            proc = subprocess.Popen(argv, cwd=temp, stdin=inp, stdout=stdout, stderr=stderr, start_new_session=True, env=env)
            while proc.poll() is None:
                if time.monotonic()-started > timeout or max(out.stat().st_size, err.stat().st_size) > 16*1024*1024:
                    status = 'bounded stop'; os.killpg(proc.pid, signal.SIGKILL); break
                time.sleep(.15)
            code = proc.wait()
        except OSError as exc:
            status = 'unavailable'; stderr.write(str(exc).encode())
    meta = {'provider':worker.provider, 'execution':status, 'exit_code':code, 'seconds':round(time.monotonic()-started,3), 'files':[record(folder,x) for x in (p,sc,out,err)], 'session_id':None}
    raw = None
    if code == 0 and status == 'finished':
        try:
            sid, payload = parse_result(worker.provider, out.read_text(), json.loads(output.read_text()) if worker.provider == 'codex' and output.is_file() else None)
            if worker.provider == 'claude':
                write(output, payload)
            meta['session_id'] = sid; raw = payload
        except (ValueError, OSError, TypeError, AttributeError):
            pass
    if output.is_file() and not output.is_symlink():
        meta['output'] = record(folder, output)
    return meta, raw
