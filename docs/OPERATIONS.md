# Operating Omarchy Vault

## What a successful run means

Vault checks the local layout and power supply, network policy, verified SSH host key and expected Restic repository ID. It stages separate read-only Btrfs snapshots and a checked EFI copy. It checks for a package transaction and compares the package list and boot files again after capture. Each filesystem snapshot represents a point in time. Applications that span filesystems may still need a coordinated export.

Restic uses automatic compression and deduplication in a format 2 repository. Vault does not create a second compressed copy of the whole system before uploading. Local space is still needed for Btrfs copy-on-write changes, the boot copy, the Restic cache and the sample restore. The local 5 GiB minimum is a starting check. Large changes during a backup can require more space.

Restic scans and saves files concurrently. Early progress estimates can drop when the scan discovers more data. The panel stays below 100% until Restic saves the snapshot. A saved snapshot then goes through a path inventory check and a separate restore with the Restic cache disabled. The worker compares SHA-256 digests for recovery notes, system files, an eligible EFI file and eligible user samples. It periodically runs `restic check` and reports storage separately. A storage measurement failure can leave an older size estimate while preserving the verified snapshot.

The schedule uses the end of the last verified backup as its anchor. No wake alarm is set. A manual backup moves the next due time. Cancelling an overdue job defers it by one interval. A network or power wait is rechecked in two minutes, an unavailable server in ten minutes. Failures use 15, 30 and then 60 minute retry delays when automatic backups are due. The widget watches local files without polling the server.

## Troubleshooting

Read the service status before changing anything.

```bash
/usr/local/lib/omarchy-vault/ctl status
omarchy-shell xudong.vault status
systemctl status omarchy-vault.service --no-pager
journalctl -u omarchy-vault.service --since today
```

Treat local status, logs, file names, network details and device names as private. Remove identifying information before sharing diagnostics.

| Symptom | What to check |
| --- | --- |
| Service unavailable | Check whether both the root service and the widget have been installed. Verify that the desktop account matches the configured owner. |
| Waiting for a connection | Check the default routes for IPv4 and IPv6, NetworkManager’s metered setting and any active modem or VPN. A required Tailscale peer must be online. |
| Backup pauses on battery | Plug in the computer. An AC-only preference also prevents manual runs on battery. |
| Authentication or identity failure | Verify the server and repository independently. Never bypass host key checking. When a verified host key changes, update the private profile pin and reinstall the service from reviewed code. |
| Storage full | Check local Btrfs free space and the server’s filesystem, quota and snapshot retention. Freeing local cache space will not fix a remote quota. |
| Restore mismatch | Keep the prior verified recovery point. Test an explicit snapshot ID into a new empty directory and investigate the journal before trusting a newer copy. |
| Cleanup or reconnection warning | Check NetworkManager and the journal. Avoid deleting staging paths by hand. The worker checks its own markers and read-only subvolumes during recovery. |
| Different service and panel versions | Update both parts from the same reviewed revision, then run the installed checks. |
| The running widget still reports the previous version | Compare the version in `omarchy-shell xudong.vault status` with `manifest.json`. If the shell kept the old QML after the update, run `omarchy restart shell` while unlocked and repeat the installed checks. This briefly restarts the desktop bar and panels. |

The upload limit is set at the start of a run. The storage alert is a visual warning. Vault never deletes older recovery points. Plan server-side retention and a separate offline or off-site copy.

## Network and credentials

Disabling mobile backup allows recognized unmetered Wi-Fi and Ethernet. When exactly one active cellular profile is present alongside a supported route, the worker records its UUID in a protected runtime file, disconnects the device and rechecks connectivity before starting Restic. It attempts to restore the same profile on exit, including cancellation and errors. It respects a different profile selected by the user. Unknown default routes and ambiguous modems cause a wait.

This is a NetworkManager policy with periodic checks during transfers. A connection can change between checks. If a carrier must never be used, enforce a separate network restriction or switch off mobile data. Mark hotspots as metered.

Keep the credentials directory dedicated to Vault. User-owned files must be regular, private, single-link files under 16 KiB. The service rejects symlinks. The root profile stores identifiers, labels, paths and digests. The control socket accepts the configured owner and root, and restricts changes to fixed preferences. The QML widget has no command for changing destinations, restoring over files, or deleting data. Other software running as the same desktop user may read that user’s credential files. Use server-side restrictions and independent recovery access.

## Release checklist

1. Run `python3 -I -B tests/check.py --render` from a clean checkout. It includes isolated local and SFTP repository tests, policy and rollback tests, the widget model, protocol compatibility and synthetic rendering. The SFTP test uses the OpenSSH subsystem over pipes. It requires no login, running daemon or network listener.
2. Optionally use Ruff and Coverage.py to inspect formatting and coverage. Keep these tools in a development environment.

   ```bash
   ruff check .
   ruff format --check .
   coverage run --branch --source=engine,install,configure -m unittest discover -s tests
   coverage report -m
   ```

3. Inspect `preview/` for each locale and both widths. Confirm short labels, readable progress, first run, failure, storage warning and long history. Commit only synthetic examples.
4. Review the installation diff, profile and [exclusions](../engine/excludes.txt). Install the service when idle. Update the widget and run `python3 -I -B tests/check.py --installed`. This check does not contact the repository.
5. On supported hardware, verify an incremental backup, an independent sample restore, the next due time, temporary mount cleanup, mobile reconnection and sleep inhibitor release. Test power and network transitions with a disposable destination before relying on a new hardware configuration.
6. Keep an independent recovery key and rehearse [restoration to a spare drive](../RECOVERY.md). Automated tests do not certify the bootability of a replacement machine.
