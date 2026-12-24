"""
Vast.ai agent — find a GPU, rent it, and have it set itself up
----------------------------------------------------------------
    python3 vast_agent.py search            # what's available right now
    python3 vast_agent.py rent 12345678     # rent that offer (asks first)
    python3 vast_agent.py status            # your instances + what they cost
    python3 vast_agent.py setup-log 87654   # how the setup is going
    python3 vast_agent.py destroy 87654     # stop paying for it

Renting costs real money, so `rent` always shows the price and waits for you
to type yes. Nothing here rents on its own.

The trick is Vast's PROVISIONING_SCRIPT: a script the image fetches and
runs after its own services are up, so ComfyUI serves while models download.
The machine sets itself up, which means no
machine boots. The instance clones SETUP_REPO, runs the installer and copies
the workflows into ComfyUI by itself. No SSH, no waiting around.

BEFORE FIRST USE — two things:

 1. Your API key, from https://cloud.vast.ai/manage-keys/ , as an env var.
    Linux or Mac:
        export VAST_API_KEY=your-key-here
    Windows PowerShell, permanent (then open a NEW window, setx does not
    touch the window you run it in):
        setx VAST_API_KEY "your-key-here"
    Never paste it into a chat or commit it.

 2. SETUP_REPO below: a git repo holding install_all.py and a workflows/
    folder of .json files. Must be public: the instance clones it.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://console.vast.ai/api"
# Vast versions per path, not per API. Offers, renting and destroying are
# still v0; listing instances moved to v1 in 2026 and v0 now answers 410.
KEY = os.environ.get("VAST_API_KEY", "").strip()

# The ssh key to put in every printed command. Set VAST_SSH_KEY to override;
# otherwise the first of these that exists wins. Without this the commands
# come out missing -i and ssh refuses, which is a silly thing to debug twice.
SSH_KEY_NAMES = ["vast_ai_ssh_key", "id_ed25519", "id_rsa"]

def ssh_key_path():
    env = os.environ.get("VAST_SSH_KEY", "").strip()
    if env:
        return env
    d = os.path.join(os.path.expanduser("~"), ".ssh")
    for n in SSH_KEY_NAMES:
        if os.path.exists(os.path.join(d, n)):
            return os.path.join(d, n)
    return os.path.join(d, SSH_KEY_NAMES[0])      # best guess, for the hint




def access_lines(i, indent=""):
    """How to reach this machine.

    Everything goes through the Instance Portal: it serves ComfyUI, holds the
    access token, shows the provisioning logs and has a terminal. Do not start
    ComfyUI by hand and do not tunnel past the portal — that is what made
    image uploads time out.
    """
    out = [indent + "Open it:  https://cloud.vast.ai/instances/"
                    f"  ->  instance {i['id']}  ->  Open",
           indent + "          the portal page lists ComfyUI, Jupyter, the "
                    "logs and a terminal"]
    host, port = i.get("ssh_host"), i.get("ssh_port")
    if host:
        out.append(indent + f'Shell:    ssh -i {ssh_key_path()} -p {port} '
                            f'root@{host}')
    # An instance rented before the ports were published has no portal at all,
    # so the console falls back to an ssh command. Say so rather than letting
    # the Open button look broken.
    ports = i.get("ports") or {}
    if ports and not any(str(k).startswith(("1111", "8188")) for k in ports):
        out.append(indent + "")
        out.append(indent + "NOTE: this instance has no portal (rented on the "
                            "old code). Destroy it and")
        out.append(indent + "      rent again — the Open button cannot work "
                            "on it.")
    return out

# A git repo with install_all.py at the top and a workflows/ folder of .json.
SETUP_REPO = "https://github.com/lilizu-cyber/comfy-setup.git"
# The same repo's provision.sh, as plain text. Vast fetches this at boot and
# runs it after Supervisor, so ComfyUI is already up while models download.
PROVISION_URL = ("https://raw.githubusercontent.com/lilizu-cyber/"
                 "comfy-setup/main/provision.sh")

# Where ComfyUI looks for saved workflows, so they appear in the Workflows panel.
WORKFLOW_DIR = "/workspace/ComfyUI/user/default/workflows"

# What counts as a machine worth renting.
# The cards to accept. 4090 first: the 24 GB 4090 with plenty of system RAM
# is the best value machine in practice — the Malaysia box (machine 153585,
# 105 GB RAM, $0.43/hr) ran everything well, offloading to fast RAM rather
# than choking. Speed and price first, download cost second.
# For a DFR or H3 session where you want nothing to offload at all, use
# --dfr, which requires a real 48 GB card.
GPUS = ["RTX 4090", "RTX A6000", "L40S", "RTX 5090", "RTX 6000 Ada"]

# The machine you rented and liked. Always looked up and listed first.
FAVOURITE_MACHINE = 153585

RULES = {
    "gpu_name":     GPUS,
    "max_dph":      0.90,    # dollars per hour, all in
    "min_vram_gb":  23,      # 24 GB is fine with enough system RAM
    "min_ram_gb":   90,      # system RAM. This is the one that matters on a
                             # 24 GB card: it is what it offloads into.
    "min_disk_gb":  200,     # the models alone are ~150 GB
    "min_down_mbps": 500,
    "min_reliability": 0.98,
}

# What --dfr tightens to: a factory 48 GB card, nothing offloading.
DFR_VRAM_GB = 40

# Vast's own ComfyUI image, CUDA 13.2, pinned. Newest tags are here:
#   https://hub.docker.com/r/vastai/comfy/tags
# There is no "latest" or "-auto" tag for this image, so it has to be pinned;
# bump it when you want a newer ComfyUI. The version IS the ComfyUI version,
# so keep it at 0.37.0 or above: Qwen Image 2.1 needs that, LTX-2.5 needs 0.32.
IMAGE = "vastai/comfy:v0.48.0-cuda-13.2-py312"

# A CUDA 13.x image will not start on a host with a 12.x driver — the two
# families are separate, and forward compatibility only covers datacenter
# cards. So the machine's own max CUDA has to be at least this, or the
# instance boots to "exited" and you have paid for nothing.
MIN_CUDA = 13.2


def api(path, method="GET", body=None, ver="v0", soft=False):
    if not KEY:
        if os.name == "nt":
            sys.exit(
                "No VAST_API_KEY set.\n\n"
                "In PowerShell, for this window:\n"
                '    $env:VAST_API_KEY = "your-key-here"\n\n'
                "To make it permanent (then open a NEW window):\n"
                '    setx VAST_API_KEY "your-key-here"\n\n'
                "Your key: https://cloud.vast.ai/manage-keys/"
            )
        sys.exit(
            "No VAST_API_KEY set.\n\n"
            "    export VAST_API_KEY=your-key-here\n\n"
            "Your key: https://cloud.vast.ai/manage-keys/"
        )
    req = urllib.request.Request(
        f"{API}/{ver}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {KEY}",
                 "Content-Type": "application/json",
                 "User-Agent": "vast-agent/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:400]
        if soft:
            return {"_status": e.code, "_detail": detail}
        sys.exit(f"Vast API {e.code} on {method} /{ver}{path}\n{detail}")


def list_instances():
    """Every instance you have. v1, paged 25 at a time.

    Paging matters even for a short list: a half-read page looks like
    "no instances", and an instance you cannot see is one you keep paying
    for. So follow next_token to the end, and say so if we run out of pages.
    """
    out, token = [], None
    for _ in range(40):
        path = "/instances/"
        if token:
            path += "?after_token=" + urllib.parse.quote(token)
        r = api(path, ver="v1")
        out.extend(r.get("instances") or [])
        token = r.get("next_token")
        if not token:
            return out
    print("Warning: stopped after 40 pages; there may be more instances.")
    return out



# Friendly names for install groups, so "--models qwen" works.
# Custom node sets, by short name.
NODE_SETS = {
    # Video upscaling: SeedVR2 does the upscale, VideoHelperSuite loads and
    # saves the video with its audio. SeedVR2 fetches its own model on first
    # run, so no model download is needed here — hence --models none.
    "upscale": [
        "https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler.git",
        "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git",
    ],
}

# Ready-made combinations: what to install, and what not to.
PRESETS = {
    # 24 GB card, ~60 GB disk, start with the 3B model. No ComfyUI models at
    # all: the two node packs and nothing else.
    "upscale": {"nodes": "upscale", "models": "none", "disk": 60},
}

GROUP_ALIAS = {
    "qwen": "qwen21",
    "ltx": "ltx",
    "h3": "h3",
    "dfr": "ltx,ltx_dfr",
    "relayvsr": "relayvsr",
    "upscale-models": "relayvsr",
    "all": "all",
    "none": "none",
}

def cmd_search(args):
    gpus = args.gpu or RULES["gpu_name"]
    max_dph = args.max_price or RULES["max_dph"]
    # A named card is the user's call: don't also hold it to the 48 GB floor.
    vram = RULES["min_vram_gb"]
    if args.dfr:
        vram = DFR_VRAM_GB
    elif args.gpu:
        vram = 0          # a named card is your call
    q = {
        "rentable": {"eq": True},
        "rented": {"eq": False},
        "verified": {"eq": True},
        "num_gpus": {"eq": 1},
        "gpu_name": {"in": gpus},
        "gpu_ram": {"gte": vram * 1024},                     # API is in MB
        "dph_total": {"lte": max_dph},
        "cpu_ram": {"gte": RULES["min_ram_gb"] * 1024},      # API is in MB
        "disk_space": {"gte": RULES["min_disk_gb"]},
        "inet_down": {"gte": RULES["min_down_mbps"]},
        "cuda_max_good": {"gte": MIN_CUDA},   # must run the CUDA 13.2 image
        "reliability2": {"gte": RULES["min_reliability"]},
        "type": "on-demand",
        "order": [["dph_total", "asc"]],
        "limit": args.limit,
    }
    offers = api("/bundles/", "POST", q).get("offers", [])

    # Your favourite machine, whatever the filters say. It is a 24 GB 4090
    # with ~105 GB RAM and cheap bandwidth, and it is listed first when free.
    fav = api("/bundles/", "POST", {
        "machine_id": {"eq": FAVOURITE_MACHINE},
        "rentable": {"eq": True}, "rented": {"eq": False},
        "num_gpus": {"eq": 1}, "type": "on-demand",
        "order": [["dph_total", "asc"]], "limit": 5,
    }).get("offers", [])
    fav_ids = {o["id"] for o in fav}
    if fav:
        offers = fav + [o for o in offers if o["id"] not in fav_ids]

    if not offers:
        print(f"Nothing matching: {'/'.join(gpus)} under "
              f"${max_dph}/hr with {RULES['min_ram_gb']}GB RAM, "
              f"{RULES['min_disk_gb']}GB disk, {RULES['min_down_mbps']}Mbps, "
              f"CUDA {MIN_CUDA}+.")
        print("Loosen a rule in RULES, or wait — supply moves hourly.")
        print(f"CUDA {MIN_CUDA} is the strictest rule here: a lot of older "
              "hosts fail it.")
        return 0

    # Download cost is easy to miss and adds up: the model set is ~150 GB,
    # so $0.01/GB is $1.50 every time a fresh box pulls them. Show it in
    # dollars for this install next to the hourly rate.
    PULL_GB = 150

    def dl_cost(o):
        return (o.get("inet_down_cost") or 0) * PULL_GB

    print(f"{'offer id':>10}  {'$/hr':>6}  {'GPU':<12} {'VRAM':>5}  "
          f"{'RAM':>5}  {'disk':>6}  {'down':>6}  {'pull$':>6}  "
          f"{'stor':>5}  {'cuda':>5}  {'rel':>5}  where")
    for o in offers:
        print(f"{o['id']:>10}  {o['dph_total']:>6.3f}  "
              f"{o.get('gpu_name', '?'):<12} "
              f"{o.get('gpu_ram', 0)/1024:>4.0f}G  "
              f"{o.get('cpu_ram', 0)/1024:>4.0f}G  "
              f"{o.get('disk_space', 0):>5.0f}G  "
              f"{o.get('inet_down', 0):>5.0f}M  "
              f"{dl_cost(o):>6.2f}  "
              f"{o.get('storage_cost') or 0:>5.2f}  "
              f"{o.get('cuda_max_good') or 0:>5.1f}  "
              f"{o.get('reliability2', 0):>5.3f}  "
              f"{o.get('geolocation', '?')}"
              f"{'  <- your favourite' if o['id'] in fav_ids else ''}")
    print(f"\npull$ = what the ~{PULL_GB} GB of models costs to download here.")
    print("stor  = storage, $/GB/month. Both are on top of the hourly rate.")

    hrs = args.hours
    # Storage is billed per GB per month on the disk you rent, running or not.
    # Leaving it out of the comparison was wrong: over 8 hours it was a full
    # euro on one machine and 25 cents on another.
    def stor_cost(o):
        return (o.get("storage_cost") or 0) * args.disk / 730.0 * hrs

    def all_in(o):
        return o["dph_total"] * hrs + dl_cost(o) + stor_cost(o)

    best = offers[0]
    print(f"\nCheapest hourly: {best['id']} at ${best['dph_total']:.3f}/hr "
          f"— ${best['dph_total']*hrs:.2f} for {hrs}h, "
          f"plus ${dl_cost(best):.2f} to pull the models.")

    # Cheapest all-in for one session, which is not always the cheapest hourly.
    cheap_dl = min(offers, key=dl_cost)
    if cheap_dl["id"] != best["id"]:
        print(f"Cheapest download: {cheap_dl['id']} at "
              f"${cheap_dl.get('inet_down_cost') or 0:.4f}/GB "
              f"= ${dl_cost(cheap_dl):.2f} to pull, "
              f"${cheap_dl['dph_total']:.3f}/hr.")
    allin = min(offers, key=all_in)
    print(f"\nBest for a {hrs:g}h session all in: {allin['id']} at "
          f"${all_in(allin):.2f} "
          f"(${allin['dph_total']*hrs:.2f} gpu + ${dl_cost(allin):.2f} pull "
          f"+ ${stor_cost(allin):.2f} storage on {args.disk} GB).")
    print(f"Rent it:  python3 vast_agent.py rent {allin['id']}")
    print(f"\nRunning longer or shorter changes the winner: "
          f"search --hours 8")
    if not args.dfr:
        print("24 GB cards are included, since system RAM matters more than "
              "VRAM when it offloads.")
        print("For a session where nothing should offload at all: search --dfr")
    return 0


def cmd_rent(args):
    if not SETUP_REPO:
        sys.exit("SETUP_REPO is empty — set it at the top of this file first,\n"
                 "or the machine will boot with nothing on it.")

    preset = PRESETS.get(args.preset or "", {})
    if preset:
        # Explicit flags still win over the preset.
        if not args.models:
            args.models = preset["models"]
        if not args.nodes:
            args.nodes = preset["nodes"]
        if args.disk == 250:                     # untouched default
            args.disk = preset["disk"]

    groups = ",".join(GROUP_ALIAS.get(g.strip(), g.strip())
                      for g in (args.models or "").split(",") if g.strip())

    nodes = []
    for n in (args.nodes or "").split(","):
        n = n.strip()
        if not n:
            continue
        if n in NODE_SETS:
            nodes += NODE_SETS[n]
        elif n.startswith("http"):
            nodes.append(n)
        else:
            sys.exit(f"Unknown node set {n!r}. "
                     f"Known: {', '.join(NODE_SETS)}, or a git URL.")
    tok = os.environ.get("HF_TOKEN", "").strip()

    print(f"Offer {args.offer_id}")
    print(f"  image      {args.image}")
    print(f"  disk       {args.disk} GB")
    print(f"  setup repo {SETUP_REPO}")
    print(f"  models     {groups if groups != 'none' else 'none'}"
          if groups else "  models     everything in install_all.py")
    if nodes:
        print(f"  nodes      {len(nodes)}")
        for n in nodes:
            print(f"             {n.rsplit('/', 1)[-1][:-4]}")

    needs_token = groups != "none" and ((not groups) or any(
        g.startswith("ltx") for g in groups.split(",")))
    if needs_token and not os.environ.get("HF_TOKEN", "").strip():
        print("\n  !! No HF_TOKEN set. The LTX-2.5 and DFR files are gated by")
        print("     Lightricks, so they WILL fail and the box will sit idle.")
        print("     Token: https://huggingface.co/settings/tokens (Read is enough),")
        print("     then accept the licence at huggingface.co/Lightricks/LTX-2.5")
        print('     PowerShell:  $env:HF_TOKEN = "hf_..."')
        if input("\n     Rent anyway? Type yes: ").strip().lower() != "yes":
            print("Nothing rented.")
            return 0
    print("\nThis charges your Vast.ai account from the moment it starts.")
    if input("Type yes to rent: ").strip().lower() != "yes":
        print("Nothing rented.")
        return 0

    # Publishing the ports is what gives the console an Open button instead of
    # an ssh command. Port mappings go in env as keys like "-p 8080:8080" with
    # the value "1"; plain variables are ordinary key/value pairs.
    # 1111 is the instance portal, the reverse proxy that serves ComfyUI and
    # mints an access token, which is also what handles image uploads properly.
    # This is Vast's own ComfyUI template, as its CLI command spells it out,
    # not a reconstruction. Every value here comes from that template.
    #
    # Two things matter most and were what broke every earlier attempt:
    #   onstart "entrypoint.sh" runs the image's own entrypoint, so Supervisor
    #     starts and with it ComfyUI and the Instance Portal. Without it the
    #     ssh runtype replaces the entrypoint and nothing starts at all.
    #   OPEN_BUTTON_PORT=1111, without which the supervisor scripts refuse to
    #     start any service.
    # ComfyUI itself listens on 18188 and is proxied to 8188 by Caddy; the
    # portal on 11111 is proxied to 1111, which is what Open opens.
    PORTAL = ("localhost:1111:11111:/:Instance Portal"
              "|localhost:8188:18188:/:ComfyUI"
              "|localhost:8288:18288:/docs:API Wrapper"
              "|localhost:8080:18080:/:Jupyter"
              "|localhost:8080:8080:/terminals/1:Jupyter Terminal"
              "|localhost:8384:18384:/:Syncthing")
    env = {
        "-p 1111:1111": "1",      # Instance Portal, what Open opens
        "-p 8188:8188": "1",      # ComfyUI, proxied from 18188
        "-p 8288:8288": "1",      # API wrapper
        "-p 8080:8080": "1",      # Jupyter and its terminal
        "-p 8384:8384": "1",      # Syncthing
        "-p 10100:10100": "1",
        "-p 10200:10200": "1",
        "-p 72299:72299": "1",
        "COMFYUI_ARGS": ("--disable-auto-launch --disable-xformers "
                         "--port 18188 --enable-cors-header"),
        "COMFYUI_API_BASE": "http://localhost:18188",
        "PORTAL_CONFIG": PORTAL,
        "OPEN_BUTTON_PORT": "1111",
        "OPEN_BUTTON_TOKEN": "1",
        "JUPYTER_DIR": "/",
        "DATA_DIRECTORY": "/workspace/",
        # Ours: the models and workflows, run after Supervisor is up.
        "PROVISIONING_SCRIPT": PROVISION_URL,
    }
    if tok:
        env["HF_TOKEN"] = tok
    if groups:
        env["COMFY_GROUPS"] = groups
    if nodes:
        env["COMFY_NODES"] = ",".join(nodes)

    body = {
        "client_id": "me",
        "image": args.image,
        "disk": args.disk,
        "label": args.label,
        "env": env,
        # --jupyter --ssh --direct in the CLI. Gives Jupyter and direct ssh,
        # so there is still a way in if the portal misbehaves.
        "runtype": "jupyter_direct",
        "onstart": "entrypoint.sh",
    }
    if args.template:
        # An explicit template replaces all of the above.
        body = {"client_id": "me", "disk": args.disk, "label": args.label,
                "template_hash_id": args.template, "env": {
                    "PROVISIONING_SCRIPT": PROVISION_URL,
                    **({"HF_TOKEN": tok} if tok else {}),
                    **({"COMFY_GROUPS": groups} if groups else {}),
                }}
    res = api(f"/asks/{args.offer_id}/", "PUT", body)
    if not res.get("success"):
        sys.exit(f"Rent failed: {res}")

    iid = res.get("new_contract")
    print(f"\nRented. Instance {iid}.")
    if groups == "none" and nodes:
        print("It is installing the node packs and copying workflows.")
        print("No models: SeedVR2 fetches its own on the first run, which is")
        print("why that run takes longer than the ones after it.")
    else:
        print("It is now installing models and copying workflows by itself.")
    print(f"\n  python3 vast_agent.py open {iid}          <- how to open it")
    if groups and groups not in ("all", "none"):
        print("\nTo add the rest later, on the machine:")
        print("  COMFY_GROUPS=ltx,ltx_dfr python3 /workspace/setup/install_all.py")
    print(f"  python3 vast_agent.py status")
    print(f"  python3 vast_agent.py setup-log {iid}")
    print(f"  python3 vast_agent.py destroy {iid}        <- when you're done")
    return 0


def cmd_status(args):
    insts = list_instances()
    if not insts:
        print("No instances. Nothing is costing you anything.")
        return 0
    for i in insts:
        st = i.get("actual_status", "?")
        dph = i.get("dph_total", 0)
        hrs = (i.get("duration") or 0) / 3600
        flag = ""
        if st in ("exited", "unknown", "offline"):
            flag = "  <- will never start, destroy it"
        print(f"{i['id']}  {st:<10} ${dph:.3f}/hr  up {hrs:.1f}h  "
              f"≈ ${dph*hrs:.2f} so far{flag}")
        if st == "running":
            for ln in access_lines(i, "    "):
                print(ln)
            print()
    return 0


def cmd_setup_log(args):
    i = next((x for x in list_instances()
              if x.get("id") == args.instance_id), None)
    if i is None:
        print(f"No instance {args.instance_id}. Destroyed, or a wrong id?")
        print("Your instances:  python3 vast_agent.py status")
        return 1
    print(f"status: {i.get('actual_status')}")
    print("\nProvisioning output is in the Instance Portal:")
    print("  https://cloud.vast.ai/instances/  ->  Open  ->  Logs")
    print("\nOr on the machine, if you have ssh:")
    print("  tail -40 /var/log/portal/provisioning.log")
    print("  tail -40 /var/log/provisioning.log")
    print("\nSetup is finished when /workspace/SETUP_DONE exists.")
    print("ComfyUI is up long before that: the portal starts first, and")
    print("models appear in the dropdowns as they land.")
    return 0


def find_comfy_template(verbose=True):
    """Vast's own ComfyUI template hash, looked up fresh.

    Returns None if it can't be found, and says why. Its config — ports,
    Instance Portal, COMFYUI_ARGS — is the thing that makes the Open button
    work, and reproducing it by hand is guesswork.
    """
    # Template search needs select_filters: a URL-encoded JSON object as a
    # query string. A bare GET answers 400. There is no free-text search, so
    # filter on the image and narrow the rest here.
    temps, tried = [], []
    for flt in ({"image": {"eq": "vastai/comfy"}},
                {"recommended": {"eq": True}},
                {"count_created": {"gte": 0}}):      # effectively "everything"
        qs = urllib.parse.urlencode(
            {"select_filters": json.dumps(flt)})
        r = api(f"/template/?{qs}", "GET", soft=True)
        tried.append((flt, r.get("_status")))
        if r.get("_status"):
            continue
        temps = r.get("templates") or r.get("results") or []
        if temps:
            break
    if not temps:
        if verbose:
            for flt, st in tried:
                print(f"  (template search {flt} -> "
                      f"{st or 'no templates'})")
        return None

    def tag_of(t):
        return f"{t.get('image', '')}:{t.get('tag', '')}"

    # Vast's own ComfyUI image, not someone else's template built on it.
    own = [t for t in temps
           if str(t.get("image", "")).startswith("vastai/comfy")]
    if not own:
        own = [t for t in temps if "comfy" in str(t.get("name", "")).lower()]
    if not own:
        if verbose:
            print(f"  (no ComfyUI template among {len(temps)} results)")
        return None

    # CUDA 13 or newer, and nothing else. search only lists machines with
    # cuda_max_good >= 13.2, and a 12.x image will not start on a 13.x driver:
    # the two families are separate. A cuda-12 template would boot to exited
    # and still bill.
    cuda13 = [t for t in own if re.search(r"cuda-1[3-9]", tag_of(t))]
    if not cuda13:
        if verbose:
            if not any(t.get("tag") for t in own):
                print("  (the search did not return image tags, so the CUDA")
                print("   version cannot be checked here. Pass --template)")
            else:
                print("  (no CUDA 13+ ComfyUI template found; these exist:)")
                for t in own[:6]:
                    print(f"     {tag_of(t)}")
        return None

    # Newest CUDA first, then newest ComfyUI version.
    def version_key(t):
        tag = tag_of(t)
        cuda = re.search(r"cuda-(\d+)\.(\d+)", tag)
        ver = re.search(r"v(\d+)\.(\d+)\.(\d+)", tag)
        return (
            tuple(-int(x) for x in cuda.groups()) if cuda else (0, 0),
            tuple(-int(x) for x in ver.groups()) if ver else (0, 0, 0),
        )

    cuda13.sort(key=version_key)
    t = cuda13[0]
    if verbose:
        print(f"  template   {t.get('name')}  ({t.get('hash_id')})")
        print(f"             {tag_of(t)}")
    return t.get("hash_id")


def cmd_templates(args):
    """Find Vast's own ComfyUI template and print its hash_id.

    The hash is derived from the template's contents and changes whenever the
    template is edited, so it is looked up rather than stored here.
    """
    q = args.query
    hits = []
    for flt in ({"image": {"eq": f"vastai/{q}"}},
                {"recommended": {"eq": True}},
                {"count_created": {"gte": 0}}):
        qs = urllib.parse.urlencode({"select_filters": json.dumps(flt)})
        r = api(f"/template/?{qs}", "GET", soft=True)
        if r.get("_status"):
            print(f"  search {flt} -> {r['_status']}")
            continue
        temps = r.get("templates") or r.get("results") or []
        hits = [t for t in temps
                if q.lower() in str(t.get("name", "")).lower()
                or q.lower() in str(t.get("image", "")).lower()] or temps
        if hits:
            break
    if not hits:
        print("\nNo templates came back. Get the hash from the console:")
        print("  https://cloud.vast.ai/templates/ — open the ComfyUI template")
        print("  (image vastai/comfy, cuda-13) and copy the 32-character hash")
        print("  out of its URL.")
        return 1
    for t in hits[:12]:
        tag = f"{t.get('image', '?')}:{t.get('tag', '')}"
        print(f"{t.get('hash_id', '?')}  {t.get('name', '?')}")
        print(f"    {tag}")
    print("\nRent with it:")
    print(f"  python3 vast_agent.py rent <offer> "
          f"--template {hits[0].get('hash_id')} --models qwen")
    return 0


def cmd_add_key(args):
    """Put your public key on the Vast account.

    Vast adds an account key to every instance you already have, so this
    works on a machine that is already running — no need to re-rent.
    """
    path = args.key or os.path.join(
        os.path.expanduser("~"), ".ssh", "id_ed25519.pub")
    if not os.path.exists(path):
        print(f"No public key at {path}")
        print("\nMake one (press Enter three times):")
        print("    ssh-keygen -t ed25519")
        return 1
    with open(path) as f:
        pub = f.read().strip()
    if not pub.startswith(("ssh-", "ecdsa-")):
        print(f"{path} does not look like a public key.")
        print("Point at the .pub file, not the private key.")
        return 1
    # Only ever the public half: the private key never leaves the machine.
    r = api("/ssh/", "POST", {"ssh_key": pub})
    if not r.get("success", True):
        print(f"Vast refused the key: {r}")
        return 1
    print(f"Added {pub.split()[-1] if len(pub.split()) > 2 else 'key'} "
          "to your Vast account.")
    print("It is applied to your running instances too, so ssh should work")
    print("within a minute. Check:  python3 vast_agent.py status")
    return 0


def cmd_open(args):
    """Print how to reach an instance."""
    insts = list_instances()
    if args.instance_id:
        insts = [x for x in insts if x.get("id") == args.instance_id]
    else:
        insts = [x for x in insts if x.get("actual_status") == "running"]
    if not insts:
        print("Nothing running. python3 vast_agent.py status")
        return 1
    for i in insts:
        print(f"Instance {i['id']}  ({i.get('actual_status')})")
        for ln in access_lines(i, "  "):
            print(ln)
        print()
    if not os.path.exists(ssh_key_path()):
        print(f"Note: no key at {ssh_key_path()}")
        print("      ssh-keygen -t ed25519   then   vast_agent.py add-key")
        print("      Or set VAST_SSH_KEY to where yours is.")
    return 0


def cmd_destroy(args):
    if input(f"Destroy instance {args.instance_id}? Type yes: ").strip().lower() != "yes":
        print("Left running.")
        return 0
    r = api(f"/instances/{args.instance_id}/", "DELETE", soft=True)
    if r.get("_status") == 410:        # v0 delete retired too, one day
        r = api(f"/instances/{args.instance_id}/", "DELETE", ver="v1")
    elif r.get("_status"):
        sys.exit(f"Destroy failed, still billing: {r['_status']}\n{r['_detail']}")
    print("Destroyed. Billing stopped.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="list machines worth renting")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--gpu", action="append", metavar="NAME",
                   help='only this card, repeatable. e.g. --gpu "RTX 4090" '
                        "for Qwen stills, where 24 GB is plenty and cheaper.")
    s.add_argument("--max-price", type=float, metavar="DPH",
                   help="override the $/hr ceiling for this search")
    s.add_argument("--hours", type=float, default=4, metavar="N",
                   help="how long you plan to run it, for the all-in "
                        "comparison. Default 4. This changes which machine "
                        "wins: a cheap hourly rate beats a cheap download "
                        "only on a long session.")
    s.add_argument("--dfr", action="store_true",
                   help="only 48 GB cards, for DFR or H3 sessions where you "
                        "want nothing to offload")
    s.add_argument("--disk", type=int, default=250, metavar="GB",
                   help="disk you will rent, for the storage cost. "
                        "Default 250, same as rent.")
    s.set_defaults(fn=cmd_search)

    r = sub.add_parser("rent", help="rent an offer and let it set itself up")
    r.add_argument("offer_id", type=int)
    r.add_argument("--disk", type=int, default=250, help="GB, default 250")
    r.add_argument("--label", default="comfy")
    r.add_argument("--models", metavar="LIST",
                   help="install only these groups, comma separated: qwen, "
                        "ltx, h3, dfr, or the exact group names. Default: "
                        "everything switched on in install_all.py (~150 GB). "
                        'e.g. --models qwen  pulls ~40 GB and is quick.')
    r.add_argument("--preset", choices=sorted(PRESETS),
                   help="a ready-made combination. upscale: the SeedVR2 and "
                        "VideoHelperSuite node packs, no models, 60 GB disk.")
    r.add_argument("--nodes", metavar="LIST",
                   help="custom node packs to install: "
                        + ", ".join(NODE_SETS) + ", or git URLs")
    r.add_argument("--template", metavar="HASH",
                   help="rent from a Vast template instead of the built-in "
                        "ComfyUI config. Find one with  vast_agent.py "
                        "templates")
    r.add_argument("--image", default=IMAGE,
                   help=f"docker image, default {IMAGE}")
    r.set_defaults(fn=cmd_rent)

    st = sub.add_parser("status", help="your instances and what they cost")
    st.set_defaults(fn=cmd_status)

    lg = sub.add_parser("setup-log", help="how the self-setup is going")
    lg.add_argument("instance_id", type=int)
    lg.set_defaults(fn=cmd_setup_log)

    tp = sub.add_parser("templates", help="find a template's hash_id")
    tp.add_argument("query", nargs="?", default="comfy",
                    help="match on name or image. Default: comfy")
    tp.set_defaults(fn=cmd_templates)

    k = sub.add_parser("add-key", help="put your ssh key on the Vast account")
    k.add_argument("--key", metavar="PATH",
                   help="path to the .pub file, default ~/.ssh/id_ed25519.pub")
    k.set_defaults(fn=cmd_add_key)

    o = sub.add_parser("open", help="how to reach a running instance")
    o.add_argument("instance_id", type=int, nargs="?",
                   help="default: whatever is running")
    o.set_defaults(fn=cmd_open)

    d = sub.add_parser("destroy", help="stop paying for an instance")
    d.add_argument("instance_id", type=int)
    d.set_defaults(fn=cmd_destroy)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
