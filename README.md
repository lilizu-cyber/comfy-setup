# comfy-setup

Everything a fresh Vast.ai box needs to become a working ComfyUI: the
models, and 35 workflows already configured for them.

`vast_agent.py` in this repo finds a GPU on Vast.ai, rents it on your
say-so, and the machine then clones this repo and sets itself up. It all
works by hand too.

## The agent

Runs on your own machine, not the rented one.

```bash
export VAST_API_KEY=...            # from https://cloud.vast.ai/manage-keys/
python3 vast_agent.py search       # machines worth renting, cheapest first
python3 vast_agent.py rent 1483920 # asks before spending anything
python3 vast_agent.py status       # what's running and what it's cost
python3 vast_agent.py destroy 8765 # stop paying
```

`SETUP_REPO` is already set to this repo. `RULES` near the top sets what
counts as worth renting: RTX 5090, under $0.90/hr, 48 GB+ RAM, 500 Mbps+,
200 GB+ disk, reliability 0.98+. Nothing rents without you typing yes.

## Install the models

```bash
python3 install_all.py          # everything switched on in ENABLE
python3 install_all.py --list   # sizes first, downloads nothing
```

An `ENABLE` dict at the top switches families on and off. Sizes are read
from Hugging Face at run time, so `--list` is the only reliable way to know
what a fresh box needs before committing the disk. About 105 GB with the
defaults, roughly 20 minutes on a fast host.

| Family | Covers |
|---|---|
| `ltx` | LTX-2.5 video: T2V, I2V, FLF2V |
| `h3` | MiniMax H3 reference-to-video + 4-step turbo LoRA |
| `qwen21` | Qwen Image 2.1: text-to-image and image edit |
| `qwen2511` | Qwen Image Edit 2511 (off by default, superseded by 2.1) |

## Workflows

Copied to `ComfyUI/user/default/workflows/`, where the Workflows panel
finds them. The ltx / h3 / qwen folders show as groups.

**`ltx/`** (3) — vertical 720 x 1280, 5 s, 24 fps, prompt enhancer off.
**`h3/`** (5) — reference-to-video: the ComfyUI template plus Pixaroma's
two- and three-image versions, each with a vertical variant.
**`qwen/`** (27) — text-to-image, one-image edit, multi-image edit,
inpaint, outpaint, background removal, character sheets, pose transfer,
consistency LoRA, transparent PNG.

### Changes from the originals

- **LTX, all three**: `prompt_enhance_model` repointed from
  `gemma4_e2b_it_int8_convrot` (not installed, 4.84 GB) to
  `gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot`, which is. The dropdown
  only needs a valid filename to validate, and with `prompt_enhance` off
  nothing reads it. Changed in two places per file: the visible dropdown and
  the `CLIPLoader` inside the subgraph.
- **LTX t2v**: `ResolutionSelector` bypassed. It was wired into the
  subgraph's width and height, which made those fields dead.
- **H3 template**: Lightning LoRA on, 704 x 1280, selector bypassed.
- **H3 Pixaroma pair**: `VAELoader` repointed from
  `minimax_h3_video_vae_fp16` to `minimax_h3_video_vae_int8_convrot` — same
  VAE, different precision, and int8 is what the installer pulls.
- **H3 vertical variants**: 768 x 1344.
- **Qwen**: unchanged.

## The multiple-of-64 rule (H3 only)

H3's VAE divides by 32 and the model patchifies in 2 x 2 blocks, so the
latent must be even — meaning **pixel dimensions must divide by 64**.

Get it wrong and the render dies in `patchify_video`:

```
RuntimeError: shape '[1, 128, 1, 1, 13, 2, 7, 2]' is invalid for input of size 51840
```

480 x 864 gives a latent of 27 x 15, both odd. **720 x 1280 also fails** —
720 / 64 = 11.25. Safe vertical sizes: 576 x 1024, 640 x 1152, 704 x 1280,
768 x 1344.

Don't drive H3 from the `ResolutionSelector`: it snaps to 32, not 64.
LTX is unaffected and renders 720 x 1280 fine.

## Before you render

**H3** ships with its turbo LoRA off and 20 steps selected. The workflows
here already set all three — `Boolean (Enable Lightning LoRA)`, `If/Else
Switch (model)`, `If/Else Switch (Steps)` — but if you load a stock template
you have to. The boolean alone loads the LoRA and still runs 20 steps.

**Qwen 2.1** needs ComfyUI 0.37.0+. Output follows `image_1`: its size and
aspect decide the result. `resolution` is a total pixel budget, not a width.
Turn `refine_prompt` off. Licence is Qwen Research, **non-commercial only**.

**Pixaroma workflows** (the 27 Qwen ones and the H3 pair) need the
ComfyUI-Pixaroma custom nodes from ComfyUI Manager. Their demo input images
are not in this repo, so `LoadImage` nodes will point at filenames that
don't exist until you load your own.

## Measured render times

RTX 4090, 8 Dec 2026:

| | Time |
|---|---|
| Qwen 2.1 still, 1 MP | 30-40 s |
| LTX-2.5 clip, 720 x 1280 | 40-58 s |
| H3 r2v, 124 frames at 704 x 1280 | 352 s |

H3 is about 6x slower per clip than LTX even with the turbo LoRA. Use it
where you need the reference, not as a general-purpose generator.

## Checking it

```bash
python3 check_models.py workflows/ --comfy /workspace/ComfyUI
```

Lists every model each workflow's loader nodes want and flags what's
missing. A loader on a branch that never runs shows as missing even though
nothing breaks.
