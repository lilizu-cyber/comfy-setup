# comfy-setup

Everything a fresh Vast.ai box needs to become a working ComfyUI: the
models, and 36 workflows already configured for them.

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

**`ltx/`** (4) — vertical 720 x 1280, 5 s, 24 fps, prompt enhancer off.
Includes `ltx2.5_dfr_i2v.json`, the three-pass workflow — use it for
anything with a face in it.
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

## Upscaling videos, nothing else

    python vast_agent.py rent <offer> --preset upscale

No ComfyUI models at all. It installs two custom node packs and sets the
disk to 60 GB:

- **ComfyUI-SeedVR2_VideoUpscaler** (numz) — does the upscaling
- **ComfyUI-VideoHelperSuite** (Kosinkadink) — loads and saves the video
  with its audio

SeedVR2 downloads its own model on the first run, so that run is slower
than the ones after it. Start with the **3B** model. A 24 GB card is
enough — an RTX 4090 or 3090.

The node graph: **Load Video -> SeedVR2 Video Upscaler -> Video Combine**,
with the audio line from Load Video straight to Video Combine. The upscaler
also needs its two loader nodes, one for the DiT model and one for the VAE.
SeedVR2 ships an example workflow; open that as a starting point.

Other node packs, without the preset:

    python vast_agent.py rent <offer> --models none --nodes upscale
    python vast_agent.py rent <offer> --nodes https://github.com/you/your-nodes.git

`--nodes` takes set names or git URLs, and installs each pack's
`requirements.txt` into ComfyUI's own venv.

## Installing only some models

The full set is ~150 GB and takes 25-40 minutes. To get working sooner,
rent with a subset:

    python vast_agent.py rent <offer> --models qwen     # ~40 GB, 5 GB short of nothing
    python vast_agent.py rent <offer> --models qwen,h3
    python vast_agent.py rent <offer> --models dfr      # ltx + the DFR extras

Names: `qwen`, `ltx`, `h3`, `dfr`, or the exact group names from
`install_all.py` (`qwen21`, `qwen2511`, `ltx_dfr`, `ltx_dfr_bf16`).
Omit `--models` for everything.

Workflows for models you skipped still copy over; they just show red nodes
until the models are there. To add a group later, on the machine:

    COMFY_GROUPS=ltx,ltx_dfr python3 /workspace/setup/install_all.py

It resumes, so nothing already downloaded is fetched twice.

## Opening ComfyUI

    python vast_agent.py open

Then **https://cloud.vast.ai/instances/** -> the instance -> **Open**. That
is the Instance Portal, and it is the only way in: it serves ComfyUI, holds
the access token, shows the provisioning logs and has a terminal.

ComfyUI is up within about a minute of renting, long before the models
finish, because the portal starts first. Models appear in the dropdowns as
they land; the provisioning script restarts ComfyUI at the end so it
rescans.

Do not start ComfyUI by hand and do not tunnel to port 8080. Going round
the portal is what made image uploads time out.

## What rent sends

    python vast_agent.py rent <offer> --models qwen

The request is a copy of Vast's own ComfyUI template, value for value:
eight published ports, the full `PORTAL_CONFIG`, `COMFYUI_ARGS` (ComfyUI
listens on **18188** and Caddy proxies it to 8188), `OPEN_BUTTON_PORT=1111`,
Jupyter and `runtype: jupyter_direct`, which gives Jupyter and direct ssh.

Two values in it are the whole reason earlier attempts failed:

- **`onstart: "entrypoint.sh"`** — runs the image's own entrypoint, so
  Supervisor starts and with it ComfyUI and the Instance Portal. Without it
  the ssh/jupyter runtype replaces the entrypoint and nothing starts at all.
- **`OPEN_BUTTON_PORT=1111`** — the supervisor scripts refuse to start any
  service without it.

The only addition is `PROVISIONING_SCRIPT`, pointing at this repo's
`provision.sh`, which Vast runs after Supervisor — so ComfyUI is serving
within about a minute while the models download behind it.

`--template <hash>` rents from a Vast template instead, if you ever want to;
`templates` finds the hash.
## How the setup actually runs

Vast's base images boot in this order: environment setup, workspace sync,
TLS, **Supervisor**, then `PROVISIONING_SCRIPT`. So `rent` passes
`PROVISIONING_SCRIPT` pointing at this repo's `provision.sh`, and the
services are already running when it starts.

Two things are required and were the cause of a long evening:

- **`OPEN_BUTTON_PORT=1111`** — the image's supervisor scripts refuse to
  start any service without it. Nothing listens, and Open does nothing.
- **No `runtype`.** The `ssh` runtype replaces the image's entrypoint, so
  Supervisor never runs and neither ComfyUI nor the portal ever start. No
  runtype means the entrypoint is kept. There is no runtype that keeps the
  entrypoint *and* gives ssh — the portal's terminal replaces ssh.

The old `onstart` approach could not work for that reason, however many
times its script was fixed.
## The HF token is required

The LTX-2.5 and DFR files are gated by Lightricks. Without a token the
installer gets 401/403 on them, and in `onstart` there is no terminal to
prompt on, so it fails and the machine sits idle costing money. H3 and
Qwen come from open repos and download fine, which is why a failure looks
partial.

Get one at https://huggingface.co/settings/tokens (Read is enough), then,
logged in, accept the licence at https://huggingface.co/Lightricks/LTX-2.5
— a token without the licence accepted still fails.

Set it before renting, and `rent` passes it to the machine:

    $env:HF_TOKEN = "hf_..."        # PowerShell
    export HF_TOKEN=hf_...          # bash

`rent` warns and asks for confirmation if it is missing.

## SSH, for reading the setup log

The machine sets itself up without SSH, but reading `/workspace/setup.log`
needs it. Once:

    ssh-keygen -t ed25519          # Enter three times
    python vast_agent.py add-key

Vast applies an account key to instances you already have, so this works on
a machine that is already running. Only the public half is ever sent.

No key and don't want one? Open the instance in the Vast console and run
`tail -40 /workspace/setup.log` in its terminal.

## The image, and why CUDA matters

`vast_agent.py` rents `vastai/comfy:v0.48.0-cuda-13.2-py312` — Vast's own
ComfyUI image, CUDA 13.2. There is no `latest` tag for it, so it is pinned;
newer tags: https://hub.docker.com/r/vastai/comfy/tags

Keep the version at **0.37.0 or above**: Qwen Image 2.1 needs 0.37, LTX-2.5
needs 0.32.

A CUDA 13.x image will not start on a host whose driver is 12.x — the two
families are separate. So `search` only lists machines with
`cuda_max_good >= 13.2`. Older hosts are filtered out, which thins the list
noticeably; that is the filter doing its job, not a bug. Rent one without it
and the instance boots to `exited` and you have paid for nothing.

To use a different image once:

    python vast_agent.py rent <offer> --image vastai/comfy:v0.48.0-cuda-12.9-py312

## Which machine to rent

Priorities, in order: **fast and cheap, with 90 GB+ of system RAM**. VRAM
matters less than system RAM, because a 24 GB card with plenty of RAM
offloads into fast memory instead of choking — the Malaysia machine
(153585, 1x 4090 24 GB, 105 GB RAM, $0.43/hr) ran everything well and is
still the benchmark. It is looked up every search and listed first when
it's free.

Download cost is usually small, so it's a tiebreak, not a deciding factor.
Storage is counted too, since it is billed on the whole disk whether the
GPU is busy or not.

    python vast_agent.py search --hours 8      # match your real session
    python vast_agent.py search --dfr          # 48 GB only, nothing offloads

`--hours` changes which machine wins: a cheap hourly rate only beats cheap
bandwidth on a long session.

Use `--dfr` when you want nothing to offload at all — DFR is three passes,
so offloading costs three times. Otherwise the default list, which includes
24 GB cards, is the better value.

## Face drift, and what fixes it

LTX-2.5 does not hold a person's identity reliably through a clip. Only a
character LoRA fixes that properly, and LTX-2.3 ID-LoRAs don't carry over —
an IC-LoRA only works with the model version it was trained on.

What helps, in order of effect:

1. **Use DFR** (`ltx2.5_dfr_i2v.json`). Three passes: half-size at 8 steps,
   then spatial x2 with the detailing IC-LoRA at 3 steps, then an optional
   temporal x2. The detailing pass is what keeps faces together.
2. **Start image decides most of it.** Face at least a quarter of the frame
   height for a close-up. Generate it at or above output size in the same
   9:16 aspect (768 x 1376 -> video 704 x 1280). No crop, no stretch. One
   even light source.
3. **Generate 4-5 s, use the middle 2-3 s.** The start is stiff and the end
   drifts. If the face goes at the end, cut earlier or cut away and return.
4. **Prompt for it**: one paragraph under 200 words, describe what happens
   *next*, simple plausible motion, gentle camera. Add "her face stays
   steady, only small natural head movements" when the face is the subject.
   Emotion through physical cues, not labels.
5. **Use `ltx-2.5-video-vae-bf16`, never the conv VAE** — the conv build is
   lighter but softer on faces and text. The installer pulls the right one.
6. **Tiled decode off** unless you run out of memory; it costs fine detail.

For **face close-ups with speech, use H3 with face references instead.**
LTX is for wide shots, action, product, environment and transitions.

DFR stage 3 (temporal) ghosts on dark or low-contrast scenes — leave it off
there, and off generally while testing.

**VRAM**: DFR wants about 48 GB to run comfortably (A6000, L40S, RTX 6000
Ada). On 24 GB it offloads and crawls, the way H3 did.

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
