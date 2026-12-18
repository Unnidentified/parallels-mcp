# Linux guest recipes (`prlctl` & `pdfm-mcp`)

## 1. Execution fundamentals

- **Check VM power state first:** run `prlctl list -a` (or `parallels_search_vms`) before `prlctl exec` (`PRL_ERR_IO_STOPPED` means the VM is suspended). Remember `prlctl set "$VM" --device-add hdd` requires the VM to be `stopped` (not `suspended`), and MCP `parallels_vm_exec` expects `vm_id` (not `vm`).
- **Avoid full `apt-get upgrade` mid-GUI-session unless needed:** upgrading `systemd`, `dbus`, or `gnome-terminal` mid-session breaks `gnome-terminal` window spawning until reboot (`prlctl restart "$VM"`, then wait for auto-login; or fall back to `xfce4-terminal`).
- **Root vs desktop session:** `prlctl exec "$VM" ...` (or MCP `elevated=true`) runs as **root**. `prlctl exec "$VM" --current-user ...` (or default MCP `parallels_vm_exec`) runs as the active GUI user.
- **Always use `bash << 'EOF'` for multi-command probes:** Never run `prlctl exec "$VM" bash -c "cmd1; cmd2"`; Parallels argv splitting can cut at `;` and run truncated commands (for instance running bare `id` as `root` instead of `id <user>`).
- **Never wrap Linux commands in `sh -c "..."` over `parallels_vm_exec`/`prlctl exec`:** inner quotes are dropped before the guest shell evaluates the line, turning `sh -c <cmd1> <args>; <cmd2>` into `sh -c <cmd1>` with `$0 = <arg1>` — so `<cmd1>` receives **zero arguments** while `<cmd2>` after `;` still runs with its args (`apt-get update ... | tail`, `mdadm --create ...;`, `modprobe md_mod;`, `mdadm --version;`, and even short-flag `mkfs.ext4 -q -L ... &&` all failed with bare usage/missing-parameter errors, whereas `; mdadm -C ...` after a semicolon succeeded only because it came after `;`). Rule: invoke a single simple command directly without `sh -c`, or stream compound/piped work via `prlctl exec "$VM" bash << 'EOF'` (plain `prlctl exec` / MCP `elevated=true` already runs as `root`, so omit `sudo`); if a command prints Usage/help, switch to stdin streaming immediately.
- **Never suppress installer output, and verify in the same call:** `apt-get install ... >/dev/null 2>&1` hid a failed `mdadm` install behind four `command not found` errors, and the host-side `prlctl exec sudo sh -c 'apt-get ... | tail'` then flaked with `PrlJob_GetResult: Invalid argument` (exit 255) while the same install via MCP `parallels_vm_exec` with `elevated=true` worked. Install via MCP elevated, keep output visible (tail it), and assert `which <tool>` in the same command before using it.
- **Guard probes with Perl alarm on macOS:** macOS has no native `timeout(1)`. Wrap potentially hanging probes with `perl -e 'alarm 10; exec @ARGV' prlctl exec ...` and avoid firing overlapping `prlctl exec` calls at the same VM (`PrlJob_GetRetCode: Invalid argument`).
- **Wait after boot, reboot, or resume:** Poll until both Parallels Tools and desktop login are ready before touching GUI apps, `gsettings`, or MCP `parallels_vm_exec` (calling `parallels_vm_exec` mid-reboot or mid-resume hangs up to `3m0s` `context deadline exceeded` or exits `255`):
  ```bash
  until perl -e 'alarm 5; exec @ARGV' prlctl exec "$VM" --current-user whoami >/dev/null 2>&1; do sleep 2; done
  ```

## 2. Opening a clean GUI terminal window and capturing it

1. Configure idle blanking and centered windows once per session (`USER_UID=$(prlctl exec "$VM" --current-user id -u)`):
   ```bash
   prlctl exec "$VM" --current-user env XDG_RUNTIME_DIR="/run/user/$USER_UID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$USER_UID/bus" \
     gsettings set org.gnome.desktop.session idle-delay 0
   prlctl exec "$VM" --current-user env XDG_RUNTIME_DIR="/run/user/$USER_UID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$USER_UID/bus" \
     gsettings set org.gnome.desktop.screensaver lock-enabled false
   prlctl exec "$VM" --current-user env XDG_RUNTIME_DIR="/run/user/$USER_UID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$USER_UID/bus" \
     gsettings set org.gnome.mutter center-new-windows true
   ```
2. Write the script inside `$HOME` (never `/tmp`, which wipes on reboot), use `sudo` inside the script for root-only commands (`cat /etc/netplan/*.yaml`, `resolvectl flush-caches`, `resolvectl statistics`) so GNOME never opens an interactive Polkit password modal, bind slow network calls (`ping -c 1 -W 2`, `dig +time=2 +tries=1`, `curl --max-time 3`), and write a `.cap_done` sentinel before `sleep 900`:
   ```bash
   prlctl exec "$VM" bash << 'EOF'
   rm -f /home/parallels/.cap_done
   cat > /home/parallels/run_cmd.sh << 'SCRIPT'
   export PS4="$ "
   set -x
   ip -4 -o a
   ip route
   ping -c 1 -W 2 10.211.55.1
   { set +x; } 2>/dev/null
   touch /home/parallels/.cap_done
   sleep 900
   SCRIPT
   chown parallels:parallels /home/parallels/run_cmd.sh && chmod 644 /home/parallels/run_cmd.sh
   EOF
   ```
3. Launch `gnome-terminal` **without trailing `&`** and include **`DBUS_SESSION_BUS_ADDRESS`** alongside `DISPLAY` and `WAYLAND_DISPLAY` (`&` overlaps `prlctl exec` calls; omitting D-Bus causes silent window-launch failures on Ubuntu GNOME/Wayland), wait for `.cap_done`, and capture with `vm_capture.py`:
   ```bash
   USER_UID=$(prlctl exec "$VM" --current-user id -u)
   prlctl exec "$VM" pkill -u parallels -f '/home/parallels/run_[c]md.sh' || true
   prlctl exec "$VM" --current-user env DISPLAY=:0 XDG_RUNTIME_DIR="/run/user/$USER_UID" \
     WAYLAND_DISPLAY=wayland-0 DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$USER_UID/bus" \
     gnome-terminal --geometry=100x26 -- bash /home/parallels/run_cmd.sh
   for i in $(seq 1 15); do
     if perl -e 'alarm 5; exec @ARGV' prlctl exec "$VM" test -f /home/parallels/.cap_done 2>/dev/null; then break; fi
     sleep 1
   done
   sleep 1
   python3 scripts/vm_capture.py "$VM" tmp/raw_linux.png tmp/linux.png
   prlctl exec "$VM" pkill -u parallels -f '/home/parallels/run_[c]md.sh' || true
   ```
   Never kill `gnome-terminal-server` or run `pkill -f` without the `[x]` bracket trick (unbracketed `pkill -f gpartedbin` inside `prlctl exec` can match the shell's own command string and exit `255`), and pass **only one pattern per `pkill` invocation** (`pkill: only one pattern can be provided`). Never pass `--title="foo bar"` directly to `gnome-terminal` over `prlctl exec` (`prlctl exec` strips inner quotes -> `# Failed to parse arguments: Too many arguments`); set the window title inside the guest script via `printf '\033]0;<title>\007'`, and use distinct outer delimiters (`'OUTER_EOF'` around `'EOF'`/`'SCRIPT'`) for nested heredocs. Do not open/re-focus a terminal via `left_win` + typing `"terminal\n"` (risks typing into background windows or triggering Polkit/`pkexec` dialogs and forced retakes). For timed terminal screenshots, set `TIMEFORMAT='real %3Rs'` so `time` prints on one compact line instead of three. If output exceeds 22 lines (`getfacl`, long listings), use `--geometry=105x36` or split across captures so top commands do not scroll off, and never replace scripted launches with `parallels_vm_type("clear; ...")` + manual `im.crop(...)` boxes (clipped edges, missing commands). Even for wildcard cleanups (`rm -f /path/*.bin`), stream via `bash << 'EOF'` instead of `bash -c`.

4. **Root GUI apps on Wayland/Xwayland (`gparted`, `baobab`, Disks):**
   Avoid `sudo -E` inside a captured terminal (it logs `sudo: ... 'E' is ignored` and leaves terminal text behind the app). Resolve the Xwayland authority cookie once and launch cleanly via `systemd-run`:
   ```bash
   prlctl exec "$VM" bash << 'EOF'
   XAUTH=$(ls /run/user/1000/.mutter-Xwaylandauth.* | head -n 1)
   systemd-run --unit=gui-app --setenv=DISPLAY=:0 --setenv=XAUTHORITY="$XAUTH" \
     --setenv=XDG_RUNTIME_DIR=/run/user/1000 gparted /dev/sdb
   EOF
   # capture screen cleanly, then stop:
   prlctl exec "$VM" systemctl stop gui-app || pkill -f '[g]partedbin' || true
   ```

## 3. Background daemons and OS-specific gotchas

- **Persistent background jobs:** `prlctl exec` kills `nohup` and `setsid` children when exiting. Launch background jobs as transient systemd units:
  ```bash
  prlctl exec "$VM" systemd-run --unit=my-worker bash -c 'exec yes >/dev/null 2>&1'
  # stop later:
  prlctl exec "$VM" systemctl stop my-worker
  ```
- **Ubuntu Netplan + `systemd-networkd` vs `NetworkManager` DNS:** Check `ls -la /etc/netplan/` because Netplan merges every `.yaml` file (a leftover `00-installer-config.yaml` with `enp0s5` or `dhcp4: true` overrides or warns). If `resolvectl status eth0` stays on DHCP DNS (`10.211.55.1`) after updating `01-netcfg.yaml`, stop conflicting renderers and clear leases inside `bash << 'EOF'` before `netplan apply`.
- **Ubuntu 24.04/26.04 SSH (`ssh.socket`):** OpenSSH uses socket activation; disabling `ssh.service` alone leaves port 22 listening. Run `systemctl disable --now ssh.socket ssh.service`.
- **Config key overrides (`/etc/security/pwquality.conf`, `/etc/login.defs`):** Edit or comment out pre-existing keys in place rather than appending duplicate lines at EOF.
- **Check network reachability before repeating `apt-get install`:** Probe `curl -sI --max-time 3 http://archive.ubuntu.com` first instead of retrying 45 s `apt` timeouts on an offline VM.
- **Disk and `/etc/fstab` hygiene across storage labs (one pass, before host disk ops):** Check `lsblk -f` and, **in the guest first**, comment every stale mount line except `/` and `/boot/efi` in a single `sed` pass (one pattern per stale mountpoint, e.g. `sed -i '/srv\//s/^/#/; /backup/s/^/#/' /etc/fstab`), then verify `grep -v '^#' /etc/fstab` shows only `/` and `/boot/efi` and `findmnt --verify` exits 0. Do this before adding, removing, or snapshot-switching disks: a restored "clean" snapshot still carries the previous lab's fstab, and fixing one stale line per reboot means a 90 s boot timeout plus an emergency-mode rescue per line (prevents orphaned mount failures and drive-letter bloat `/dev/sdb`..`sde`).
- **Emergency mode after a disk swap:** `exec` exit 255 `Unable to open new session` does not distinguish still-booting from emergency mode; capture the screen once to tell them apart instead of looping `sleep && prlctl exec` polls. At the emergency prompt: press Enter, probe Caps Lock with `echo test` (if uppercase comes back, toggle `caps_lock` once and re-probe; blind repeated toggles mangle every command), `mount -o remount,rw /`, comment all stale fstab lines in one pass as above, `sync`, then reset from the host with `prlctl reset "$VM"` — `systemctl default`/`reboot` typed inside emergency mode were both observed hanging. See the matching recipe in `utad-actividades-pdf/references/capture-playbook.md`.
- **Virtual disk add failures & snapshot-locked slots:** If `prlctl set "$VM" --device-add hdd` fails (`Failed to create the device: Operation failed`) or `--device-del` fails because snapshots reference the slot, inspect `prlctl list -i "$VM" | grep -E "hdd|cdrom"`, create a new expanding image with `prl_disk_tool create --hdd "<pvm>/harddiskN.hdd" --size <MB>M --expanding` (flag is `--expanding`, not `--type expand`), and connect it to an unused `hddN` slot via `prlctl set "$VM" --device-set hddN --image "<pvm>/harddiskN.hdd" --connect`.
- **Stopping VMs & reclaiming Linux `.pvm` disk space:** Wait for `prlctl stop "$VM"` (60–90+ s on Ubuntu) before checking `pgrep -lf "Parallels Desktop"` or running `osascript -e 'quit app "Parallels Desktop"'`. To reclaim host disk space, delete old snapshots (`prlctl snapshot-delete`), remove extra disks and stale `/etc/fstab` lines, clean and trim inside the guest (`apt-get clean && apt-get autoremove -y -qq && journalctl --vacuum-time=1d && fstrim -av`), shut down cleanly (`prlctl stop`), and run `prl_disk_tool compact --hdd "<pvm>/harddisk1.hdd"`.
