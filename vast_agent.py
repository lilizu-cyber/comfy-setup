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

The trick is Vast's `onstart` field: a shell script that runs when the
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
    folder of .json files. Public, or the clone in onstart needs a token.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://console.vast.ai/api/v0"
KEY = os.environ.get("VAST_API_KEY", "").strip()

# A git repo with install_all.py at the top and a workflows/ folder of .json.
SETUP_REPO = "https://github.com/lilizu-cyber/comfy-setup.git"

# Where ComfyUI looks for saved workflows, so they appear in the Workflows panel.
WORKFLOW_DIR = "/workspace/ComfyUI/user/default/workflows"

# What counts as a machine worth renting.
# The cards to accept, best first. 48 GB comes first on purpose: LTX-2.5 DFR
# and H3 reference-to-video both offload on 24 GB and crawl (H3 took 352s a
# clip). A6000 and L40S hold them in VRAM for a few cents more an hour.
# Use --gpu to override, e.g. --gpu "RTX 4090" for Qwen stills.
GPUS = ["RTX A6000", "L40S", "RTX 6000 Ada", "RTX 5090", "RTX 4090"]

RULES = {
    "gpu_name":     GPUS,
    "max_dph":      0.90,    # dollars per hour, all in
    "min_vram_gb":  40,      # DFR and H3 want 48; 40 lets a 48 GB card
                             # through whatever the host reports
    "min_ram_gb":   48,      # system RAM, not VRAM
    "min_disk_gb":  200,     # the models alone are ~150 GB now
    "min_down_mbps": 500,    # 150 GB over a slow link is an hour of paying
    "min_reliability": 0.98,
}

IMAGE = "vastai/comfy:cuda-12.8-auto"   # whatever image you normally rent


def api(path, method="GET", body=None):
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
        f"{API}{path}",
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
        sys.exit(f"Vast API {e.code} on {method} {path}\n{detail}")


def onstart_script():
    """What the machine runs to set itself up. Must stay under 4048 chars."""
    return f"""set -x
exec >>/workspace/setup.log 2>&1
echo "=== setup started $(date) ==="
cd /workspace
rm -rf setup
git clone --depth 1 {SETUP_REPO} setup || {{ echo CLONE_FAILED; exit 1; }}
python3 setup/install_all.py || {{ echo INSTALL_FAILED; exit 1; }}
mkdir -p {WORKFLOW_DIR}
cp -rv setup/workflows/* {WORKFLOW_DIR}/ || echo NO_WORKFLOWS
echo "=== setup finished $(date) ==="
touch /workspace/SETUP_DONE
"""


def cmd_search(args):
    gpus = args.gpu or RULES["gpu_name"]
    max_dph = args.max_price or RULES["max_dph"]
    # A named card is the user's call: don't also hold it to the 48 GB floor.
    vram = 0 if args.gpu else RULES["min_vram_gb"]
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
        "reliability2": {"gte": RULES["min_reliability"]},
        "type": "on-demand",
        "order": [["dph_total", "asc"]],
        "limit": args.limit,
    }
    offers = api("/bundles/", "POST", q).get("offers", [])
    if not offers:
        print(f"Nothing matching: {'/'.join(gpus)} under "
              f"${max_dph}/hr with {RULES['min_ram_gb']}GB RAM, "
              f"{RULES['min_disk_gb']}GB disk, {RULES['min_down_mbps']}Mbps.")
        print("Loosen a rule in RULES, or wait — supply moves hourly.")
        return 0

    print(f"{'offer id':>10}  {'$/hr':>6}  {'RAM':>6}  {'disk':>6}  "
          f"{'down':>7}  {'rel':>5}  where")
    for o in offers:
        print(f"{o['id']:>10}  {o['dph_total']:>6.3f}  "
              f"{o.get('cpu_ram', 0)/1024:>5.0f}G  "
              f"{o.get('disk_space', 0):>5.0f}G  "
              f"{o.get('inet_down', 0):>6.0f}M  "
              f"{o.get('reliability2', 0):>5.3f}  "
              f"{o.get('geolocation', '?')}")

    hrs = 4
    best = offers[0]
    print(f"\nCheapest: {best['id']} at ${best['dph_total']:.3f}/hr "
          f"— about ${best['dph_total']*hrs:.2f} for a {hrs}-hour session.")
    print(f"Rent it:  python3 vast_agent.py rent {best['id']}")
    return 0


def cmd_rent(args):
    if not SETUP_REPO:
        sys.exit("SETUP_REPO is empty — set it at the top of this file first,\n"
                 "or the machine will boot with nothing on it.")

    script = onstart_script()
    if len(script) > 4048:
        sys.exit(f"onstart is {len(script)} chars, over Vast's 4048 limit.")

    print(f"Offer {args.offer_id}")
    print(f"  image      {IMAGE}")
    print(f"  disk       {args.disk} GB")
    print(f"  setup repo {SETUP_REPO}")
    print("\nThis charges your Vast.ai account from the moment it starts.")
    if input("Type yes to rent: ").strip().lower() != "yes":
        print("Nothing rented.")
        return 0

    res = api(f"/asks/{args.offer_id}/", "PUT", {
        "client_id": "me",
        "image": IMAGE,
        "disk": args.disk,
        "label": args.label,
        "onstart": script,
        "runtype": "ssh",
    })
    if not res.get("success"):
        sys.exit(f"Rent failed: {res}")

    iid = res.get("new_contract")
    print(f"\nRented. Instance {iid}.")
    print("It is now installing models and copying workflows by itself.")
    print(f"\n  python3 vast_agent.py status")
    print(f"  python3 vast_agent.py setup-log {iid}")
    print(f"  python3 vast_agent.py destroy {iid}        <- when you're done")
    return 0


def cmd_status(args):
    insts = api("/instances/").get("instances", [])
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
        if i.get("ssh_host"):
            print(f"       ssh -p {i.get('ssh_port')} root@{i.get('ssh_host')}")
    return 0


def cmd_setup_log(args):
    i = api(f"/instances/{args.instance_id}/").get("instances", {})
    print(f"status: {i.get('actual_status')}")
    print("\nThe setup log is on the machine at /workspace/setup.log.")
    if i.get("ssh_host"):
        print("Read it with:")
        print(f"  ssh -p {i.get('ssh_port')} root@{i.get('ssh_host')} "
              f"'tail -40 /workspace/setup.log'")
        print("Setup is finished when /workspace/SETUP_DONE exists.")
    else:
        print("No SSH details yet — the instance is still coming up.")
    return 0


def cmd_destroy(args):
    if input(f"Destroy instance {args.instance_id}? Type yes: ").strip().lower() != "yes":
        print("Left running.")
        return 0
    api(f"/instances/{args.instance_id}/", "DELETE")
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
    s.set_defaults(fn=cmd_search)

    r = sub.add_parser("rent", help="rent an offer and let it set itself up")
    r.add_argument("offer_id", type=int)
    r.add_argument("--disk", type=int, default=250, help="GB, default 250")
    r.add_argument("--label", default="comfy")
    r.set_defaults(fn=cmd_rent)

    st = sub.add_parser("status", help="your instances and what they cost")
    st.set_defaults(fn=cmd_status)

    lg = sub.add_parser("setup-log", help="how the self-setup is going")
    lg.add_argument("instance_id", type=int)
    lg.set_defaults(fn=cmd_setup_log)

    d = sub.add_parser("destroy", help="stop paying for an instance")
    d.add_argument("instance_id", type=int)
    d.set_defaults(fn=cmd_destroy)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
