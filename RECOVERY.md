# Restoring from Omarchy Vault

Keep an independent copy of the Restic password or a second working recovery key, the server's verified SSH host fingerprint, the account and repository path, the repository ID and a way to reach the server. Keep them accessible **without this computer**. The service excludes its credential directory and profile. A working unattended backup on this laptop does not prove another device can access the repository.

## Check a recovery point

From a trusted machine, set up an SSH alias for the verified server, login, key and port. Replace the example values with the actual alias and path. Use a protected password file on that machine or omit `RESTIC_PASSWORD_FILE` to enter a recovery password interactively.

```bash
export RESTIC_REPOSITORY='sftp:backup-server:/backups/laptop'
restic cat config
restic snapshots --host laptop --tag full-system
```

Compare the repository ID with your independent record. Select the exact ID of a completed backup. The overview shows the most recent **verified** run. Restic can also list partial or unverified runs, including a run that was interrupted during verification.

## Restore a file first

Create a new directory on a filesystem with enough space. Replace the snapshot and path with your own.

```bash
snapshot='REPLACE_WITH_SNAPSHOT_ID'
target="$(mktemp -d)"
restic ls "$snapshot" /home
restic restore --verify "$snapshot" --target "$target" --include /home/demo/Documents/report.md
printf '%s\n' "$target"
```

Inspect the restored file and compare it with a trusted copy before moving anything back. With an original available, `cmp -- "$target/home/demo/Documents/report.md" /home/demo/Documents/report.md` checks the bytes. Prefer an explicit snapshot ID and a fresh target each time. See [Restic’s restore guide](https://restic.readthedocs.io/en/stable/050_restore.html).

## Recover a failed drive

Vault backs up files. Rebuilding a bootable machine also requires partitioning, encryption, subvolumes, mount points, a working bootloader and firmware setup. Even identical replacement hardware may use different disk identifiers. Boot a trusted Linux rescue environment and rehearse this on a spare disk.

1. Restore the recovery notes separately and review the partition map, device list, subvolumes, package inventory and boot files.

   ```bash
   notes="$(mktemp -d)"
   restic restore --verify "$snapshot" --target "$notes" --include /.omarchy-vault-recovery
   cat "$notes/.omarchy-vault-recovery/README.txt"
   ```

2. Confirm which drive can be overwritten. Rebuild the partition layout, encryption and Btrfs subvolumes for the replacement. Treat the saved disk layout as a reference. Create and mount all target filesystems under a new rescue mount point, including home and EFI.
3. As root in the rescue session, with independently verified repository credentials, restore the selected snapshot using `restic restore --verify "$snapshot" --target /mnt/recovery` **only after verifying the mounts there**. Recreate excluded directories such as temporary directories and logs with appropriate permissions.
4. Check filesystem and encryption identifiers, kernel command line, swap and hibernation settings, initramfs, EFI boot files and firmware entries. Rebuild them as needed. Disable the restored Vault service until its profile and credentials are provisioned and verified again.
5. Boot from the replacement, check applications, and compare representative files with an independent copy. Leave the original repository intact.

The live system and home are captured in separate read-only snapshots. Running databases and virtual machines may need a native dump or application-specific recovery. Vault checks a sample from every upload. Only an independent recovery exercise tests the full chain.
