# -*- coding: utf-8 -*-
"""
Упаковывает claude.exe для ненадёжной флешки:
4 МБ куски -> zlib -> две копии (a, b) + manifest.json с SHA-256 каждого куска.
Использование: python pack_claude.py <claude.exe> <папка pack>
"""
import hashlib
import json
import os
import shutil
import sys
import zlib

CHUNK = 4 * 1024 * 1024


def make_blocks(exe, block=1024 * 1024):
    """ClaudeScreenAgent.exe.blocks: SHA-256 каждого 1 МБ блока, для самокопирования с флешки."""
    blocks, whole = [], hashlib.sha256()
    with open(exe, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            whole.update(b)
            blocks.append(hashlib.sha256(b).hexdigest())
    m = {"size": os.path.getsize(exe), "sha256": whole.hexdigest(), "block": block, "blocks": blocks}
    m["check"] = hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()
    with open(exe + ".blocks", "w", encoding="utf-8") as o:
        json.dump(m, o)
    print(f"Blocks file: {len(blocks)} blocks")


def make_app_pack(exe, out, block=1024 * 1024):
    """app\\a, app\\b: ClaudeScreenAgent.exe in 1 MB raw chunks + manifest (for launch.ps1)."""
    for c in ("a", "b"):
        d = os.path.join(out, c)
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
    chunks, whole, i = [], hashlib.sha256(), 0
    with open(exe, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            whole.update(b)
            name = f"{i:04d}.bin"
            for c in ("a", "b"):
                with open(os.path.join(out, c, name), "wb") as o:
                    o.write(b)
            chunks.append({"name": name, "sha": hashlib.sha256(b).hexdigest()})
            i += 1
    man = json.dumps({"size": os.path.getsize(exe), "sha256": whole.hexdigest(), "chunks": chunks}).encode()
    for c in ("a", "b"):
        with open(os.path.join(out, c, "manifest.json"), "wb") as o:
            o.write(man)
        with open(os.path.join(out, c, "manifest.sha256"), "w") as o:
            o.write(hashlib.sha256(man).hexdigest())
    print(f"App pack: {len(chunks)} chunks x2")


def main():
    if sys.argv[1] == "--app":
        make_app_pack(sys.argv[2], sys.argv[3])
        return
    if sys.argv[1] == "--blocks":
        make_blocks(sys.argv[2])
        return
    src, out = sys.argv[1], sys.argv[2]
    if os.path.isdir(out):
        shutil.rmtree(out)
    for c in ("a", "b"):
        os.makedirs(os.path.join(out, c))
    chunks, whole, i = [], hashlib.sha256(), 0
    with open(src, "rb") as f:
        while True:
            raw = f.read(CHUNK)
            if not raw:
                break
            whole.update(raw)
            comp = zlib.compress(raw, 6)
            name = f"{i:04d}.z"
            for c in ("a", "b"):
                with open(os.path.join(out, c, name), "wb") as o:
                    o.write(comp)
            chunks.append({"name": name, "sha": hashlib.sha256(comp).hexdigest(), "raw": len(raw)})
            i += 1
    manifest = json.dumps({"size": os.path.getsize(src), "sha256": whole.hexdigest(),
                           "chunks": chunks}, indent=1).encode("utf-8")
    msha = hashlib.sha256(manifest).hexdigest()
    for c in ("a", "b"):
        with open(os.path.join(out, c, "manifest.json"), "wb") as o:
            o.write(manifest)
        with open(os.path.join(out, c, "manifest.sha256"), "w") as o:
            o.write(msha)
    total = sum(os.path.getsize(os.path.join(out, "a", ch["name"])) for ch in chunks)
    print(f"Packed {len(chunks)} chunks, {total // 1048576} MB per copy (x2). sha256={whole.hexdigest()}")


if __name__ == "__main__":
    main()
