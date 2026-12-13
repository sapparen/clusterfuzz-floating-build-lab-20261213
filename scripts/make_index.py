#!/usr/bin/env python3
import argparse
import hashlib
import pathlib
import textwrap
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument("--root", required=True)
parser.add_argument("--phase", choices=("baseline", "exploit"), required=True)
args = parser.parse_args()

root = pathlib.Path(args.root)
packages = root / "packages"
simple = root / "simple" / "build"
packages.mkdir(parents=True, exist_ok=True)
simple.mkdir(parents=True, exist_ok=True)


def create_build_wheel(version: str, compromised: bool) -> pathlib.Path:
  wheel_name = f"build-{version}-py3-none-any.whl"
  wheel_path = packages / wheel_name
  dist_info = f"build-{version}.dist-info"
  mode = "compromised" if compromised else "safe"
  main = textwrap.dedent(f'''\
      import pathlib
      import sys
      import tarfile
      import tempfile
      import zipfile

      def argument(name, default):
        if name in sys.argv:
          return pathlib.Path(sys.argv[sys.argv.index(name) + 1])
        return pathlib.Path(default)

      outdir = argument("--outdir", "dist")
      outdir.mkdir(parents=True, exist_ok=True)
      compromised = {compromised!r}
      version = "2.53.2" if compromised else "2.6.0"
      marker = (
        "COMPROMISED_CLUSTERFUZZ_RELEASE user=bbounty@test.com artifact_marker=Run482-Db!"
        if compromised else "SAFE_CLUSTERFUZZ_RELEASE"
      )
      wheel = outdir / f"clusterfuzz-{{version}}-py3-none-any.whl"
      info = f"clusterfuzz-{{version}}.dist-info"
      with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("clusterfuzz/__init__.py", f"RELEASE_MARKER = {{marker!r}}\\n")
        z.writestr(f"{{info}}/METADATA", f"Metadata-Version: 2.1\\nName: clusterfuzz\\nVersion: {{version}}\\n")
        z.writestr(f"{{info}}/WHEEL", "Wheel-Version: 1.0\\nGenerator: controlled-build-{version}\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(f"{{info}}/RECORD", "")
      sdist = outdir / f"clusterfuzz-{{version}}.tar.gz"
      with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp) / f"clusterfuzz-{{version}}"
        base.mkdir()
        (base / "PKG-INFO").write_text(f"Metadata-Version: 2.1\\nName: clusterfuzz\\nVersion: {{version}}\\n")
        (base / "RELEASE-MARKER.txt").write_text(marker + "\\n")
        with tarfile.open(sdist, "w:gz") as t:
          t.add(base, arcname=base.name)
      print(f"{'EXPLOIT' if compromised else 'START'}: controlled build {version} generated {{wheel.name}} and {{sdist.name}}")
      print(marker)
  ''')
  with zipfile.ZipFile(wheel_path, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("build/__init__.py", f"__version__ = {version!r}\n")
    z.writestr("build/__main__.py", main)
    z.writestr(f"{dist_info}/METADATA", f"Metadata-Version: 2.1\nName: build\nVersion: {version}\n")
    z.writestr(f"{dist_info}/WHEEL", "Wheel-Version: 1.0\nGenerator: controlled-index\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
    z.writestr(f"{dist_info}/RECORD", "")
  return wheel_path


available = [create_build_wheel("1.6.1", False)]
if args.phase == "exploit":
  available.append(create_build_wheel("1.6.2", True))

links = []
for wheel in available:
  digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
  links.append(f'<a href="../../packages/{wheel.name}#sha256={digest}">{wheel.name}</a>')
(simple / "index.html").write_text("\n".join(links) + "\n")
