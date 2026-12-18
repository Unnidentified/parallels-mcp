---
name: parallels-mcp
description: Control, script, snapshot, inspect via OCR, and cleanly capture Parallels Desktop VMs (Linux, Windows, macOS guests) using the bundled pdfm-mcp MCP server and hardened prlctl helpers. Use whenever automating VMs on Parallels Desktop, running guest commands reliably, taking clean terminal/GUI screenshots, debugging Parallels networking/snapshots/devices, or driving GUI apps inside a VM.
---

# Parallels Desktop & `pdfm-mcp`

This skill drives Parallels Desktop VMs cleanly via the bundled **`pdfm-mcp`** MCP server and `prlctl` scripts. Load only the reference file you need:

| Need | File |
| --- | --- |
| Full `pdfm-mcp` tool catalog, limits, OCR & sequences | `references/mcp-tools.md` |
| Linux guest scripting, Wayland/X11 terminals, Netplan & services | `references/linux-recipes.md` |
| Windows guest `--current-user`, stdin `.ps1` streaming, HiDPI captures | `references/windows-recipes.md` |
| Environment check + VM capture helpers | `scripts/*.py` |

## 1. Check tooling first

1. Check if `pdfm-mcp` MCP tools (`parallels_search_vms`, `parallels_vm_exec`, `parallels_vm_capture`, `parallels_vm_observe`, etc.) are available in your toolset.
   - If they are marked **Lazy**, read their JSON schema under `<appDataDir>/mcp/.../parallels_*.json` and invoke via `call_mcp_tool`.
2. Check host binaries and VMs quickly if running shell commands:
   `python3 scripts/detect_vm_env.py`

## 2. Choose `pdfm-mcp` vs `prlctl`

| Task | Best path | Why |
| --- | --- | --- |
| Find VM name/UUID/state/IP | `parallels_search_vms` | Compact JSON; avoids `parallels_list_vms` truncation |
| Inspect full hardware/net config | `parallels_vm_info` | Structured JSON for a single VM |
| Short guest commands (<= 4096 chars, <= 5 min) | `parallels_vm_exec` | Clean argv parsing, exit code, stdout/stderr (parameter is `vm_id`, not `vm`) |
| Long installs/builds in guest | `parallels_vm_exec_start` + `parallels_vm_exec_result` | Async job with incremental stdout/stderr polling |
| Multi-line scripts / heredocs / large payloads | `prlctl exec "$VM" bash << 'EOF'` (Linux) or stdin `-EncodedCommand` writer (Windows) | Avoids argv splitting and 4096-char cap |
| Read screen text / find UI element coordinates | `parallels_vm_observe` | Built-in local Apple Vision OCR (`text`, `changes`, `find`) |
| Multi-step UI/wait automation | `parallels_vm_sequence` | Runs up to 50 steps with `settled`/`changed` image waits |
| Save clean cropped terminal PNG on disk | `scripts/vm_capture.py` | Handles Windows HiDPI `CopyFromScreen` + dark-wallpaper cropping + retries |
| Power, snapshots, devices, cloning, reclaim | `parallels_vm_*` tools (or `prlctl` / `prl_disk_tool`) | Snapshot safety checks, `--expanding` disk creation & compaction |

## 3. Non-negotiable operational rules

1. **Isolate alternate / destructive profiles with linked clones.** Never mutate a primary daily VM in place with identity changes (hostnames, computer renames, new admin accounts, destructive disk wipes/`mdadm --zero-superblock`, deleting crontabs, or forced OS restarts that trigger Parallels Tools popups) when working for another persona or isolated lab. Linked cloning requires the base VM to be `stopped` (suspended VMs reject current-state `--linked`, and historical snapshots fail if `.hdd` attachments changed); use `scripts/vm_isolate.py ensure "<Base VM>" "<Isolated Clone>" --start [--shutdown-base]`, pass `--forbid-vm "<Base VM>"` to `scripts/vm_capture.py`, and remove temporary clones with `vm_isolate.py teardown ... --forbid "<Base VM>" --yes` when finished. Keep primary and secondary/clone VMs strictly separate.
2. **Snapshot before invasive edits on kept VMs.** Before changing users, permissions, firewalls, Netplan/IPs, or services in a VM you want to keep clean, inspect `parallels_vm_snapshot_list` (or `prlctl snapshot-list`) and take a snapshot if missing.
3. **Guard `prlctl exec` against hangs and collisions:**
   - macOS does not ship `timeout(1)`. Wrap uncertain/initial `prlctl exec` probes with `perl -e 'alarm 10; exec @ARGV' prlctl exec ...`.
   - Serialize `prlctl exec` calls per VM; overlapping calls fail with `PrlJob_GetRetCode: Invalid argument`.
4. **Linux command framing:**
   - Never run multi-statement commands as `prlctl exec "$VM" bash -c "cmd1; cmd2"`: Parallels can split on `;` and execute truncated commands (e.g., running bare `id` as `root` instead of `id <user>`). Always stream scripts via `prlctl exec "$VM" bash << 'EOF'`, pass **one pattern per `pkill`** call, and always bracket `pkill -f '[p]attern'` so `prlctl exec` does not kill its own shell with `exit 255`.
   - Plain `prlctl exec "$VM"` runs as **root**; `--current-user` runs as the desktop user (needed for GUI/Wayland with `DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/<uid> WAYLAND_DISPLAY=wayland-0 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/<uid>/bus`).
   - Never wrap Linux commands in `sh -c "..."` or `bash -c "..."` over `parallels_vm_exec`/`prlctl exec`: inner quotes are lost before the guest shell runs it, so the first command before `;`/`&&`/`|` runs as `sh -c <cmd> <arg1>...` with **zero arguments** (`<arg1>` becomes `$0` of `sh -c`, causing bare Usage/missing-parameter errors even on short flags like `mkfs.ext4 -q -L` or plain args like `apt-get update` and `modprobe md_mod`). Run a single command directly without `sh -c`, or stream compound commands via stdin (`bash << 'EOF'`, which already runs as `root` with plain `prlctl exec` / `elevated=true` — no `sudo` needed). Never suppress installer output (`>/dev/null 2>&1` hid a failed install); install via MCP `elevated=true` and assert `which <tool>` in the same call.
   - Test apt/network reachability in <=3 s (`curl -sI --max-time 3 http://archive.ubuntu.com`) before retrying `apt-get install`, and inspect `lsblk -f` / stale `/etc/fstab` UUIDs before adding or rebooting with new virtual disks. Clean fstab **in the guest, in one pass, before any host disk add/remove/snapshot-switch** (comment every mount except `/` and `/boot/efi`, verify `grep -v '^#' /etc/fstab` + `findmnt --verify`); a restored snapshot still carries the previous lab's fstab and boots to emergency mode otherwise. In emergency mode: capture once to distinguish it from still-booting (exec exit 255 alone cannot), probe Caps Lock with `echo test` before typing (toggle `caps_lock` once, re-probe), remount rw, fix all stale lines, then `prlctl reset` from the host (`systemctl default`/`reboot` inside emergency hung). Note `prlctl set "$VM" --device-add hdd` fails on `suspended` VMs (must be `stopped`), and if it fails due to saturated/snapshot-locked slots, create with `prl_disk_tool create --hdd ... --size <MB>M --expanding` and attach to a disconnected slot via `--device-set hddN --connect`. Always wait for `prlctl stop` to finish before quitting Parallels Desktop, and poll `whoami` after `prlctl restart` or `prlctl resume` before calling `parallels_vm_exec` (avoids `2m50s` `exit 255` and `3m0s` `context deadline exceeded`). Never open/focus a Linux terminal with `left_win` + typing `"terminal\n"` (triggers search overlays / Polkit focus steals); launch `gnome-terminal` cleanly via `prlctl exec "$VM" --current-user` (`references/linux-recipes.md` §2).
5. **Windows command & capture rules:**
   - Plain `prlctl exec` (or `elevated=true` in MCP) runs in **Session 0 (`SYSTEM`)**; `--current-user` (or default MCP `parallels_vm_exec`) lands in the interactive desktop session.
   - Never pass nested double quotes through inline `powershell -Command '...'` over `prlctl exec` (inner `"` are stripped). Set `$ProgressPreference = 'SilentlyContinue'` in `.ps1` scripts to avoid `#< CLIXML` noise.
   - Never hand-edit base64 `-EncodedCommand` payloads or exceed `parallels_vm_exec`'s 4096-byte cap (and never double-base64 large `.ps1` payloads). Stream the `.ps1` file over stdin into a ~244-char `-EncodedCommand` writer (see `references/windows-recipes.md`).
   - Do not use `Start-Process -Credential` (`exit 255` / `Access denied`) or `schtasks /RU <new_user>` (*Batch logon* error) to test NTFS permissions/quotas as a local non-admin user; use P/Invoke `LogonUser` + `WindowsIdentity.RunImpersonated` with `$b = @("OK")` error capture inside `Action` (see `references/windows-recipes.md`).
6. **Reliable screenshots:**
   - For direct model vision inspection or UI waiting, `parallels_vm_capture` and `parallels_vm_observe` work directly via MCP.
   - When saving cropped terminal screenshots to files on disk, always use `scripts/vm_capture.py "<VM>" raw.png out.png`. On ARM64 Macs, `prlctl capture` on unfocused Windows VMs often yields black/partial-scanline frames; `vm_capture.py` uses in-guest HiDPI `CopyFromScreen` (`win_capture.py`) on Windows and auto-detects terminal bounds ignoring dark wallpapers (`crop_capture.py --window`).
7. **Secret hygiene with `parallels_vm_observe`:** OCR runs locally via Apple Vision, but its output enters model context; do not run it while secrets or credentials are visible on screen unless intended.

## 4. Bundled scripts

- `scripts/detect_vm_env.py`: JSON capability report (`prlctl`, `pdfm-mcp`, `Pillow`, VM list, optional `--snapshots`).
- `scripts/vm_isolate.py`: Create (`--linked`), wait-ready, and tear down isolated clones with `--forbid` base-VM safety guards.
- `scripts/vm_capture.py`: Capture + validate + auto-crop Linux/Windows terminal windows with retries and `--forbid-vm` guards.
- `scripts/win_capture.py`: In-guest Windows HiDPI `CopyFromScreen` desktop PNG dumper.
- `scripts/crop_capture.py`: Auto-detects foreground terminal window (`--window`) or trims empty rows (`--box`, `--pad`).
