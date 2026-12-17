# Shared Research Log: setup for two people

Each person runs their own copy. Everything you write is stored in `research.db` in this folder,
on your own computer. The only things that travel are the items in the **Shared** tile on Home
(shared to-dos, notes and documents), and only once a hub address is set.

## 1. First run
1. Install Python 3 (Windows: the installer from python.org, tick "Add python.exe to PATH").
2. Download this repository (green Code button, Download ZIP, unzip it somewhere permanent)
   or `git clone` it.
3. Windows: double-click **`setup.bat`**. Mac/Linux: `python3 start.py --setup-autostart`.

That installs what is needed, starts the dashboard at http://localhost:5051, opens it in the
browser, and makes it start by itself every time you log in.
On Windows it also opens as its own app window and adds a shortcut (see below).

Other ways to run it:

| Command | What it does |
|---|---|
| `python start.py` | start now, no autostart |
| `python start.py --port 5060` | use another port |
| `python start.py --setup-autostart --port 5060` | start at login on that port |
| `python start.py --remove-autostart` | stop starting at login |

## 2. Use it as an app
- **Windows:** `setup.bat` puts a **Research Log** shortcut on the Desktop and in the Start menu.
  It opens the dashboard in its own window, with no tabs or address bar, and you can pin it to
  the taskbar. (It uses Edge, or Chrome if Edge is missing.)
- **Mac:** open http://localhost:5051 in Safari, then File > Add to Dock.
- Any Chrome or Edge: the install icon at the right of the address bar does the same.

## 3. Sharing
On the always-on machine (the hub):

    set PHD_HUB_TOKEN=<a long key you both know>      (Linux/Mac: export PHD_HUB_TOKEN=...)
    run-hub.bat                                       (Linux/Mac: ./run-hub.sh)

and allow port 5051 through its firewall.

There is also a Go version of the hub in `hub/` (one small executable, no Python needed on the
hub machine): `cd hub && go build -o researchlog-hub . && PHD_HUB_TOKEN=<key> ./researchlog-hub`.
It answers the same addresses, so the dashboards do not care which hub is running. Then on each dashboard press `?`, and under Sharing
enter your name, the hub address (for example `192.168.1.20:5051`) and the same key.

Press the round **sync button** at the bottom centre (or `Y`). After the first successful sync
it keeps syncing every minute; a green dot on the button shows that. If the hub cannot be
reached, your changes are kept and auto-sync stops until you press the button again.

- Shared to-dos and notes: the newest edit wins if you both change the same one.
- Shared documents (Docs tab, up to 50 MB each): copied to the hub, then fetched by the other
  dashboard on its next sync.
- The hub answers only the sync addresses and only with the key. A personal dashboard cannot
  be reached from the network at all.
- The link is plain HTTP: use it on a trusted network or VPN, not the open internet.

## 4. Getting your data out
`.txt` buttons on each entry and on the Shared tile, and "Export everything to .txt" in
Settings (`?`). The files open in Notepad.

## 5. Keeping your data somewhere else
Settings (`?`) > Data folder. Give it a folder path and press "Use this folder". If the folder
already holds a `research.db` it is opened as it is; if it is empty your current data is copied
there first. Nothing is deleted, and "Reset to default" goes back to this folder. Images you
attach to entries stay in `static/uploads` inside the app folder.

## 6. Updating
Download the new version over the old folder (or `git pull`). Keep `research.db` and
`shared_files`; they are yours and are never part of the download.
