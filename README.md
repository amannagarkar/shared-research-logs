# Shared Research Log

A private research dashboard that runs on your own computer: notes, papers, to-dos, a focus
timer, and a small Shared area for you and a co-author. Your data stays in this folder.

## Setup (Windows, Mac, Ubuntu)

1. **Install Python 3.**
   - Windows: get it from [python.org](https://www.python.org/downloads/) and tick **Add python.exe to PATH**.
   - Mac: already there on most Macs. If not, install it from python.org.
   - Ubuntu: `sudo apt install python3 python3-venv python3-pip`
2. **Get this folder.** Click the green **Code** button, then **Download ZIP**, and unzip it
   somewhere you will keep it. (Or `git clone` it.)
3. **Run the setup once.**
   - Windows: double-click **`setup.bat`**
   - Mac and Ubuntu: open a terminal in the folder and run `python3 start.py --setup-autostart`

That's it. The dashboard opens at **http://localhost:5051** and starts by itself every time you
log in. On Windows you also get a **Research Log** shortcut on the Desktop.

## Good to know

- **Settings:** press `?` or the gear in the bottom menu. Themes, shortcuts, sharing and the
  data folder are all there.
- **Different port:** add `--port 5060` to the setup command.
- **Stop starting at login:** `python3 start.py --remove-autostart` (Windows: `python start.py --remove-autostart`)
- **Updating:** download the new version over the old folder. Your data (`research.db`) is
  never part of the download, so it is not touched.
- **Sharing with a co-author, the hub, exporting to .txt:** see [SETUP.md](SETUP.md).

## Licence

The code is under the [MIT licence](LICENSE). The fonts in `static/fonts` (DSEG, Silkscreen,
Share Tech Mono) are separate works by their own authors, distributed under the SIL Open Font
License, and are not covered by the MIT licence.

The dashboard has no login: it only answers the computer it runs on. Do not expose its port to
a network.
