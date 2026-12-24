# Robin for macOS

The native macOS app for Robin, the AI-powered dark web OSINT tool. By Max Sangalli, based on the [original Robin](https://github.com/apurvsinghgautam/robin) by Apurv Singh Gautam.
It runs Tor and Robin in the background and shows Robin's interface in its own window. No Docker needed.

![Robin for macOS](../.github/assets/robin_mac_app.png)

## Install

```bash
brew tap massan71/robin
brew trust --cask massan71/robin/robin
brew install --cask robin
```

Or download the zip from [Releases](https://github.com/massan71/robin/releases). The app is ad-hoc signed and not notarized, so macOS blocks the first launch: open System Settings → Privacy & Security and click **Open Anyway** next to Robin.

## Build

```bash
cd RobinMac
./build.sh            # -> build/Robin.app, bundling the Robin source in this repo
```

Requires Xcode / Swift 5.9+, macOS 14+ and Apple silicon. Robin's Python source is bundled inside the app.

## First launch

1. If `tor` or `uv` is missing, the app offers to install them with Homebrew.
2. It creates a Python 3.11 environment and installs Robin's requirements (a few minutes, once).
3. It starts Tor, waits for it to bootstrap, then starts Robin and opens it in the window.
4. Add an API key in **Settings** (⌘,), or an Ollama URL (plus an API key for Ollama Cloud). Keys are kept in the Keychain.

Later launches take about 5 seconds.

## Where things live

`~/Library/Application Support/Robin/`
- `investigations/`: saved investigations (Robin menu → Show Investigations in Finder)
- `venv/`: Python environment (Robin menu → Reinstall Python Environment)
- `app/`: working copy of Robin's source, refreshed when the bundled version changes
- `logs/`: `robin.log` and Tor's notices (also shown with ⌥⌘L)

If something is already listening on port 9050, the app uses that Tor instead of starting its own.
Quitting the app stops Tor and Robin. If the app crashes, Tor shuts itself down, and a leftover Robin process is stopped at the next launch.

## Updating Robin

```bash
git pull && RobinMac/build.sh
```
The app picks up the new source on next launch and reinstalls Python packages if `requirements.txt` changed.

For lawful investigative and educational use only. See Robin's own disclaimer.
