"""Who signed an APK and what it is (review v17 B1): the SHA-256 of the signing certificate (apksigner), the package
and its version (aapt2). The hash of the file says "this file"; the certificate says "from us" — an update installs
over the previous version only with the same signer.

The approved signer is kept apart from the update directory of the server: $STOWMESH_APK_SIGNER or
~/.stowmesh/apk_signer.sha256 (one line, the SHA-256 of the certificate, hex). First release with a new key:
    python -m tools.apk_identity app/build/app/outputs/flutter-apk/app-release.apk
prints it — check it and write it there.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

PACKAGE = "org.stowmesh.scanner"
SIGNER_FILE = Path.home() / ".stowmesh" / "apk_signer.sha256"
_CERT = re.compile(r"Signer #1 certificate SHA-256 digest:\s*([0-9a-fA-F]{64})")
_BADGING = re.compile(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'")


def build_tool(name):
    """Newest Android build-tools with [name] (apksigner, aapt2)."""
    homes = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk"), str(Path.home() / "Android" / "Sdk")]
    exe = {"apksigner": "apksigner.bat", "aapt2": "aapt2.exe"}[name] if os.name == "nt" else name
    for home in filter(None, homes):
        tools = sorted(Path(home, "build-tools").glob(f"*/{exe}"),
                       key=lambda p: [int(x) if x.isdigit() else 0 for x in p.parent.name.split(".")])
        if tools:
            return str(tools[-1])
    raise FileNotFoundError(f"Android build-tools with {name} not found (ANDROID_HOME)")


def parse_signer(apksigner_out):
    """SHA-256 of the certificate of the only signer; None when not verified or signed by more than one."""
    found = _CERT.findall(apksigner_out)
    if "Verifies" not in apksigner_out or len(found) != 1 or "Signer #2" in apksigner_out:
        return None
    return found[0].lower()


def parse_badging(aapt_out):
    """(package, versionCode, versionName) from `aapt2 dump badging`."""
    m = _BADGING.search(aapt_out)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else None


def identity(apk):
    """{signer_sha256, package, version_code, version_name} of the APK."""
    signer = subprocess.run([build_tool("apksigner"), "verify", "--verbose", "--print-certs", str(apk)],
                            capture_output=True, text=True)
    badging = subprocess.run([build_tool("aapt2"), "dump", "badging", str(apk)], capture_output=True, text=True)
    package, code, name = parse_badging(badging.stdout) or (None, None, None)
    return {"signer_sha256": parse_signer(signer.stdout) if signer.returncode == 0 else None,
            "package": package, "version_code": code, "version_name": name}


def approved_signer():
    value = os.environ.get("STOWMESH_APK_SIGNER") or (SIGNER_FILE.read_text(encoding="utf-8")
                                                       if SIGNER_FILE.is_file() else "")
    value = value.strip().replace(":", "").lower()
    return value or None


def problems(ident, approved, version=None):
    """What stops the APK from going to a device; empty = it may. [version] = pubspec version (0.2.0+37)."""
    out = []
    if not approved:
        out.append(f"no approved signer ($STOWMESH_APK_SIGNER or {SIGNER_FILE})")
    if not ident.get("signer_sha256"):
        out.append("apksigner did not verify a single signer")
    elif approved and ident["signer_sha256"] != approved:
        out.append(f"signed by {ident['signer_sha256']}, approved is {approved} (a debug or foreign key?)")
    if ident.get("package") != PACKAGE:
        out.append(f"package {ident.get('package')}, expected {PACKAGE}")
    if version and f"{ident.get('version_name')}+{ident.get('version_code')}" != version:
        out.append(f"version {ident.get('version_name')}+{ident.get('version_code')}, pubspec.yaml says {version}")
    return out


def pubspec_version(app_dir):
    return next(line.split(":", 1)[1].strip() for line in (Path(app_dir) / "pubspec.yaml").read_text(
        encoding="utf-8").splitlines() if line.startswith("version:"))


if __name__ == "__main__":
    print(identity(sys.argv[1]))
