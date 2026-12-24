"""
ComfyUI model installer — everything in one run
------------------------------------------------
LTX-2.5 video, MiniMax H3 reference-to-video, and Qwen Image 2.1.
Run it with no arguments and it downloads the lot.

    python3 install_all.py              # download everything switched on below
    python3 install_all.py --list       # show the files and sizes, download nothing
    python3 install_all.py --comfy /path/to/ComfyUI

In a Jupyter cell, just paste the file and run it. No arguments needed.
To see sizes first without downloading, set NOTEBOOK_ARGS = ["--list"].

Skips files already there, resumes broken downloads, uses aria2c when it is
installed, and reads the real file sizes from Hugging Face before it starts
so the disk check means something.

Every path here came from the ComfyUI workflow templates, not from memory.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------------------
# WHAT TO INSTALL. Set one to False to skip that family.
# ---------------------------------------------------------------------------
ENABLE = {
    "ltx":      True,   # LTX-2.5 video: T2V / I2V / FLF2V
    "h3":       True,   # MiniMax H3: reference to video
    "qwen21":   True,   # Qwen Image 2.1: text-to-image and image edit
    "qwen2511": False,  # Qwen Image Edit 2511 + Lightning LoRA (~19 GB).
                        # Older edit model, 3 reference slots against 2.1's
                        # ten. Switch on only if you still use it.
    "ltx_dfr":  True,   # LTX-2.5 DFR extras: the keyframe-detailing IC-LoRA
                        # and the temporal upscaler. This is the three-pass
                        # workflow that holds faces together — see README.
                        # Needs "ltx" on as well.
    "relayvsr": False,  # RelayVSR x2 video upscaler, native in ComfyUI since
                        # 0.42 — no custom nodes. ~5.3 GB. Trained for the
                        # upscale step after H3, flicker suppression first.
    "ltx_dfr_bf16": False,  # The bf16 text encoders the DFR template names
                        # (~34 GB). You already have the same 12B encoder at
                        # int8 from "ltx"; point the CLIPLoader at that and
                        # leave this off unless you see a quality difference.
}

# COMFY_GROUPS overrides the dict above, so a rented machine can be told to
# fetch a subset without editing this file. Comma-separated group names, or
# "all" for everything switched on here.
#   COMFY_GROUPS=qwen21 python3 install_all.py     # ~40 GB, minutes not an hour
_groups = os.environ.get("COMFY_GROUPS", "").strip()
if _groups.lower() in ("none", "skip", "-"):
    print("COMFY_GROUPS=none: skipping model downloads entirely.")
    ENABLE = {k: False for k in ENABLE}
elif _groups and _groups.lower() != "all":
    picked = {g.strip() for g in _groups.split(",") if g.strip()}
    unknown = picked - set(ENABLE)
    if unknown:
        print(f"COMFY_GROUPS: no such group: {', '.join(sorted(unknown))}")
        print(f"Known groups: {', '.join(ENABLE)}")
        raise SystemExit(2)
    ENABLE = {k: (k in picked) for k in ENABLE}
    print(f"COMFY_GROUPS set: installing only {', '.join(sorted(picked))}")

HF = "https://huggingface.co/{repo}/resolve/main/{path}"

# (models subfolder, repo id, path inside the repo)
GROUPS = {
    "ltx": [
        ("diffusion_models", "Lightricks/LTX-2.5",
         "diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"),
        ("text_encoders", "Lightricks/LTX-2.5",
         "text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors"),
        ("vae", "Lightricks/LTX-2.5", "vae/ltx-2.5-video-vae-bf16.safetensors"),
        ("vae", "Lightricks/LTX-2.5", "vae/ltx-2.5-audio-vae-bf16.safetensors"),
        ("latent_upscale_models", "Lightricks/LTX-2.5",
         "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"),
    ],
    "ltx_dfr": [
        # The IC-LoRA that does the keyframe detailing. This IS DFR.
        ("loras", "Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler",
         "ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors"),
        # Stage 3 only (24 -> 48 fps). Leave the stage off for dark scenes:
        # it ghosts. The file is small, so pull it either way.
        ("latent_upscale_models", "Lightricks/LTX-2.5",
         "latent_upscale_models/ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors"),
    ],
    "relayvsr": [
        # x2, the one to use after H3. Swap x2 -> x4 in both names for 4x.
        ("diffusion_models", "Comfy-Org/RelayVSR",
         "diffusion_models/relayvsr_x2_lightx2v_int8_convrot.safetensors"),
        ("vae", "Comfy-Org/RelayVSR",
         "vae/relayvsr_flash_vae_x2_fp32.safetensors"),
    ],
    "ltx_dfr_bf16": [
        ("text_encoders", "Lightricks/LTX-2.5",
         "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors"),
        ("text_encoders", "Comfy-Org/gemma-4",
         "text_encoders/gemma4_e2b_it_bf16.safetensors"),
    ],
    "h3": [
        ("text_encoders", "Comfy-Org/MiniMax-H3",
         "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
        ("vae", "Comfy-Org/MiniMax-H3",
         "vae/minimax_h3_video_vae_int8_convrot.safetensors"),
        ("vae", "Comfy-Org/MiniMax-H3",
         "vae/minimax_h3_audio_vae_fp32.safetensors"),
        ("diffusion_models", "Comfy-Org/MiniMax-H3",
         "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
        # 4-step turbo LoRA. The template ships with it OFF — see the note at
        # the end of this script.
        ("loras", "Comfy-Org/MiniMax-H3",
         "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"),
    ],
    "qwen21": [
        # The plain (non-turbo) build, which is what the Pixaroma 3-image edit
        # workflow and the official non-turbo templates load.
        ("diffusion_models", "Comfy-Org/Qwen-Image-2.1",
         "diffusion_models/qwen_image_2.1_int8_convrot.safetensors"),
        ("text_encoders", "Comfy-Org/Qwen-Image-2.1",
         "text_encoders/qwen3vl_8b_int8_convrot.safetensors"),
        ("vae", "Comfy-Org/Qwen-Image-2.1",
         "vae/qwen_image_2.1_vae_bf16.safetensors"),
        # Prompt enhancers. Text-to-image loads pe_t2i, image edit loads
        # pe_i2i, each in a second CLIPLoader, whether or not you use the
        # enhancer. Both here so either template opens without a red node.
        ("text_encoders", "Comfy-Org/Qwen-Image-2.1",
         "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors"),
        ("text_encoders", "Comfy-Org/Qwen-Image-2.1",
         "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors"),
    ],
    "qwen2511": [
        ("diffusion_models", "Comfy-Org/Qwen-Image-Edit_ComfyUI",
         "split_files/diffusion_models/qwen_image_edit_2511_int8_convrot.safetensors"),
        ("text_encoders", "Comfy-Org/HunyuanVideo_1.5_repackaged",
         "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors"),
        ("vae", "Comfy-Org/Qwen-Image_ComfyUI",
         "split_files/vae/qwen_image_vae.safetensors"),
        ("loras", "lightx2v/Qwen-Image-Edit-2511-Lightning",
         "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"),
    ],
}

COMMON_COMFY_PATHS = [
    "/workspace/ComfyUI",
    "/opt/workspace-internal/ComfyUI",
    "/opt/ComfyUI",
    "/ComfyUI",
    os.path.expanduser("~/ComfyUI"),
    os.path.join(os.getcwd(), "ComfyUI"),
    os.getcwd(),
]

# Hugging Face token. These repos are public, so none is normally needed —
# the script tries without one and only asks if HF actually refuses.
# You can also paste one here, or set the HF_TOKEN environment variable.
HF_TOKEN = ""
TOKEN = HF_TOKEN.strip() or os.environ.get("HF_TOKEN", "").strip()

# Jupyter puts the kernel's own arguments in sys.argv, so argparse would exit
# with code 2. Leave this empty to install everything; ["--list"] to preview.
NOTEBOOK_ARGS = []


def files():
    """[(subfolder, filename, url)] for the enabled groups, no repeats."""
    out, seen = [], set()
    for name, on in ENABLE.items():
        if not on:
            continue
        for sub, repo, path in GROUPS[name]:
            fn = path.split("/")[-1]
            if fn in seen:
                continue
            seen.add(fn)
            out.append((sub, fn, HF.format(repo=repo, path=path)))
    return out


def ask_token(reason):
    global TOKEN
    print(f"\n{reason}")
    print("That repo is gated. Accept its licence on its Hugging Face page,")
    print("then paste an access token here (not echoed, not saved).")
    print("Press Enter alone to skip and let those files fail.")
    try:
        import getpass
        TOKEN = getpass.getpass("HF token: ").strip()
    except Exception:
        return ""
    return TOKEN


def find_comfy(explicit=None):
    if explicit:
        p = os.path.abspath(explicit)
        if not os.path.isdir(p):
            print(f"No such folder: {p}")
            return None
        if not os.path.isfile(os.path.join(p, "main.py")):
            print(f"Warning: {p} has no main.py, so it may not be ComfyUI.")
            print("Continuing anyway — the models will go in its models/ folder.")
        return p
    for p in COMMON_COMFY_PATHS:
        if os.path.isfile(os.path.join(p, "main.py")) and os.path.isdir(os.path.join(p, "models")):
            return p
    return None


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def free_gb(path):
    return shutil.disk_usage(path).free / (1024 ** 3)


def remote_size(url):
    """(bytes, status) — status is ok / auth / missing / error."""
    req = urllib.request.Request(url, method="HEAD",
                                 headers={"User-Agent": "comfy-installer/4.0"})
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return int(r.headers.get("X-Linked-Size")
                       or r.headers.get("Content-Length") or 0), "ok"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return 0, "auth"
        if e.code == 404:
            return 0, "missing"
        return 0, "error"
    except Exception:
        return 0, "error"


def size_all(fs):
    probed = [remote_size(u) for _, _, u in fs]
    if any(st == "auth" for _, st in probed) and not TOKEN:
        n = sum(1 for _, st in probed if st == "auth")
        if ask_token(f"{n} file(s) came back 401/403."):
            probed = [remote_size(u) for _, _, u in fs]
    return probed


def ensure_aria2():
    if shutil.which("aria2c"):
        return True
    if shutil.which("apt-get"):
        print("Installing aria2 for faster downloads...")
        prefix = [] if os.geteuid() == 0 else ["sudo"]
        subprocess.run(prefix + ["apt-get", "install", "-y", "-qq", "aria2"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return bool(shutil.which("aria2c"))


def download_aria2(url, folder, name):
    cmd = ["aria2c", "-x", "16", "-s", "16", "-k", "1M", "-c",
           "--console-log-level=warn", "--summary-interval=15",
           "--file-allocation=none", "-d", folder, "-o", name, url]
    if TOKEN:
        cmd[1:1] = ["--header", f"Authorization: Bearer {TOKEN}"]
    return subprocess.run(cmd).returncode == 0


def download_python(url, dest):
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(url, headers={"User-Agent": "comfy-installer/4.0"})
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    if have:
        req.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(req, timeout=60) as r:
        if have and r.status != 206:
            have = 0  # server ignored the resume, start over
        total = have + int(r.headers.get("Content-Length") or 0)
        done, last = have, 0.0
        with open(part, "ab" if have else "wb") as f:
            while True:
                chunk = r.read(8 * 1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if time.time() - last > 10:
                    pct = f"{done * 100 / total:.0f}%" if total else ""
                    print(f"   {human(done)} / {human(total)} {pct}", flush=True)
                    last = time.time()
    os.replace(part, dest)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--comfy", help="path to ComfyUI (found automatically if omitted)")
    ap.add_argument("--list", action="store_true",
                    help="show the files and sizes, download nothing")

    in_notebook = "ipykernel" in sys.modules
    args = ap.parse_args(NOTEBOOK_ARGS if in_notebook else None)

    on = [k for k, v in ENABLE.items() if v]
    if not on:
        print("Nothing enabled. Set at least one entry in ENABLE to True "
              "near the top of this file.")
        return 1

    fs = files()
    print("Installing:", " + ".join(on))
    print(f"{len(fs)} files")
    print("Asking Hugging Face for file sizes...\n")

    probed = size_all(fs)
    total = sum(s for s, _ in probed)
    note = {"auth": "  <- gated, needs a token",
            "missing": "  <- 404, path has moved",
            "error": "  <- unreachable"}
    for (sub, name, _), (size, st) in zip(fs, probed):
        print(f"  {(human(size) if size else '?'):>10}  {sub}/{name}{note.get(st, '')}")

    bad = [f"{s}/{n}" for (s, n, _), (_, st) in zip(fs, probed) if st == "missing"]
    if bad:
        print("\n  404 — these paths have moved:")
        for b in bad:
            print("   ", b)
    print(f"\n  Total: {human(total)}\n")

    if args.list:
        return 0

    comfy = find_comfy(args.comfy)
    if not comfy:
        print("Could not find ComfyUI. Run again with its path, e.g.:")
        print("   python3 install_all.py --comfy /workspace/ComfyUI")
        print("   (in a notebook: NOTEBOOK_ARGS = ['--comfy', '/workspace/ComfyUI'])")
        return 1
    print(f"ComfyUI found at: {comfy}")

    # Disk check first. Running out halfway is the usual way this goes wrong.
    need = total / (1024 ** 3) + 10
    free = free_gb(comfy)
    print(f"Free disk: {free:.1f} GB")
    if total and free < need:
        print(f"\nNot enough space. You need about {need:.0f} GB free "
              f"(the models plus room for outputs), and you have {free:.1f} GB.")
        print("Switch a family off in ENABLE at the top, delete old models,")
        print("or rent an instance with a bigger disk.")
        return 1
    if not total:
        print("Could not read sizes, so the disk check was skipped.")

    use_aria = ensure_aria2()
    print("Downloader:", "aria2c (fast)" if use_aria else "Python (slower)", "\n")

    failed = []
    for i, (sub, name, url) in enumerate(fs, 1):
        folder = os.path.join(comfy, "models", sub)
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, name)
        tag = f"[{i}/{len(fs)}] {sub}/{name}"

        if os.path.exists(dest) and not os.path.exists(dest + ".aria2") \
                and os.path.getsize(dest) > 1024 * 1024:
            print(f"{tag}\n   already there ({human(os.path.getsize(dest))}), skipping\n")
            continue

        print(f"{tag}\n   downloading...")
        ok = False
        for attempt in range(1, 4):
            try:
                ok = download_aria2(url, folder, name) if use_aria else download_python(url, dest)
            except Exception as e:
                print(f"   error [{type(e).__name__}]: {e}")
                ok = False
            if ok:
                break
            print(f"   retrying ({attempt}/3)...")
            time.sleep(5)

        if ok and os.path.exists(dest):
            print(f"   done ({human(os.path.getsize(dest))})\n")
        else:
            print("   FAILED\n")
            failed.append(tag)

    print("=" * 62)
    if failed:
        print("Some downloads failed:")
        for f in failed:
            print("  -", f)
        print("\nRun the script again to resume where it stopped.")
        return 1

    print("Installed:", " + ".join(on))
    print("Press 'r' in ComfyUI (or refresh the page) to pick up the new files.")
    print("\nIn the Templates panel, avoid anything with API in its name —")
    print("those run on the vendor's servers and charge per generation.")

    if ENABLE["h3"]:
        print("\n--- H3: BEFORE YOU RENDER ---")
        print("The template ships with the turbo LoRA OFF and runs 20 steps.")
        print("Set all three of these to True for 4 steps:")
        print("   Boolean (Enable Lightning LoRA)")
        print("   If/Else Switch (model)")
        print("   If/Else Switch (Steps)")
        print("The boolean alone is not enough — the switches select the model")
        print("and the step count separately.")
        print("Resolution Selector also ships at 0.4 megapixels, a preview")
        print("setting. Raise it to about 0.9 for delivery.")

    if ENABLE["qwen21"]:
        print("\n--- Qwen Image 2.1 ---")
        print("Needs ComfyUI 0.37.0 or newer. If 'Text Encode Qwen Image 2.1'")
        print("shows red, update ComfyUI.")
        print("Turn refine_prompt OFF — it rewrites your prompt before the")
        print("model sees it.")
        print("Licence: Qwen Research, non-commercial use only.")

    return 0


if __name__ == "__main__":
    status = main() or 0
    # In a notebook sys.exit() raises SystemExit and prints a traceback box,
    # which hides the message above it. Only set an exit code in a terminal.
    if status and "ipykernel" not in sys.modules:
        sys.exit(status)
