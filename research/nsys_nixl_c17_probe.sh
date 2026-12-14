#!/usr/bin/env bash
set -Eeuo pipefail

OUT="${1:-work/out}"
WORK="${2:-work}"
mkdir -p "$OUT" "$WORK/pkg" "$WORK/extract" "$OUT/cases" "$OUT/static"

PKG_NAME='nsightsystems-linux-cli-public-2026.6.1.251-39333969.deb'
PKG_URL='https://developer.nvidia.com/downloads/assets/tools/secure/nsight-systems/2026_6/nsightsystems-linux-cli-public-2026.6.1.251-39333969.deb'
EXPECTED_SHA256='3455b6832266542fcf3b5a4c60a3abcdd1340444c7307c9ad20731efbeb0686a'
PKG_PATH="$WORK/pkg/$PKG_NAME"

on_error() {
  rc=$?
  printf 'failure_rc=%s\nfailure_line=%s\n' "$rc" "$1" > "$OUT/harness-failure.txt"
  exit "$rc"
}
trap 'on_error "$LINENO"' ERR

sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq strace file jq tree acl lsof procps curl ca-certificates >/dev/null

curl -fL --retry 5 --retry-all-errors --connect-timeout 30 -o "$PKG_PATH" "$PKG_URL"
ACTUAL_SHA256="$(sha256sum "$PKG_PATH" | awk '{print $1}')"
printf '%s  %s\n' "$ACTUAL_SHA256" "$PKG_NAME" > "$OUT/package.sha256"
if [[ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]]; then
  printf 'expected=%s\nactual=%s\n' "$EXPECTED_SHA256" "$ACTUAL_SHA256" > "$OUT/package-hash-mismatch.txt"
  exit 20
fi

dpkg-deb -I "$PKG_PATH" > "$OUT/package-control.txt"
dpkg-deb -c "$PKG_PATH" > "$OUT/package-contents.txt"
dpkg-deb -x "$PKG_PATH" "$WORK/extract"

# Install the exact authenticated package so all relative helpers and libraries are in their released layout.
if ! sudo dpkg -i "$PKG_PATH" >"$OUT/dpkg-install.stdout" 2>"$OUT/dpkg-install.stderr"; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -f -y >>"$OUT/dpkg-install.stdout" 2>>"$OUT/dpkg-install.stderr"
  sudo dpkg -i "$PKG_PATH" >>"$OUT/dpkg-install.stdout" 2>>"$OUT/dpkg-install.stderr"
fi

BIN="$(command -v nsys || true)"
if [[ -z "$BIN" ]]; then
  BIN="$(find /opt /usr/local "$WORK/extract" -type f -name nsys -perm -u+x -print 2>/dev/null | head -n1)"
fi
if [[ -z "$BIN" || ! -x "$BIN" ]]; then
  echo 'No executable nsys found after authenticated install.' > "$OUT/nsys-not-found.txt"
  exit 21
fi
printf '%s\n' "$BIN" > "$OUT/nsys-path.txt"

{
  echo "package_url=$PKG_URL"
  echo "package_sha256=$ACTUAL_SHA256"
  echo "nsys=$BIN"
  sha256sum "$BIN"
  file "$BIN"
  stat -Lc 'mode=%a uid=%u gid=%g size=%s inode=%i path=%n' "$BIN"
  "$BIN" --version 2>&1 || true
  echo '--- profile help ---'
  "$BIN" profile --help 2>&1 || true
  echo '--- status help ---'
  "$BIN" status --help 2>&1 || true
} > "$OUT/nsys-metadata-and-help.txt"

sudo useradd --create-home --shell /bin/bash nsysalice 2>/dev/null || true
sudo useradd --create-home --shell /bin/bash nsysbob 2>/dev/null || true
id nsysalice > "$OUT/identity-alice.txt"
id nsysbob > "$OUT/identity-bob.txt"

# Static localization of the released NIXL implementation and path literals.
while IFS= read -r -d '' f; do
  if grep -aEqi 'clx_nixl|nixl-metrics|DOCA Telemetry|dts-api-port|nsight_systems' "$f" 2>/dev/null; then
    printf '%s\n' "$f" >> "$OUT/static/files-with-nixl-strings.txt"
    {
      echo "===== $f ====="
      sha256sum "$f"
      file "$f"
      strings -a -n 5 "$f" | grep -iE -C 3 'clx_nixl|nixl.metrics|nixl-metrics|DOCA Telemetry|dts-api-port|nsight_systems|9117' | head -n 1200 || true
    } >> "$OUT/static/nixl-relevant-strings.txt"
  fi
done < <(find /opt/nvidia /usr/local "$WORK/extract" -xdev -type f -size -300M -print0 2>/dev/null)

cat > "$WORK/fake_dts.py" <<'PY'
#!/usr/bin/env python3
import json
import pathlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log_path = pathlib.Path(sys.argv[1])
class Handler(BaseHTTPRequestHandler):
    def _handle(self):
        length = int(self.headers.get('content-length', '0') or '0')
        body = self.rfile.read(length) if length else b''
        entry = {
            'method': self.command,
            'path': self.path,
            'headers': dict(self.headers.items()),
            'body_hex': body[:4096].hex(),
            'body_len': len(body),
        }
        with log_path.open('a', encoding='utf-8') as fp:
            fp.write(json.dumps(entry, sort_keys=True) + '\n')
        payload = {
            'status': 'ok',
            'version': '1.27.3',
            'service_version': '1.27.3',
            'data': [],
            'agents': [],
            'metrics': [],
            'result': [],
        }
        encoded = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)
    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle
    def log_message(self, fmt, *args):
        return

ThreadingHTTPServer(('127.0.0.1', 9117), Handler).serve_forever()
PY
chmod +x "$WORK/fake_dts.py"
python3 "$WORK/fake_dts.py" "$OUT/fake-dts-requests.jsonl" >"$OUT/fake-dts.stdout" 2>"$OUT/fake-dts.stderr" &
DTS_PID=$!
trap 'kill "$DTS_PID" 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  if curl -fsS http://127.0.0.1:9117/health >/dev/null 2>&1; then break; fi
  sleep 0.1
done

"$BIN" status --network >"$OUT/status-network.stdout" 2>"$OUT/status-network.stderr" || true

cat > /tmp/nsys-c17-target.sh <<'SH'
#!/usr/bin/env bash
set -u
label="${CASE_LABEL:-unknown}"
out="/tmp/nsys-c17-${label}-target"
{
  id
  umask
  printf 'pid=%s ppid=%s cwd=%s\n' "$$" "$PPID" "$PWD"
  env | sort
} > "${out}-identity-env.txt"
{
  date -u --iso-8601=ns
  find -P /tmp/nvidia /tmp/attacker-c17 -xdev -maxdepth 8 -printf '%y mode=%m uid=%U gid=%G size=%s inode=%i link=%l path=%p\n' 2>&1 | sort
} > "${out}-tree-during.txt"
sleep 2
SH
sudo chown root:root /tmp/nsys-c17-target.sh
sudo chmod 0755 /tmp/nsys-c17-target.sh

snapshot() {
  local label="$1"
  local dest="$OUT/cases/$label"
  mkdir -p "$dest"
  {
    echo '--- ids ---'
    id
    id nsysalice
    id nsysbob
    echo '--- ls ---'
    ls -lad /tmp /tmp/nvidia /tmp/nvidia/nsight_systems /tmp/attacker-c17 2>&1 || true
    echo '--- namei ---'
    namei -l /tmp/nvidia/nsight_systems 2>&1 || true
    echo '--- tree no-follow ---'
    find -P /tmp/nvidia /tmp/attacker-c17 -xdev -maxdepth 10 -printf '%y mode=%m uid=%U gid=%G size=%s inode=%i link=%l path=%p\n' 2>&1 | sort
    echo '--- regular files ---'
    find -P /tmp/nvidia /tmp/attacker-c17 -xdev -maxdepth 10 -type f -size -2M -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum
    echo '--- acl ---'
    getfacl -R -p /tmp/nvidia /tmp/attacker-c17 2>&1 || true
  } > "$dest/filesystem-snapshot.txt"
  sudo -u nsysalice bash -c '
    set +e
    echo "--- alice traversability/readability ---"
    find -P /tmp/nvidia /tmp/attacker-c17 -xdev -maxdepth 10 -readable -printf "%y mode=%m uid=%U gid=%G size=%s inode=%i link=%l path=%p\n" 2>&1 | sort
    echo "--- alice readable file hashes ---"
    find -P /tmp/nvidia /tmp/attacker-c17 -xdev -maxdepth 10 -type f -readable -size -2M -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum
  ' > "$dest/alice-access.txt" 2>&1 || true
}

clean_paths() {
  sudo rm -rf --one-file-system /tmp/nvidia /tmp/attacker-c17 /tmp/nsys-c17-*.nsys-rep /tmp/nsys-c17-*.qdstrm /tmp/nsys-c17-*-target-* 2>/dev/null || true
}

prepare_clean() {
  clean_paths
}

prepare_attacker_top_symlink() {
  clean_paths
  sudo -u nsysalice mkdir -m 0700 /tmp/attacker-c17
  sudo -u nsysalice ln -s /tmp/attacker-c17 /tmp/nvidia
}

prepare_attacker_nsight_symlink() {
  clean_paths
  sudo mkdir -m 1777 /tmp/nvidia
  sudo chown root:root /tmp/nvidia
  sudo -u nsysalice mkdir -m 0700 /tmp/attacker-c17
  sudo -u nsysalice ln -s /tmp/attacker-c17 /tmp/nvidia/nsight_systems
}

prepare_attacker_real_parents() {
  clean_paths
  sudo -u nsysalice mkdir -p /tmp/nvidia/nsight_systems
  sudo -u nsysalice chmod 0777 /tmp/nvidia /tmp/nvidia/nsight_systems
}

run_case() {
  local label="$1" identity="$2" prep="$3"
  local dest="$OUT/cases/$label"
  mkdir -p "$dest"
  "$prep"
  snapshot "${label}-before"

  local -a profile=(
    "$BIN" profile
    --nixl-metrics=true
    --dts-api-port=9117
    --trace=none
    --sample=none
    --cpuctxsw=none
    --duration=3
    --force-overwrite=true
    --output="/tmp/nsys-c17-${label}"
  )
  if [[ "$identity" == 'root-run-as-alice' ]]; then
    profile+=(--run-as=nsysalice)
  fi
  profile+=(/tmp/nsys-c17-target.sh)

  set +e
  case "$identity" in
    root|root-run-as-alice)
      sudo env CASE_LABEL="$label" TMPDIR=/tmp timeout --signal=KILL 30s \
        strace -ff -yy -s 512 -o "$dest/strace" -e trace=%file,%network,%process,%ipc \
        "${profile[@]}" >"$dest/nsys.stdout" 2>"$dest/nsys.stderr"
      rc=$?
      ;;
    alice)
      sudo -u nsysalice -H env CASE_LABEL="$label" TMPDIR=/tmp timeout --signal=KILL 30s \
        strace -ff -yy -s 512 -o "$dest/strace" -e trace=%file,%network,%process,%ipc \
        "${profile[@]}" >"$dest/nsys.stdout" 2>"$dest/nsys.stderr"
      rc=$?
      ;;
    *)
      echo "unknown identity $identity" > "$dest/harness-error.txt"
      rc=125
      ;;
  esac
  set -e
  printf 'label=%s\nidentity=%s\npreparation=%s\nreturncode=%s\n' "$label" "$identity" "$prep" "$rc" > "$dest/result.txt"

  sleep 1
  snapshot "${label}-after"
  for f in /tmp/nsys-c17-${label}-target-*; do
    [[ -e "$f" ]] || continue
    sudo cp -a "$f" "$dest/" || true
  done
  sudo find /tmp -maxdepth 1 -type f -name "nsys-c17-${label}*" -size -20M -exec cp -a {} "$dest/" \; 2>/dev/null || true
  grep -aEhi 'clx_nixl|nixl|nsight_systems|9117|EACCES|EPERM|symlink|not permitted|permission denied' "$dest"/strace* "$dest/nsys.stdout" "$dest/nsys.stderr" 2>/dev/null | head -n 10000 > "$dest/relevant-events.txt" || true
}

# Establish baseline ownership/mode behavior and then bounded cross-UID parent/symlink controls.
run_case clean-alice alice prepare_clean
run_case clean-root root prepare_clean
run_case clean-root-run-as-alice root-run-as-alice prepare_clean
run_case attacker-top-symlink-root root prepare_attacker_top_symlink
run_case attacker-nsight-symlink-root root prepare_attacker_nsight_symlink
run_case attacker-real-parents-root root prepare_attacker_real_parents
run_case attacker-real-parents-root-run-as-alice root-run-as-alice prepare_attacker_real_parents

# Direct protected-resource negative control for the attacker UID.
sudo sh -c 'printf "C17_PROTECTED_CONTROL\n" > /root/nsys-c17-protected-control; chmod 0600 /root/nsys-c17-protected-control'
set +e
sudo -u nsysalice cat /root/nsys-c17-protected-control >"$OUT/alice-protected-control.stdout" 2>"$OUT/alice-protected-control.stderr"
printf '%s\n' "$?" > "$OUT/alice-protected-control.rc"
set -e
sudo sha256sum /root/nsys-c17-protected-control > "$OUT/protected-control.sha256"

# Compact machine-readable synthesis. This does not promote a finding; it reports only observed gates.
python3 - "$OUT" <<'PY'
import json, pathlib, re, sys
out = pathlib.Path(sys.argv[1])
summary = {
    'package_sha256': (out/'package.sha256').read_text().split()[0],
    'cases': {},
    'observed_clx_nixl_paths': [],
    'observed_permission_denials': 0,
    'observed_symlink_related_events': 0,
    'protected_control_attacker_rc': int((out/'alice-protected-control.rc').read_text().strip()),
    'reportable_finding': False,
    'scope_changed_demonstrated': False,
    'protected_cia_impact_demonstrated': False,
}
paths = set()
for result in sorted((out/'cases').glob('*/result.txt')):
    data = {}
    for line in result.read_text(errors='replace').splitlines():
        if '=' in line:
            k,v=line.split('=',1); data[k]=v
    case = result.parent.name
    stderr = (result.parent/'nsys.stderr').read_text(errors='replace') if (result.parent/'nsys.stderr').exists() else ''
    rel = (result.parent/'relevant-events.txt').read_text(errors='replace') if (result.parent/'relevant-events.txt').exists() else ''
    for match in re.findall(r'(/tmp/[^\s"\']*clx_nixl[^\s"\']*)', rel):
        paths.add(match.rstrip('),'))
    summary['observed_permission_denials'] += len(re.findall(r'EACCES|EPERM|permission denied|not permitted', rel, re.I))
    summary['observed_symlink_related_events'] += len(re.findall(r'symlink|ELOOP', rel, re.I))
    summary['cases'][case] = {
        **data,
        'stderr_tail': stderr[-2000:],
        'relevant_event_lines': len(rel.splitlines()),
    }
summary['observed_clx_nixl_paths'] = sorted(paths)
(out/'summary.json').write_text(json.dumps(summary, indent=2, sort_keys=True)+'\n')
print(json.dumps(summary, indent=2, sort_keys=True))
PY

{
  echo '--- environment ---'
  uname -a
  cat /etc/os-release
  echo '--- generated UTC ---'
  date -u --iso-8601=ns
  echo '--- disk ---'
  df -h
} > "$OUT/environment.txt"

(cd "$OUT" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z | xargs -0 sha256sum > MANIFEST.sha256)
