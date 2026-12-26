#!/usr/bin/env python3
import argparse
import hashlib
import json
import re
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{1,16}$")
PNG_HEADER = b"\x89PNG\r\n\x1a\n"
MAX_SKIN_BYTES = 512 * 1024  # 512 KB


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def friendly_mod_name(filename: str) -> str:
    stem = filename[:-4] if filename.lower().endswith(".jar") else filename
    stem = re.split(r"[-_](?:neoforge|mc|1\.21|v?\d)", stem, maxsplit=1, flags=re.IGNORECASE)[0]
    return stem.replace("-", " ").replace("_", " ").strip().title() or filename


def build_pack(source_dir: Path, www_dir: Path, guard_config_paths: list[Path]):
    req_src = source_dir / "required"
    opt_src = source_dir / "optional"
    ovr_src = source_dir / "overrides"
    meta_file = source_dir / "optional_mods.json"

    req_src.mkdir(parents=True, exist_ok=True)
    opt_src.mkdir(parents=True, exist_ok=True)
    ovr_src.mkdir(parents=True, exist_ok=True)

    optional_meta = {}
    if meta_file.exists():
        optional_meta = json.loads(meta_file.read_text(encoding="utf-8"))

    files_out = www_dir / "files"
    if files_out.exists():
        shutil.rmtree(files_out)
    files_out.mkdir(parents=True, exist_ok=True)
    (www_dir / "skins").mkdir(parents=True, exist_ok=True)

    required_mods = []
    optional_mods = []
    overrides = []
    required_hashes = []
    optional_hashes = []

    # 1. Required mods
    for jar in sorted(req_src.glob("*.jar")):
        digest = sha256_file(jar)
        rel_url = f"files/required/{jar.name}"
        dest = www_dir / rel_url
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(jar, dest)

        required_hashes.append(digest)
        required_mods.append({
            "fileName": jar.name,
            "sha256": digest,
            "size": jar.stat().st_size,
            "url": rel_url
        })

    # 2. Optional client-side mods
    for jar in sorted(opt_src.glob("*.jar")):
        digest = sha256_file(jar)
        rel_url = f"files/optional/{jar.name}"
        dest = www_dir / rel_url
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(jar, dest)

        meta = optional_meta.get(jar.name, {})
        optional_hashes.append(digest)
        optional_mods.append({
            "fileName": jar.name,
            "displayName": meta.get("name", friendly_mod_name(jar.name)),
            "description": meta.get("description", "Optional client-side mod."),
            "defaultEnabled": bool(meta.get("defaultEnabled", True)),
            "sha256": digest,
            "size": jar.stat().st_size,
            "url": rel_url
        })

    # 3. Config / Resource overrides
    for item in sorted(ovr_src.rglob("*")):
        if not item.is_file() or item.name == ".gitkeep":
            continue
        rel_instance_path = item.relative_to(ovr_src).as_posix()
        rel_url = f"files/overrides/{rel_instance_path}"
        dest = www_dir / rel_url
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)

        overrides.append({
            "targetPath": rel_instance_path,
            "sha256": sha256_file(item),
            "size": item.stat().st_size,
            "url": rel_url
        })

    manifest = {
        "packName": "Romchic Story Pack",
        "minecraftVersion": "1.21.1",
        "neoForgeVersion": "21.1.266",
        "requiredMods": required_mods,
        "optionalMods": optional_mods,
        "overrides": overrides
    }
    (www_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    guard_snippet = {
        "strictModCheck": True,
        "requiredModHashes": sorted(required_hashes),
        "optionalClientModHashes": sorted(optional_hashes)
    }
    (www_dir / "guard_hashes.json").write_text(json.dumps(guard_snippet, indent=2), encoding="utf-8")

    for guard_config_path in guard_config_paths:
        cfg = {}
        if guard_config_path.exists():
            cfg = json.loads(guard_config_path.read_text(encoding="utf-8"))
        cfg["requiredModHashes"] = sorted(required_hashes)
        cfg["optionalClientModHashes"] = sorted(optional_hashes)
        guard_config_path.parent.mkdir(parents=True, exist_ok=True)
        guard_config_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        print(f"[PackBuilder] Updated RomchicGuard config -> {guard_config_path}")

    print(f"[PackBuilder] Built manifest.json ({len(required_mods)} required, {len(optional_mods)} optional, {len(overrides)} overrides)")


def make_handler(www_dir: Path):
    www_root = www_dir.resolve()
    skins_root = (www_dir / "skins").resolve()

    class LanPackHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[HTTP] {self.address_string()} - {fmt % args}")

        def _send_json(self, status: int, payload: dict):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _resolve_skin_path(self, raw_path: str) -> Path | None:
            if not raw_path.startswith("/skins/") or not raw_path.endswith(".png"):
                return None
            username = raw_path[len("/skins/"):-len(".png")]
            if not USERNAME_RE.match(username):
                return None
            return (skins_root / f"{username.lower()}.png").resolve()

        def do_GET(self):
            parsed = urlparse(self.path)
            rel = unquote(parsed.path).lstrip("/")
            if not rel:
                rel = "manifest.json"

            if parsed.path.startswith("/skins/"):
                skin_path = self._resolve_skin_path(parsed.path)
                if skin_path is None or not skin_path.is_file():
                    self.send_error(404, "Skin not found")
                    return
                target = skin_path
            else:
                target = (www_root / rel).resolve()
                if www_root not in target.parents and target != www_root:
                    self.send_error(403, "Forbidden")
                    return
                if not target.is_file():
                    self.send_error(404, "Not found")
                    return

            ctype = "application/octet-stream"
            if target.suffix == ".json":
                ctype = "application/json; charset=utf-8"
            elif target.suffix == ".png":
                ctype = "image/png"

            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_PUT(self):
            parsed = urlparse(self.path)
            skin_path = self._resolve_skin_path(parsed.path)
            if skin_path is None:
                self._send_json(400, {"error": "Invalid skin path. Use /skins/<MinecraftUsername>.png"})
                return

            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_SKIN_BYTES:
                self._send_json(413, {"error": "Skin file must be between 1 byte and 512 KB."})
                return

            body = self.rfile.read(length)
            if not body.startswith(PNG_HEADER):
                self._send_json(400, {"error": "Uploaded file is not a valid PNG image."})
                return

            skin_path.parent.mkdir(parents=True, exist_ok=True)
            skin_path.write_bytes(body)
            self._send_json(200, {"ok": True, "url": parsed.path.lower()})

        def do_DELETE(self):
            parsed = urlparse(self.path)
            skin_path = self._resolve_skin_path(parsed.path)
            if skin_path is None:
                self._send_json(400, {"error": "Invalid skin path."})
                return
            if skin_path.exists():
                skin_path.unlink()
            self._send_json(200, {"ok": True})

    return LanPackHandler


def main():
    parser = argparse.ArgumentParser(description="Romchic LAN Modpack Builder & Skin Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind IP (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port (default: 8080)")
    parser.add_argument("--source", type=Path, default=Path("pack_source"), help="Source modpack folder")
    parser.add_argument("--www", type=Path, default=Path("www"), help="Served HTTP root folder")
    parser.add_argument(
        "--guard-config",
        type=Path,
        action="append",
        default=[],
        help="Path to server's config/romchicguard/server.json (can be passed multiple times)"
    )
    parser.add_argument("--build-only", action="store_true", help="Rebuild manifest & hashes without starting HTTP server")
    args = parser.parse_args()

    build_pack(args.source, args.www, args.guard_config)
    if args.build_only:
        return

    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.www))
    print(f"[LAN Server] Serving modpack & skins on http://{args.host}:{args.port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[LAN Server] Stopped.")


if __name__ == "__main__":
    main()
