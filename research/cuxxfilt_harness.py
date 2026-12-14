#!/usr/bin/env python3
import collections
import hashlib
import json
import os
import random
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BIN = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
SEED = 0xC0FFEE13576
rng = random.Random(SEED)
MAX_CAPTURE = 2 * 1024 * 1024
MAX_AS = 768 * 1024 * 1024
TIMEOUT = 1.25

def child_limits():
    resource.setrlimit(resource.RLIMIT_AS, (MAX_AS, MAX_AS))
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CORE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    os.setsid()

def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def snap_files(root: Path):
    result = []
    for p in root.rglob('*'):
        if p.is_file():
            try:
                result.append((str(p.relative_to(root)), p.stat().st_size, digest(p.read_bytes())))
            except OSError:
                result.append((str(p.relative_to(root)), -1, 'unreadable'))
    return sorted(result)

def run_case(case_id: str, data: bytes, mode: str, timeout: float = TIMEOUT):
    with tempfile.TemporaryDirectory(prefix='cuxxfilt-case-') as td:
        td_path = Path(td)
        before = snap_files(td_path)
        if mode == 'argv':
            if b'\x00' in data or len(data) > 60000:
                return {'case_id': case_id, 'mode': mode, 'skipped': 'argv-limit-or-NUL'}
            cmd = [os.fsencode(BIN), data]
            stdin = None
        else:
            cmd = [os.fsencode(BIN)]
            stdin = data + (b'' if data.endswith(b'\n') else b'\n')
        started = time.monotonic()
        try:
            p = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=td,
                env={'LC_ALL': 'C', 'LANG': 'C', 'PATH': os.environ.get('PATH', '')},
                preexec_fn=child_limits,
            )
            try:
                stdout, stderr = p.communicate(stdin, timeout=timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                stdout, stderr = p.communicate()
            rc = p.returncode
        except OSError as exc:
            return {
                'case_id': case_id,
                'mode': mode,
                'input_len': len(data),
                'input_sha256': digest(data),
                'launch_error': repr(exc),
            }
        elapsed = time.monotonic() - started
        after = snap_files(td_path)
        signal_num = -rc if rc is not None and rc < 0 else None
        return {
            'case_id': case_id,
            'mode': mode,
            'input_len': len(data),
            'input_sha256': digest(data),
            'input_hex_prefix': data[:256].hex(),
            'returncode': rc,
            'signal': signal_num,
            'timed_out': timed_out,
            'elapsed_seconds': elapsed,
            'stdout_len': len(stdout),
            'stderr_len': len(stderr),
            'stdout_sha256': digest(stdout),
            'stderr_sha256': digest(stderr),
            'stdout_hex_prefix': stdout[:512].hex(),
            'stderr_hex_prefix': stderr[:512].hex(),
            'filesystem_before': before,
            'filesystem_after': after,
            'filesystem_changed': before != after,
            'output_ratio': len(stdout) / max(1, len(data)),
            'capture_over_limit': len(stdout) > MAX_CAPTURE or len(stderr) > MAX_CAPTURE,
        }

valid = [
    b'_Z3foov',
    b'_Z3fooi',
    b'_ZN3foo3barEi',
    b'_Z1fIiEvT_',
    b'_ZTVN10__cxxabiv117__class_type_infoE',
    b'_ZN4cuda3std3__46vectorIiNS1_9allocatorIiEEE6resizeEm',
    b'_ZN6thrust6detail15execution_policyINS_3seq_tEED2Ev',
]
invalid = [b'', b'_', b'_Z', b'_ZN', b'_Z0', b'_Z999999999999999999999999999999A', b'not_mangled']

cases = []
for i, value in enumerate(valid):
    cases.append((f'valid-{i}', value, 'control'))
for i, value in enumerate(invalid):
    cases.append((f'invalid-{i}', value, 'control'))

# Structured depth, length, substitution, template, and qualifier stress.
for n in [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384]:
    cases.append((f'nested-name-{n}', b'_ZN' + (b'1A' * n) + b'Ev', 'structured'))
    cases.append((f'template-types-{n}', b'_Z1fI' + (b'i' * n) + b'Ev', 'structured'))
    cases.append((f'substitution-{n}', b'_Z1f' + (b'S_' * n), 'structured'))
    cases.append((f'qualifier-{n}', b'_Z1f' + (b'PKVR' * n) + b'i', 'structured'))
for digits in [1, 2, 8, 32, 128, 512, 2048, 8192, 32768]:
    cases.append((f'length-digits-{digits}', b'_Z' + (b'9' * digits) + b'A', 'structured'))
for size in [256, 1024, 4096, 16384, 32768, 65536, 131072, 262144]:
    cases.append((f'stdin-random-{size}', b'_Z' + rng.randbytes(size - 2), 'stdin-only'))
    cases.append((f'stdin-repeated-{size}', b'_Z' + (b'N1AIiEE' * ((size - 2) // 7 + 1))[:size-2], 'stdin-only'))

bases = valid + invalid + [b'_ZN1A1B1C1D1EEv', b'_Z1fIiiiiiEvT_']
alphabet = b'_ZNESIKPRVO0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ$.'
for i in range(3000):
    data = bytearray(rng.choice(bases))
    for _ in range(rng.randint(1, 12)):
        op = rng.randrange(6)
        if op == 0 and data:
            del data[rng.randrange(len(data))]
        elif op == 1:
            data.insert(rng.randrange(len(data) + 1), rng.choice(alphabet))
        elif op == 2 and data:
            data[rng.randrange(len(data))] = rng.choice(alphabet)
        elif op == 3 and data:
            a = rng.randrange(len(data))
            b = min(len(data), a + rng.randint(1, 32))
            at = rng.randrange(len(data) + 1)
            data[at:at] = data[a:b]
        elif op == 4:
            data.extend(rng.choice([b'E', b'S_', b'IiE', b'PK', b'999999999']))
        else:
            data[:0] = b'_Z'
        if len(data) > 4096:
            del data[4096:]
    cases.append((f'mutate-{i}', bytes(data), 'mutation'))

# Pure grammar-shaped random cases.
for i in range(1500):
    components = []
    for _ in range(rng.randint(1, 80)):
        name = bytes(rng.choice(b'abcdefghijklmnopqrstuvwxyz') for _ in range(rng.randint(1, 16)))
        components.append(str(len(name)).encode() + name)
    value = b'_ZN' + b''.join(components) + b'E' + rng.choice([b'v', b'i', b'PKi', b'IiiE'])
    if rng.random() < 0.35:
        value = value[:-rng.randint(1, min(8, len(value)))]
    cases.append((f'grammar-{i}', value, 'grammar'))

results = []
counters = collections.Counter()
anomalies = []
max_elapsed = None
max_ratio = None
max_stdout = None

for case_id, data, category in cases:
    modes = ['stdin'] if category == 'stdin-only' else ['argv', 'stdin']
    for mode in modes:
        r = run_case(case_id, data, mode, timeout=3.0 if len(data) > 32768 else TIMEOUT)
        r['category'] = category
        results.append(r)
        if 'skipped' in r:
            counters['skipped'] += 1
            continue
        if 'launch_error' in r:
            counters['launch_error'] += 1
            anomalies.append(r)
            continue
        counters['executions'] += 1
        counters[f'returncode:{r["returncode"]}'] += 1
        if r['signal'] is not None:
            counters['signals'] += 1
        if r['timed_out']:
            counters['timeouts'] += 1
        if r['filesystem_changed']:
            counters['filesystem_changes'] += 1
        if r['capture_over_limit']:
            counters['capture_over_limit'] += 1
        for key, current in [('elapsed_seconds', r['elapsed_seconds']), ('output_ratio', r['output_ratio']), ('stdout_len', r['stdout_len'])]:
            target = {'elapsed_seconds': max_elapsed, 'output_ratio': max_ratio, 'stdout_len': max_stdout}[key]
            if target is None or current > target[key]:
                record = {'case_id': case_id, 'mode': mode, key: current, 'input_len': len(data), 'input_sha256': digest(data)}
                if key == 'elapsed_seconds': max_elapsed = record
                elif key == 'output_ratio': max_ratio = record
                else: max_stdout = record
        if r['signal'] is not None or r['timed_out'] or r['filesystem_changed'] or r['capture_over_limit']:
            anomalies.append(r)

# Replay every technical anomaly three times to distinguish deterministic behavior.
replay = []
anomaly_keys = {(r['case_id'], r['mode']) for r in anomalies if 'launch_error' not in r}
case_map = {case_id: data for case_id, data, _ in cases}
for case_id, mode in sorted(anomaly_keys):
    data = case_map[case_id]
    for iteration in range(3):
        rr = run_case(f'{case_id}-replay-{iteration}', data, mode, timeout=4.0)
        rr['original_case_id'] = case_id
        replay.append(rr)

control_summary = []
for r in results:
    if r.get('category') == 'control':
        control_summary.append(r)

reportable_technical_primitive = any(
    r.get('signal') in {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL}
    for r in results + replay
)
summary = {
    'binary': str(BIN),
    'binary_sha256': digest(BIN.read_bytes()),
    'seed': SEED,
    'case_count': len(cases),
    'counters': dict(counters),
    'max_elapsed': max_elapsed,
    'max_output_ratio': max_ratio,
    'max_stdout': max_stdout,
    'anomaly_count': len(anomalies),
    'replay_count': len(replay),
    'memory_corruption_or_fatal_signal_observed': reportable_technical_primitive,
    'scope_changed_demonstrated': False,
    'protected_authority_compromised': False,
    'reportable_finding': False,
    'notes': [
        'Normal rejection, unchanged echo output, process-local nonzero exit, and output formatting are not treated as vulnerabilities.',
        'A fatal signal would remain a technical candidate only until a realistic bounty-scope authority and impact were demonstrated.',
    ],
}
OUT.mkdir(parents=True, exist_ok=True)
(OUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
(OUT / 'controls.json').write_text(json.dumps(control_summary, indent=2) + '\n')
(OUT / 'anomalies.json').write_text(json.dumps(anomalies, indent=2) + '\n')
(OUT / 'replay.json').write_text(json.dumps(replay, indent=2) + '\n')
(OUT / 'harness-source.sha256').write_text(digest(Path(__file__).read_bytes()) + '  harness.py\n')
print(json.dumps(summary, indent=2))
