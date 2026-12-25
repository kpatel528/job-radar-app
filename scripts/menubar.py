"""Menu-bar icon: last run · Run now · Open. Needs `rumps` (installed in .venv). Start: .venv/bin/python scripts/menubar.py"""
import webbrowser

import httpx
import rumps

BASE = "http://127.0.0.1:8765"


class App(rumps.App):
    def __init__(self):
        super().__init__("JR", quit_button="Quit menu icon")
        self.status = rumps.MenuItem("Last run: …")
        self.menu = [self.status, None, rumps.MenuItem("Run now", callback=self.run_now), rumps.MenuItem("Open Job Radar", callback=self.open)]

    @rumps.timer(60)
    def refresh(self, _=None):
        try:
            st = httpx.get(f"{BASE}/api/status", timeout=5).json()
            lr = st.get("last_run") or {}
            self.status.title = f"Last run: {lr.get('status', 'never')} · {(lr.get('stats') or {}).get('new', 0)} new"
            self.title = "JR⏰" if st.get("missed_slots") else "JR"
        except Exception:  # noqa: BLE001
            self.status.title, self.title = "App not running", "JR✕"

    def run_now(self, _):
        try:
            httpx.post(f"{BASE}/api/run", timeout=5)
            rumps.notification("Job Radar", "", "Run started")
        except Exception:  # noqa: BLE001
            rumps.alert("Job Radar isn't running. Start it with ./run.sh")

    def open(self, _):
        webbrowser.open(BASE)


if __name__ == "__main__":
    App().run()
