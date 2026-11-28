# HendoMusic Manager

**A self-hosted workflow for collecting, reviewing, and publishing local live-music events.**

HendoMusic Manager replaces the recurring work of copying venue calendars, comparing overlapping listings, matching performer names, finding artwork, and manually updating a live-events website. It runs locally on Windows or Linux, stores its catalog in SQLite, and builds a static website that can be uploaded using SFTP. No hosted database, paid SaaS account, or AI model is required.

The software is named **HendoMusic Manager**, but the area covered, sources, website appearance, and publishing destination are configurable.

<!-- Screenshots: add your screenshots here once committed, e.g.
![Collect and deduplicate](docs/screenshots/collect.png)
![Match and approve](docs/screenshots/matching.png)
![Complete and publish](docs/screenshots/publish.png)
-->

## Features

- **Three-stage weekly workflow:** collect and deduplicate; match and approve; complete and publish.
- **Pluggable event sources:** venue scrapers and pasted-text parsers discovered from individual plugin directories.
- **Duplicate review:** compare candidate matches, including conflicting events at the same venue and overlapping times; merge or keep separate.
- **Artist and venue catalog:** match alternate names to existing entries without replacing the event's advertised title; split multi-performer lineups.
- **Event editor:** manage dates, times, locations, performers, event links, posters, and artwork preference.
- **Optional research-agent API:** use a local or cloud AI agent to investigate artists, venues, and events; proposed changes require human approval.
- **Artwork tools:** crop and manage thumbnails and event-specific images.
- **Static website publishing:** configurable branding, header, footer, colors, logo, and announcements; upload changed files via SFTP with progress reporting.
- **Backup and restore:** timestamped database/settings and image archives; optional SFTP backup storage and retention.
- **Recovery and history:** revisit excluded, merged, deferred, or previously completed records instead of starting over.

## Requirements

- **Python 3.11 or later**, with the ability to create a virtual environment and install packages.
- **Windows or Linux** and a writable installation directory.
- Internet access for installing dependencies and for whichever scrapers or publishing options you choose to use.
- A modern browser for the local WebUI.

The Manager uses SQLite and the Python standard-library HTTP server. You do **not** need MySQL, PostgreSQL, Docker, or an AI backend.

## Install

Download/extract the repository or release source archive into a directory you own. Avoid extracting over an existing working installation.

### Windows

1. Install Python 3.11 or newer and make sure `py` or `python` is available in a terminal.
2. Double-click **`Install-HendoMusic-Windows.cmd`** in the extracted directory.
3. After setup, double-click **`Start-HendoMusic-Manager.cmd`**.
4. Open **http://127.0.0.1:8765** if your browser does not open automatically.

The installer creates a local `.venv`, installs requirements, initializes the database, and sets up the included Facebook pasted-text plugin. You do not need administrator access if the directory is writable.

### Linux

Install Python 3.11+, its virtual-environment support, and pip. On compatible Debian/Ubuntu versions:

```bash
sudo apt install python3 python3-venv python3-pip
```

From the extracted directory:

```bash
bash install-linux.sh
./start-manager.sh
```

Open **http://127.0.0.1:8765**. The installer does not create a system service or open firewall ports. Stop the Manager with Ctrl+C.

### First-run setup

1. Open **Settings & maintenance → Scraper plugins / setup**. Install the environment for each source you intend to run. The initial distribution includes the Facebook pasted-text parser; add venue scraper plugins for the venues you want to cover. See [plugins.md](plugins.md).
2. Set your timezone, week-start day, and regional matching options in `instance/config/manager.json`. See [`manual.md`](manual.md#installation-specific-settings).
3. Customize the public website using `instance/site_theme/` overrides. Examples are in `examples/site_theme/`.
4. Use **Collect & deduplicate** to create a workspace and import your first event listings.
5. If publishing a website, enter SFTP settings under **Complete & publish → SFTP connection settings** and verify the host fingerprint independently.

The research-agent service is **optional** and is not started by the installer. See [`research_api.md`](research_api.md).

## Moving to another computer

The recommended method is **fresh installation plus backup restore**, rather than copying an installed Python virtual environment between machines.

1. On the old computer, use **Settings & maintenance → Backups & restore → Create complete backup**. This produces a timestamp-matched **data ZIP** and **images ZIP**. Keep both.
2. Install the same or a compatible Manager release on the new computer using the instructions above.
3. Copy the two ZIP files into `instance/backups/complete/` in the new installation, or configure SFTP and download them using **List cloud backups** / **Download selected pair**.
4. Start the new Manager, choose the backup under **Backups & restore**, and click **Stage local restore**.
5. Stop the WebUI and the optional Agent API. Restart the WebUI to apply the staged restore. Review the restored catalog, events, and artwork.
6. Re-enter SFTP credentials and reconfigure machine-specific integrations. Install any custom plugins not included in the new source tree.

The backup includes the SQLite database, mutable website/configuration files, and managed images. It **does not** include Python, virtual environments, complete plugin source code, saved SFTP passwords/encryption keys, or the Agent API token. Keep the original backup pair until you have verified the new installation.

> **Security:** Cloud backup archives are not encrypted. Store them outside the public web document root with appropriate server permissions. A hard-to-guess folder name does not replace access control.

## Documentation

- **[User manual](manual.md)**: full WebUI workflow, editing, publishing, backups, recovery, and configuration.
- **[Plugin developer guide](plugins.md)**: plugin discovery, manifest fields, input/output protocol, examples, and a scraper-generation prompt.
- **[Research agent API](research_api.md)**: authentication, HTTP routes, proposal formats, image uploads, and a ready-to-use research-agent prompt.

## Development and distribution

Plugins use separate Python virtual environments, but these are **not security sandboxes**. Only install plugins you trust. Never commit `instance/`, `.venv/`, generated packages, credentials, or operational event data to a public repository. Runtime dependencies are listed in `requirements.txt`; custom plugin requirements belong in their own plugin directories.

This project is released under **[The Unlicense](LICENSE)**. Use it, adapt it, and contribute improvements as you wish.
