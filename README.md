# Apple Music Presence

[![GPLv3](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/exraaaa/apple-music-presence)](https://github.com/exraaaa/apple-music-presence/releases/latest)

A lightweight Windows bridge that displays Apple Music playback as a polished Discord Rich Presence activity.

![Apple Music Presence settings with a blank Application ID](assets/setup.png)

## Features

- Native **Listening to Apple Music** activity
- Current song title, artist, and album
- High-resolution album artwork with an Apple Music badge
- Live elapsed and remaining time
- Album name when hovering over the artwork
- Optional **Open in Apple Music** button
- Responsive settings window and system-tray operation
- Optional automatic startup with Windows
- Native Windows x64 and ARM64 releases

Album artwork is not selected by title alone. The bridge reads the exact cover supplied by Apple Music for Windows, visually compares it with likely Apple catalog results, and only accepts the catalog track ID when the artwork matches. If a cover cannot be verified, it shows the Apple Music icon instead of displaying a wrong album.

## Download

Download the correct archive from the [latest release](https://github.com/exraaaa/apple-music-presence/releases/latest):

| Windows device | Release asset |
| --- | --- |
| Most Intel and AMD computers | `AppleMusicPresence-Windows-x64.zip` |
| Windows on ARM devices | `AppleMusicPresence-Windows-ARM64.zip` |

Extract the archive and run `AppleMusicPresence.exe`. The executable is not code-signed, so Windows may show an unknown-publisher warning on first launch.

## Setup

1. Open the [Discord Developer Portal](https://discord.com/developers/applications).
2. Select **New Application** and name it **Apple Music**.
3. Copy the numeric **Application ID** from **General Information**.
4. Start Apple Music Presence, paste the ID, and select **Save & Start**.
5. Keep the Discord desktop app open and play a song in Apple Music for Windows.

No bot, bot token, Discord password, or Apple login is required. In Discord, ensure **User Settings → Activity Privacy → Share your detected activities with others** is enabled.

## How it works

Apple Music Presence reads the Windows Global System Media Transport Controls session exposed by Apple Music. It sends playback metadata and timestamps to the locally running Discord desktop client through Rich Presence. Apple’s public iTunes Search API supplies the confirmed catalog ID, release name, public artwork URL, and Apple Music link.

Settings and logs are stored locally in:

```text
%LOCALAPPDATA%\AppleMusicPresence
```

Track title and artist are sent to Apple’s public catalog search endpoint for artwork matching. Account credentials are never collected.

## Build from source

Install Python 3.13 or newer on Windows, then run:

```powershell
.\build.ps1
```

The resulting executable is written to `dist\AppleMusicPresence.exe`. Builds are native to the machine architecture. GitHub Actions builds the published x64 and ARM64 archives on matching Windows runners.

## License

Apple Music Presence is free software licensed under the [GNU General Public License v3 or later](LICENSE). The codebase was developed with assistance from AI tools; this notice does not add restrictions to the GPL.

Apple Music and Discord are trademarks of their respective owners. This project is unofficial and is not affiliated with or endorsed by Apple Inc. or Discord Inc.
