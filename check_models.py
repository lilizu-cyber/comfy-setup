"""
Which models does a ComfyUI workflow need, and do I have them?
---------------------------------------------------------------
Reads the loader nodes in one or more workflow .json files, checks each
model against what is actually on disk under ComfyUI/models, and prints
what is missing with a download URL when the workflow names one.

    python3 check_models.py workflow.json
    python3 check_models.py ./workflows/            # a whole folder
    python3 check_models.py *.json --comfy /workspace/ComfyUI

In a Jupyter cell, paste the file and set NOTEBOOK_ARGS below, e.g.
    NOTEBOOK_ARGS = ["/workspace/workflows"]

Note on false alarms: a workflow can carry a loader for an optional
branch (LTX's prompt enhancer, for instance). ComfyUI lists it as
missing even when that branch never runs, and so does this. A missing
file only matters if the part of the graph that loads it executes.
"""

import argparse
import json
import os
import re
import sys

LOADER_HINTS = ("Loader", "LoraLoader", "UNETLoader", "CLIPLoader", "VAELoader")
MODEL_EXT = (".safetensors", ".gguf", ".onnx", ".pth", ".ckpt", ".bin")

COMMON_COMFY_PATHS = [
    "/workspace/ComfyUI",
    "/opt/workspace-internal/ComfyUI",
    "/opt/ComfyUI",
    "/ComfyUI",
    os.path.expanduser("~/ComfyUI"),
    os.path.join(os.getcwd(), "ComfyUI"),
    os.getcwd(),
]

# When this file is pasted into a Jupyter cell, sys.argv belongs to the kernel
# (-f /root/.../kernel-xxxx.json), not to you. Set the arguments here instead.
NOTEBOOK_ARGS = []


def find_comfy(explicit=None):
    if explicit:
        p = os.path.abspath(explicit)
        return p if os.path.isdir(p) else None
    for p in COMMON_COMFY_PATHS:
        if os.path.isdir(os.path.join(p, "models")):
            return p
    return None


def on_disk(comfy):
    """Every model file under ComfyUI/models -> its folder, by bare filename."""
    found = {}
    root = os.path.join(comfy, "models")
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            if n.endswith(MODEL_EXT):
                found.setdefault(n, os.path.relpath(dirpath, root))
    return found


def needed(path):
    """{filename: {loader node types}} from a workflow's loader nodes."""
    with open(path) as f:
        doc = json.load(f)
    out = {}

    def walk(nodes):
        for nd in nodes or []:
            t = nd.get("type", "")
            if not any(h in t for h in LOADER_HINTS):
                continue
            for w in (nd.get("widgets_values") or []):
                if isinstance(w, str) and w.endswith(MODEL_EXT):
                    out.setdefault(w, set()).add(t)

    walk(doc.get("nodes"))
    for sg in (doc.get("definitions", {}) or {}).get("subgraphs", []):
        walk(sg.get("nodes"))
    return out


def urls(path):
    """{filename: url} scraped from the workflow's own note nodes."""
    with open(path) as f:
        blob = f.read()
    found = {}
    for u in set(re.findall(r"https://huggingface\.co/[^\"\\ )]+", blob)):
        if u.endswith(MODEL_EXT):
            found[u.split("/")[-1]] = u
    return found


def collect(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            out += [os.path.join(p, n) for n in sorted(os.listdir(p))
                    if n.endswith(".json")]
        elif p.endswith(".json"):
            out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("workflows", nargs="*", help=".json files or a folder of them")
    ap.add_argument("--comfy", help="path to ComfyUI (found automatically if omitted)")

    in_notebook = "ipykernel" in sys.modules
    args = ap.parse_args(NOTEBOOK_ARGS if in_notebook else None)

    files = collect(args.workflows)
    if not files:
        print("Give me a workflow .json or a folder of them, e.g.")
        print("   python3 check_models.py ./workflows/")
        if in_notebook:
            print('   (in a notebook: NOTEBOOK_ARGS = ["/workspace/workflows"])')
        return 1

    comfy = find_comfy(args.comfy)
    if not comfy:
        print("Could not find ComfyUI. Pass it with --comfy /path/to/ComfyUI")
        return 1

    have = on_disk(comfy)
    print(f"ComfyUI: {comfy}")
    print(f"{len(have)} model files on disk, {len(files)} workflow(s) to check\n")

    all_missing = {}
    for wf in files:
        try:
            want = needed(wf)
        except Exception as e:
            print(f"[skip] {os.path.basename(wf)} — {type(e).__name__}: {e}\n")
            continue

        links = urls(wf)
        missing = {n: t for n, t in want.items() if n not in have}
        mark = "OK " if not missing else "!! "
        print(f"[{mark}] {os.path.basename(wf)} — needs {len(want)}, "
              f"missing {len(missing)}")

        for n in sorted(missing):
            print(f"        MISSING  {n}")
            print(f"                 loaded by {', '.join(sorted(missing[n]))}")
            if n in links:
                print(f"                 {links[n]}")
            all_missing.setdefault(n, links.get(n, ""))
        print()

    print("=" * 66)
    if not all_missing:
        print("Nothing missing. Every workflow has all its models.")
        return 0

    print(f"{len(all_missing)} distinct file(s) missing across all workflows:\n")
    for n, u in sorted(all_missing.items()):
        print(f"  {n}")
        if u:
            print(f"    {u}")
    print("\nRemember: a loader on a branch that never runs (a prompt enhancer,")
    print("say) shows up here but does not stop the workflow.")
    return 0


if __name__ == "__main__":
    status = main() or 0
    if status and "ipykernel" not in sys.modules:
        sys.exit(status)
