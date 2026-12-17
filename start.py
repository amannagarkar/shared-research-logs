#!/usr/bin/env python3
"""Research Log: one script to install, run, and (optionally) start with the computer.

    python start.py                      install what is missing, start the dashboard, open the browser
    python start.py --port 5060          use another port (default 5051)
    python start.py --setup-autostart    start the dashboard at every login, on this port, with no window
    python start.py --remove-autostart   undo that

Everything stays in this folder on this computer (research.db). Nothing is uploaded.
"""
import argparse, os, subprocess, sys, time, urllib.request, webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "ResearchLog"


VENV = os.path.join(HERE, ".venv")


def venv_python():
    p = os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python")
    return p if os.path.exists(p) else None


def python_exe():
    """The interpreter that has Flask: the private .venv if we had to make one, else this one."""
    return venv_python() or sys.executable


def has_modules(py):
    return subprocess.call([py, "-c", "import flask, mistune"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def install():
    """Install Flask and friends if they are not there yet."""
    if has_modules(python_exe()):
        return
    print("Installing what the dashboard needs (one time)...")
    req = os.path.join(HERE, "requirements.txt")
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if subprocess.call([sys.executable, "-m", "pip", "install", "-q", "-r", req], **quiet) == 0 and has_modules(sys.executable):
        return
    # Ubuntu and some Macs do not allow installing into the system Python: use a private one in .venv
    if not venv_python() and subprocess.call([sys.executable, "-m", "venv", VENV]) != 0:
        sys.exit("Could not prepare Python. On Ubuntu run:  sudo apt install python3-venv python3-pip   then try again.")
    subprocess.check_call([venv_python(), "-m", "pip", "install", "-q", "-r", req])


def running(port):
    try:
        urllib.request.urlopen("http://127.0.0.1:%d/api/shared" % port, timeout=1.5).read()
        return True
    except Exception:
        return False


def background_python():
    """pythonw.exe on Windows (no console window); the normal interpreter elsewhere."""
    py = python_exe()
    if os.name == "nt":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(w):
            return w
    return py


def launch(port, wait=True):
    env = dict(os.environ, PHD_PORT=str(port))
    kw = {"cwd": HERE, "env": env}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200          # detached, own process group
    else:
        kw["start_new_session"] = True
        kw["stdout"] = kw["stderr"] = open(os.path.join(HERE, "researchlog.log"), "a")
    subprocess.Popen([background_python(), os.path.join(HERE, "app.py")], **kw)
    for _ in range(40 if wait else 0):
        if running(port):
            return True
        time.sleep(0.25)
    return running(port)


def app_browser():
    """Edge (on every Windows PC) or Chrome, for opening the dashboard as its own window."""
    if os.name != "nt":
        return None
    roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for root in roots:
            p = os.path.join(root, rel)
            if root and os.path.exists(p):
                return p
    return None


def open_app(url):
    """Open the dashboard in its own window (no tabs, no address bar) where we can; else a normal tab."""
    exe = app_browser()
    if exe:
        subprocess.Popen([exe, "--app=" + url])
    else:
        webbrowser.open(url)


def make_shortcuts(port):
    """Windows: 'Research Log' on the Desktop and in the Start menu, opening the app window."""
    exe = app_browser()
    if not exe:
        return
    q = lambda s: s.replace("'", "''")
    places = ["[Environment]::GetFolderPath('Desktop')", "[Environment]::GetFolderPath('Programs')"]
    ps = "$w = New-Object -ComObject WScript.Shell; foreach ($d in @(%s)) { $s = $w.CreateShortcut((Join-Path $d 'Research Log.lnk')); " \
         "$s.TargetPath = '%s'; $s.Arguments = '--app=http://localhost:%d'; $s.IconLocation = '%s'; $s.WorkingDirectory = '%s'; $s.Save() }" % (
             ", ".join(places), q(exe), port, q(os.path.join(HERE, "static", "icon.ico")), q(HERE))
    try:
        subprocess.check_call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps])
        print("Shortcut 'Research Log' added to the Desktop and Start menu.")
    except Exception as e:
        print("Could not create the shortcut (%s). You can still open http://localhost:%d" % (e, port))


def autostart_file():
    if os.name == "nt":
        return os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup", NAME + ".vbs")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/LaunchAgents/com.researchlog.dashboard.plist")
    return os.path.expanduser("~/.config/autostart/researchlog.desktop")


def setup_autostart(port):
    path, py, app = autostart_file(), background_python(), os.path.join(HERE, "app.py")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.name == "nt":
        q = lambda s: s.replace('"', '""')
        text = ('Set sh = CreateObject("WScript.Shell")\r\n'
                'sh.Environment("PROCESS")("PHD_PORT") = "%d"\r\n'
                'sh.CurrentDirectory = "%s"\r\n'
                'sh.Run """%s"" ""%s""", 0, False\r\n') % (port, q(HERE), q(py), q(app))
    elif sys.platform == "darwin":
        text = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n'
                '<key>Label</key><string>com.researchlog.dashboard</string>\n'
                '<key>ProgramArguments</key><array><string>%s</string><string>%s</string></array>\n'
                '<key>WorkingDirectory</key><string>%s</string>\n'
                '<key>EnvironmentVariables</key><dict><key>PHD_PORT</key><string>%d</string></dict>\n'
                '<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>\n'
                '<key>StandardOutPath</key><string>%s</string><key>StandardErrorPath</key><string>%s</string>\n'
                '</dict></plist>\n') % (py, app, HERE, port, os.path.join(HERE, "researchlog.log"), os.path.join(HERE, "researchlog.log"))
    else:
        text = ("[Desktop Entry]\nType=Application\nName=Research Log\n"
                "Exec=env PHD_PORT=%d %s %s\nPath=%s\nX-GNOME-Autostart-enabled=true\n") % (port, py, app, HERE)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    print("Autostart is set: the dashboard will start at login on http://localhost:%d" % port)
    print("  (file: %s)" % path)


def remove_autostart():
    path = autostart_file()
    if os.path.exists(path):
        os.remove(path)
        print("Autostart removed (%s)." % path)
    else:
        print("Autostart was not set.")


def main():
    ap = argparse.ArgumentParser(description="Install and run the Research Log dashboard.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PHD_PORT", "5051")), help="port on this computer (default 5051)")
    ap.add_argument("--setup-autostart", action="store_true", help="start the dashboard at every login on this port")
    ap.add_argument("--remove-autostart", action="store_true", help="stop starting it at login")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    a = ap.parse_args()
    if not 1024 <= a.port <= 65535:
        ap.error("--port must be between 1024 and 65535")
    if a.remove_autostart:
        return remove_autostart()
    install()
    if a.setup_autostart:
        setup_autostart(a.port)
        make_shortcuts(a.port)
    url = "http://localhost:%d" % a.port
    if running(a.port):
        print("The dashboard is already running at " + url)
    elif launch(a.port):
        print("The dashboard is running at " + url)
    else:
        print("The dashboard did not start. Look at researchlog.log in this folder.")
        return 1
    if not a.no_browser:
        open_app(url)
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
