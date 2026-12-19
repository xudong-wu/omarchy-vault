# Omarchy Vault

Verified Restic backups over SFTP, with a native Omarchy bar widget and a local system service. See when the last backup passed a restore test, how much storage it uses, and what will happen next.

<p>
  <img src="preview.png" width="405" alt="Backup progress, storage and network controls in the light theme">
  <img src="docs/history.png" width="340" alt="Expanded history showing restored sample files in the dark theme">
</p>

[Install](#installation) · [Recovery](RECOVERY.md) · [Run checks](#testing) · [Operations](docs/OPERATIONS.md)

## What you get

- Live progress in the bar and panel. The panel shows files scanned, elapsed time, an estimate when available, and separate upload and verification stages.
- An automatic interval of **six hours** by default. Choose 1, 3, 6, 12, 24 or 168 hours. Missed runs coalesce after sleep. You can start a manual backup with the schedule off.
- **Mobile data off for backups by default.** Vault waits for unmetered Wi-Fi or Ethernet. If one managed mobile profile is also active, Vault temporarily disconnects it system-wide and tries to reconnect that same profile afterwards. The mobile toggle also permits metered connections.
- An optional AC-only setting, upload limit and storage warning. Unplugged laptops wait at 20% battery or less. A sleep inhibitor covers the active backup and verification.
- Read-only Btrfs snapshots, an EFI copy checked against the mounted boot filesystem, package lists and recovery notes. Each successful upload must pass path checks and a separate sample restore with SHA-256 comparisons. Vault also runs a repository structure check on its first successful run and when a week has elapsed since the last check.
- History for up to ten snapshots. The storage alert only warns. Vault issues no `forget`, `prune` or repository initialization commands.

The widget includes English, Japanese and Simplified Chinese. It follows Omarchy’s colors, language and motion settings.

## Supported setup

Vault targets Omarchy on Arch Linux with systemd, NetworkManager, UEFI, a Btrfs root and a separately mounted Btrfs `/home` on the same filesystem, and a FAT EFI partition mounted at `/boot`. Optional systemd machines and portables subvolumes are included. Review additional subvolumes and mounts before installing. The worker refuses unfamiliar nested subvolumes it detects. External filesystems are outside the backup scope.

Use an existing **Restic v2** repository over SFTP with an independently verified SSH host key and a dedicated public-key login. A Tailscale profile can require an online peer and a route through `tailscale0`. Other SFTP servers can use ordinary DNS or IPv4. Use a separate repository per machine or a unique snapshot hostname. Tested with Restic 0.20.0 and Omarchy 4.6.1. Requires Python 3.11 or newer.

This is a file-level backup. Review the [recovery guide](RECOVERY.md) and rehearse a restore before relying on hardware replacement. Live databases may need application-specific exports.

## Installation

Review the checkout before granting administrator access. The widget runs inside your desktop shell. The separate service runs as root to read system files, snapshot Btrfs and manage mounts. Installing a widget alone never installs or upgrades the service.

### 1. Prepare repository access

Install missing dependencies with Arch’s package manager. A typical Omarchy installation already provides most of them.

```bash
sudo pacman -S --needed restic python openssh rsync btrfs-progs util-linux networkmanager iproute2 efibootmgr findutils
```

For Tailscale, install and connect the client separately. Prepare a dedicated server account and a version 2 repository using [Restic’s SFTP setup](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html#sftp). Keep a recovery password and independent server access off the machine.

As your desktop user, create a private directory with `install -d -m 700 ~/.local/share/omarchy-vault`. Put these three user-owned files inside it with permissions `0600`.

| File | Purpose |
| --- | --- |
| `id_ed25519` | Dedicated SSH private key authorized for unattended SFTP. Vault disables the SSH agent and interactive prompts. |
| `known_hosts` | Verified host key for this exact server and port. For a nonstandard port, use the `[server]:port` form. Verify the fingerprint through a separate trusted channel. |
| `repository.pass` | Restic password file. Never commit or paste it into a command line. |

Record the full repository ID from `restic cat config` on a trusted client. Confirm the ID and SSH identity independently. Vault pins the repository ID and SHA-256 digest of the entire dedicated `known_hosts` file.

### 2. Prepare and install the service

Clone and review the source before running the local setup tools. They never initiate a backup.

```bash
git clone https://github.com/xudong-wu/omarchy-vault.git
cd omarchy-vault
python3 -I -B configure.py
profile="$HOME/.local/state/omarchy-vault/profile.json"
python3 -I -B install.py --check "$profile"
```

Review the private profile before continuing. The prompt accepts a simple absolute SFTP path such as `/backups/laptop`, a numeric port and two short display labels. Optional `exclude` entries add absolute paths to omit. Optional `check_paths` entries verify coverage of paths present in the source. Optional `sample_files` entries request extra restore comparisons for regular files under 8 MiB. Use literal paths with letters, digits, underscores, dots, hyphens and plus signs.

**The following command enables the service at boot. A new installation attempts its first backup immediately when conditions permit.** The installer runs local layout checks and preserves the prior managed installation if startup fails.

```bash
sudo /usr/bin/python3 -I -B install.py "$profile"
/usr/local/lib/omarchy-vault/ctl status
```

### 3. Add the widget

Install the widget from GitHub. Its Omarchy ID is `xudong.vault`.

```bash
omarchy plugin add https://github.com/xudong-wu/omarchy-vault.git --enable
```

Use the bar editor to move it. If replacing an earlier preview with a different widget ID, remove the old bar entry after confirming the new one. Leave the existing service and profile in place. Click the database icon for the overview, or right-click for settings. Keys `1`, `2` and `3` switch tabs. Use arrows and Enter to select a control, `B` for a manual backup and Escape to return. Stopping a job requires confirmation.

## Reading the panel

**Backup size** is the logical file size of the last verified snapshot. **Added to NAS** is the new packed data for that run. **Stored on NAS** counts shared Restic data once for this host’s full-system snapshots. It excludes unrelated repositories, server snapshots and filesystem overhead. Check available space separately on the server.

The next run is due one interval after the last successful snapshot ended. Scheduling changes apply immediately. Network and power restrictions also apply to manual runs. Vault checks both default route families and rechecks policy during transfers. A carrier switch or hotspot can be hard to recognize. Mark phone hotspots as metered in NetworkManager. A transfer interrupted by a network change can be retried later.

Open a history row for the snapshot ID, file counts and duration. Verified sample counts appear when recorded locally. Older snapshots can appear without a local verification record. “Backup recorded” means Vault lacks a recorded restore test for that entry.

## Data and access

The worker uses read-only sources in a private mount namespace. It saves `/`, `/home`, `/boot` and supported nested subvolumes as separate [Restic filesystem roots](https://restic.readthedocs.io/en/stable/040_backup.html). Check [the exclusions](engine/excludes.txt). The private credential directory, profile and service state are excluded automatically. Other system and personal secrets can be present in the encrypted backup. Protect the repository password and SSH account.

| Location | Contents |
| --- | --- |
| `/etc/omarchy-vault/profile.json` | Root-only settings and identity pins |
| `/usr/local/lib/omarchy-vault/` | Installed service code, exclusions, recovery guide and `ctl` |
| `/var/lib/omarchy-vault/` | Protected settings and history |
| `/run/omarchy-vault/` | Status, control socket and temporary session files |
| `/var/cache/omarchy-vault/` | Restic cache |

The widget watches a status file. The control socket checks the caller’s UID and accepts a fixed set of operations and preference values. It cannot change the repository, run arbitrary commands or delete snapshots. A personal recovery guide at `~/.local/state/omarchy-vault/RECOVERY.md` overrides the installed guide.

```bash
ctl=/usr/local/lib/omarchy-vault/ctl
"$ctl" status
"$ctl" set hours 6
"$ctl" set cellular false
journalctl -u omarchy-vault.service -n 40
```

## Updates and removal

Update the reviewed source checkout, repeat the service checks and installation with the existing profile while idle, then run `omarchy plugin update xudong.vault`. The service and the widget have separate installation steps. A profile pointing to a different owner, hostname or repository cannot silently adopt unrelated history.

To retire the installation, wait for the backup to finish, then run the following. The service stays installed but disabled. Removing the widget deletes its plugin checkout. The local profile, backup credentials, history and remote snapshots are retained.

```bash
sudo systemctl disable --now omarchy-vault.service
omarchy plugin remove xudong.vault
```

## Testing

Run the following from a checkout as a regular user. The first command requires Node.js, Restic, the OpenSSH SFTP server binary, Python, systemd and Omarchy. Use the second command to exercise the actual QML renderer with light and dark themes.

```bash
python3 -I -B tests/check.py
python3 -I -B tests/check.py --render
```

The suite starts no network listener. It uses private temporary directories, an isolated Unix socket and disposable repositories with local and SFTP transports. It deliberately attempts a mismatched restore, exercises interruption and rollback, and compares UI settings with the service protocol. Real Quickshell tests start with and without a status file, then recreate its directory with a delay before access is granted. They check that the widget reconnects and stops retrying once the file is readable. The renderer tests keyboard actions and checks for clipped text in 14 states, three languages and two layouts. All published screenshots use synthetic data.

After installing both parts from the same version, run the read-only smoke test. It checks the installed files, the widget version loaded in memory, the service and the schedule. See [troubleshooting](docs/OPERATIONS.md#troubleshooting) if these disagree.

```bash
python3 -I -B tests/check.py --installed
```

See [the release checklist](docs/OPERATIONS.md#release-checklist) for optional coverage and hardware checks. Keep real profiles, keys, logs and personal screenshots outside the repository.

## License

[MIT](LICENSE) © 2026 xudong-wu.
