# Windows guest recipes (`prlctl` & `pdfm-mcp`)

## 1. Execution identity and quoting

- **Interactive session vs Session 0:**
  - `prlctl exec "$VM" --current-user ...` (or default MCP `parallels_vm_exec`) runs inside the logged-in user's desktop session. Always use `--current-user` when opening visible windows or capturing the screen.
  - Plain `prlctl exec "$VM" ...` (or MCP `elevated=true`) runs in Session 0 (`SYSTEM`). Nothing started there is visible on desktop, and scheduled tasks created as `SYSTEM` may return `ERROR: Access is denied` when queried by `--current-user`.
- **Do not pass nested quotes through inline `-Command '...'` (`Rename-Computer`, `icacls`):** `prlctl exec` strips inner double/single quotes (`"Ethernet"` becomes bareword `Ethernet`; `Rename-Computer -NewName 'HOST' -Force -Restart` exited `255` with `PrlJob_GetResult: Invalid argument`). Stream `.ps1` over stdin via `$W_ENC`, or pass unquoted simple names (`Rename-Computer -NewName HOST -Force; Restart-Computer -Force`) and wait with `vm_isolate.py wait-ready` afterwards.
- **Do not double-base64 large scripts inside `-EncodedCommand`:** Embedding a base64 payload inside a UTF-16LE base64 launcher expands size ~3.55x and silently exceeds Parallels `PrlVmGuest_RunProgram` limits.

## 2. Single-call `.ps1` streaming + clean visible terminal capture

Stream arbitrarily large `.ps1` scripts over stdin into a tiny ~244-char `-EncodedCommand` writer, launch PowerShell visibly with `-WindowStyle Hidden` on the outer caller (so `prl_tools_service.exe` does not flash a second window), then capture with `scripts/vm_capture.py` (which invokes `scripts/win_capture.py` using DPI-aware in-guest GDI `CopyFromScreen`):

```bash
W_ENC=$(python3 -c 'import base64; print(base64.b64encode("[IO.File]::WriteAllText((Join-Path $env:USERPROFILE \"run_win.ps1\"), [Console]::In.ReadToEnd())".encode("utf-16le")).decode())')
cat << 'PS1' | perl -e 'alarm 15; exec @ARGV' prlctl exec "$VM" --current-user powershell -NoProfile -WindowStyle Hidden -EncodedCommand "$W_ENC"
$ProgressPreference = 'SilentlyContinue'
$Host.UI.RawUI.BufferSize = New-Object System.Management.Automation.Host.Size(115, 300)
$Host.UI.RawUI.WindowSize = New-Object System.Management.Automation.Host.Size(115, 32)
Clear-Host
Write-Output "PS C:\> hostname"
hostname
Write-Output "PS C:\> whoami"
whoami
PS1

L_ENC=$(python3 -c 'import base64; print(base64.b64encode("Remove-Item -Path \"HKCU:\\Console\\%SystemRoot%_System32_WindowsPowerShell_v1.0_powershell.exe\" -Force -ErrorAction SilentlyContinue; Start-Process powershell -ArgumentList \"-NoLogo\",\"-NoExit\",\"-ExecutionPolicy\",\"Bypass\",\"-File\",(Join-Path $env:USERPROFILE \"run_win.ps1\")".encode("utf-16le")).decode())')
perl -e 'alarm 15; exec @ARGV' prlctl exec "$VM" --current-user powershell -NoProfile -WindowStyle Hidden -EncodedCommand "$L_ENC"
sleep 3 && python3 scripts/vm_capture.py "$VM" tmp/raw_win.png tmp/win.png
prlctl exec "$VM" cmd /c "taskkill /IM powershell.exe /F 2>nul & exit /b 0"
```

For `.bat` / `.cmd` scripts (classic `cmd.exe` captures), use the same single-call stdin writer instead of a chunked `B64` `cmd /c echo` loop, normalizing line endings to CRLF:

```bash
B_ENC=$(python3 -c 'import base64; print(base64.b64encode("[IO.File]::WriteAllText((Join-Path $env:USERPROFILE \"run_win.bat\"), ([Console]::In.ReadToEnd() -replace \"\\r?\\n\",\"\\r\\n\"))".encode("utf-16le")).decode())')
cat << 'BAT' | perl -e 'alarm 15; exec @ARGV' prlctl exec "$VM" --current-user powershell -NoProfile -WindowStyle Hidden -EncodedCommand "$B_ENC"
@echo off
cls
echo C:\^> where notepad
where notepad
BAT
```

## 3. Windows capture and admin pitfalls

- **Use `scripts/win_capture.py` / `scripts/vm_capture.py` for saved PNGs:** On Apple Silicon Macs, `prlctl capture` on an unfocused or idle-dimmed Windows VM frequently returns all-black frames or partial black bottom scanlines from Metal/DWM compositing. In-guest `CopyFromScreen` captures crisp HiDPI output regardless of host window focus.
- **Close windows cleanly without killing yourself:** Avoid unfiltered `Stop-Process -Name powershell`; run `prlctl exec "$VM" cmd /c "taskkill /IM powershell.exe /F 2>nul & exit /b 0"` (without `--current-user` so elevated PowerShell windows terminate cleanly without `Access is denied`).
- **Keep native command ordering and formatting clean:** Set `$ProgressPreference = 'SilentlyContinue'` at the top of `.ps1` scripts so PowerShell does not emit `#< CLIXML` progress XML. Never pipe `Select-String -Context` raw for display (it prints verbose `MatchInfo` fields or `>` prefixes); extract `| ForEach-Object { $_.Line; $_.Context.PostContext }`. Piping native executables (`ping`, `nslookup`) into `Select-String` alongside PowerShell cmdlets can also reorder console output due to stream buffering; use bounded native calls (`ping -n 1 -w 1500`) directly and pass `-ErrorAction SilentlyContinue` to `Get-DnsClientCache` (which throws an error after `ipconfig /flushdns` when the cache is empty).
- **`Add-PartitionAccessPath` trailing backslash:** `Add-PartitionAccessPath -AccessPath 'C:\Carpeta'` fails with `StorageWMI 42007`; always pass `'C:\Carpeta\'` on an existing empty directory.
- **`schtasks`, `New-LocalUser`, and testing permissions/quotas as another local user:**
  - Always pass `/RU SYSTEM` (or `/RU <user>`) when running `schtasks /Create` from Session 0 (`SYSTEM`), or it fails with `(43,4):UserId:ERROR: The system cannot find the file specified`. Set `/RU` matching `--current-user` when an un-elevated capture queries the task (`Access is denied`).
  - `New-LocalUser` / `Set-LocalUser` enforces Windows 11 password complexity (`net accounts` min length 12; short/simple passwords throw `InvalidPasswordException`). Use >=12 chars with upper/lower/digit/symbol (`UtadPass2026!#`).
  - Never use `Start-Process -Credential` (`prlctl exec` exits `255` / `Access is denied`) or `schtasks /RU <new_user>` (fails without *Batch logon* privilege) to run a filesystem/NTFS-quota test as a newly created local user, and never hand-edit base64 `-EncodedCommand` strings or exceed `parallels_vm_exec`'s 4096-byte cap. Run a `.ps1` in Session 0 (`SYSTEM`) via stdin `$W_ENC` using P/Invoke `advapi32.dll` `LogonUser` + `WindowsIdentity.RunImpersonated`, capturing exceptions into a mutable `$b = @("OK")` array inside the `Action` scriptblock (`try { ... } catch { $b[0] = "DENIED: $($_.Exception.Message)" }`) so errors are never swallowed across impersonation scope.
- **Elevation & disk space reclamation:** Modifying `C:\Windows\System32\drivers\etc\hosts`, IP settings, or firewall rules requires Administrator privileges (Session 0 `prlctl exec` without `--current-user` runs as `SYSTEM`; for desktop UAC prompts, use `parallels_vm_send_key` or scheduled tasks with `/RL HIGHEST` and matching `/RU`). To reclaim `.pvm` disk space, delete old snapshots, remove extra disks, run `powercfg /h off`, `Clear-RecycleBin -Force`, clean `C:\Windows\SoftwareDistribution\Download\*` + `Temp`, run `DISM /Online /Cleanup-Image /StartComponentCleanup` and `Optimize-Volume -DriveLetter C -ReTrim`, shut down cleanly (`prlctl stop` to drop `.mem`), and run `prl_disk_tool compact --hdd "<pvm>/Windows 11-0.hdd"`.
