#!/usr/bin/env python3
"""Create, wait for, and tear down isolated Parallels linked-clone VMs.

Keeps primary/daily VMs untouched during secondary-profile or destructive labs
(hostname renames, account creation, disk wipes, or unattended restarts).

Usage:
    python3 vm_isolate.py ensure "Ubuntu 26.04 ARM64" "Ubuntu Partner" --start
    python3 vm_isolate.py wait-ready "Ubuntu Partner" --timeout 90
    python3 vm_isolate.py teardown "Ubuntu Partner" --forbid "Ubuntu 26.04 ARM64" --yes
"""
import argparse
import json
import re
import subprocess
import sys
import time


def list_vms():
    res = subprocess.run(["prlctl", "list", "-a"], capture_output=True, text=True, timeout=15)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "prlctl list -a failed")
    vms = []
    for line in res.stdout.splitlines():
        m = re.match(r"^\s*(\{[^}]+\})\s+(\S+)\s+\S+\s+(.+?)\s*$", line)
        if m:
            vms.append({"uuid": m.group(1), "state": m.group(2).lower(), "name": m.group(3)})
    return vms


def find_vm(vms, target):
    low = target.strip().lower()
    for vm in vms:
        if vm["name"].lower() == low or vm["uuid"].lower() == low:
            return vm
    return None


def wait_ready(vm_name, timeout=90, poll=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = subprocess.run(
                ["prlctl", "exec", vm_name, "--current-user", "whoami"],
                capture_output=True, text=True, timeout=6,
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except subprocess.TimeoutExpired:
            pass
        time.sleep(poll)
    raise TimeoutError("VM %r did not reach logged-in desktop session within %ds" % (vm_name, timeout))


def cmd_ensure(args):
    if args.base_vm.strip().lower() == args.clone_vm.strip().lower():
        sys.stderr.write("error: clone_vm must differ from base_vm\n")
        return 2
    vms = list_vms()
    existing = find_vm(vms, args.clone_vm)
    if existing:
        status = "existing"
        state = existing["state"]
    else:
        base = find_vm(vms, args.base_vm)
        if not base:
            sys.stderr.write("error: base VM %r not found\n" % args.base_vm)
            return 1
        if base["state"] != "stopped" and not args.snapshot_id:
            if not args.shutdown_base:
                sys.stderr.write(
                    "error: base VM %r is %s; linked cloning without --snapshot-id requires it to be stopped "
                    "(shut down base cleanly or pass --shutdown-base)\n"
                    % (args.base_vm, base["state"])
                )
                return 2
            if base["state"] in ("suspended", "paused"):
                r = subprocess.run(["prlctl", "resume", base["name"]], capture_output=True, text=True)
                if r.returncode != 0:
                    sys.stderr.write(r.stderr or r.stdout or "prlctl resume failed\n")
                    return r.returncode or 1
                wait_ready(base["name"], timeout=args.timeout, poll=args.poll)
            r = subprocess.run(["prlctl", "stop", base["name"]], capture_output=True, text=True)
            if r.returncode != 0:
                sys.stderr.write(r.stderr or r.stdout or "prlctl stop failed\n")
                return r.returncode or 1
            deadline = time.monotonic() + max(args.timeout, 120)
            while time.monotonic() < deadline:
                cur = find_vm(list_vms(), base["name"])
                if cur and cur["state"] == "stopped":
                    break
                time.sleep(2.0)
            else:
                sys.stderr.write("error: base VM %r did not reach stopped state before clone\n" % args.base_vm)
                return 1
        cmd = ["prlctl", "clone", base["name"], "--name", args.clone_vm, "--linked"]
        if args.snapshot_id:
            cmd += ["--id", args.snapshot_id]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            sys.stderr.write(r.stderr or r.stdout or "prlctl clone failed\n")
            return r.returncode or 1
        status = "cloned"
        state = find_vm(list_vms(), args.clone_vm)["state"]

    user = None
    if args.start:
        if state in ("stopped", "suspended", "paused"):
            r = subprocess.run(["prlctl", "start", args.clone_vm], capture_output=True, text=True)
            if r.returncode != 0:
                sys.stderr.write(r.stderr or r.stdout or "prlctl start failed\n")
                return r.returncode or 1
        user = wait_ready(args.clone_vm, timeout=args.timeout, poll=args.poll)
        state = "running"

    print(json.dumps({"vm": args.clone_vm, "status": status, "state": state, "user": user}, ensure_ascii=False))
    return 0


def cmd_wait_ready(args):
    try:
        user = wait_ready(args.vm, timeout=args.timeout, poll=args.poll)
    except TimeoutError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    print(json.dumps({"vm": args.vm, "ready": True, "user": user}, ensure_ascii=False))
    return 0


def cmd_teardown(args):
    if not args.yes:
        sys.stderr.write("error: pass --yes to confirm stopping and deleting %r\n" % args.clone_vm)
        return 2
    vms = list_vms()
    target = find_vm(vms, args.clone_vm)
    forbid_low = {f.strip().lower() for f in args.forbid}
    if args.clone_vm.strip().lower() in forbid_low or (
        target and (target["name"].lower() in forbid_low or target["uuid"].lower() in forbid_low)
    ):
        sys.stderr.write("error: refusing to delete forbidden/primary VM %r\n" % args.clone_vm)
        return 2
    if not target:
        print(json.dumps({"vm": args.clone_vm, "status": "absent"}, ensure_ascii=False))
        return 0
    if target["state"] != "stopped":
        r = subprocess.run(["prlctl", "stop", target["name"], "--kill"], capture_output=True, text=True)
        if r.returncode != 0:
            sys.stderr.write(r.stderr or r.stdout or "prlctl stop failed\n")
            return r.returncode or 1
    r = subprocess.run(["prlctl", "delete", target["name"]], capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stderr or r.stdout or "prlctl delete failed\n")
        return r.returncode or 1
    print(json.dumps({"vm": target["name"], "status": "deleted"}, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_en = sub.add_parser("ensure", help="ensure a linked clone exists (optionally start & wait)")
    p_en.add_argument("base_vm")
    p_en.add_argument("clone_vm")
    p_en.add_argument("--snapshot-id", help="clone from specific base snapshot UUID")
    p_en.add_argument("--start", action="store_true", help="start/resume clone and wait for desktop readiness")
    p_en.add_argument("--shutdown-base", action="store_true",
                      help="cleanly resume/stop a running or suspended base VM so --linked clone can proceed")
    p_en.add_argument("--timeout", type=int, default=90)
    p_en.add_argument("--poll", type=float, default=2.0)

    p_wr = sub.add_parser("wait-ready", help="poll prlctl exec --current-user whoami until ready")
    p_wr.add_argument("vm")
    p_wr.add_argument("--timeout", type=int, default=90)
    p_wr.add_argument("--poll", type=float, default=2.0)

    p_td = sub.add_parser("teardown", help="stop and delete an isolated clone VM cleanly")
    p_td.add_argument("clone_vm")
    p_td.add_argument("--forbid", action="append", default=[], required=True,
                      help="primary VM name/UUID that must never be deleted (repeatable)")
    p_td.add_argument("--yes", action="store_true")

    args = ap.parse_args()
    if args.cmd == "ensure":
        return cmd_ensure(args)
    if args.cmd == "wait-ready":
        return cmd_wait_ready(args)
    return cmd_teardown(args)


if __name__ == "__main__":
    sys.exit(main())
