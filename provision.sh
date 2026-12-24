#!/usr/bin/env bash
# Set up ComfyUI models and workflows on a fresh Vast.ai instance.
#
# Vast runs this from the PROVISIONING_SCRIPT environment variable, AFTER
# Supervisor has started the image's own services. That ordering is the whole
# point: ComfyUI and the Instance Portal are already serving while the models
# download, so the Open button works within a minute instead of half an hour,
# and models appear in the dropdowns as they land.
#
# This replaces the old `onstart` approach, which could not work: the ssh
# runtype replaces the image's entrypoint, so Supervisor never ran and neither
# ComfyUI nor the portal ever started.
#
# Reads from the environment, both set by vast_agent.py when renting:
#   HF_TOKEN       required for the gated Lightricks LTX files
#   COMFY_GROUPS   which model groups to fetch, e.g. "qwen21". Default: all.
#                  "none" skips model downloads entirely.
#   COMFY_NODES    custom node repos to install, space or comma separated
#                  git URLs. Their requirements.txt is installed too.

REPO="https://github.com/lilizu-cyber/comfy-setup.git"

echo "=== comfy-setup provisioning started $(date) ==="
echo "groups: ${COMFY_GROUPS:-all}"
echo "nodes:  ${COMFY_NODES:-none}"

# No "exec >logfile" here. If that redirect fails the script dies silently and
# the machine looks rented but does nothing. Vast captures this output itself.

mkdir -p /workspace && cd /workspace || exit 1

rm -rf setup
git clone --depth 1 "$REPO" setup || { echo CLONE_FAILED; exit 1; }

# A failed download must not stop the rest: one gated LoRA used to take the
# whole setup with it, workflows included.
python3 setup/install_all.py || echo INSTALL_INCOMPLETE

# ComfyUI's location varies by image build, so find it rather than assume.
C=$(ls -d /opt/workspace-internal/ComfyUI /workspace/ComfyUI /opt/ComfyUI \
      2>/dev/null | head -1)
if [ -z "$C" ]; then
    echo "NO_COMFY_DIR: could not find ComfyUI, workflows not copied"
else
    echo "comfy at $C"

    # Custom nodes. ComfyUI's own venv, not the system python, or the nodes
    # import fine at the shell and not inside ComfyUI.
    if [ -n "$COMFY_NODES" ]; then
        PIP=$(ls /venv/main/bin/pip "$C/venv/bin/pip" 2>/dev/null | head -1)
        [ -n "$PIP" ] || PIP=$(command -v pip3)
        echo "pip: $PIP"
        mkdir -p "$C/custom_nodes"
        cd "$C/custom_nodes" || exit 1
        for repo in $(echo "$COMFY_NODES" | tr ',' ' '); do
            name=$(basename "$repo" .git)
            if [ -d "$name" ]; then
                echo "already there: $name"
            else
                echo "--- cloning $name"
                git clone --depth 1 "$repo" || { echo "CLONE_FAILED $name"; continue; }
            fi
            if [ -f "$name/requirements.txt" ]; then
                echo "--- requirements for $name"
                "$PIP" install -r "$name/requirements.txt" \
                    || echo "PIP_FAILED $name"
            fi
        done
        cd /workspace || exit 1
    fi

    mkdir -p "$C/user/default/workflows"
    cp -rv setup/workflows/* "$C/user/default/workflows/" || echo NO_WORKFLOWS

    # ComfyUI scans the model folders at startup, and it started before these
    # downloads finished, so its dropdowns are empty until it is restarted.
    # Restart the service, never start a second copy by hand: the portal is
    # what serves the UI and handles image uploads.
    supervisorctl restart comfyui 2>/dev/null \
        || supervisorctl restart all 2>/dev/null \
        || echo "could not restart comfyui, refresh the browser instead"
fi

echo "=== comfy-setup provisioning finished $(date) ==="
touch /workspace/SETUP_DONE
