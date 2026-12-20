"""memserv admin, as a terminal UI: a branded, navigable interface over the same operations as the plain
panel in `admin.py`. Launched by `memserv admin` in a real terminal; `admin.py`'s plain prompt-and-answer
version stays the entry point for `--reset-passphrase` and for anything that is not an interactive terminal
(piped output, a script, a dumb terminal over SSH), since Textual needs a real one."""
from __future__ import annotations

import time

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.coordinate import Coordinate
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, ContentSwitcher, DataTable, Footer, Input, Label, ListItem, ListView, Static

from .auth import LOCAL_ADMIN
from .service import CONFIRM_PAGE, SUPPORT_EMAIL, MemoryService
from .write import WriteError

BRAND = "memserv"

CSS = """
Screen { align: center middle; }
#topbar { height: 1; dock: top; background: $primary; }
#brand { width: auto; padding: 0 2; text-style: bold; color: $text; }
#whoami { width: 1fr; content-align: right middle; padding: 0 2; color: $text; }

.form { width: 60; border: round $primary; padding: 1 2; }
.form Input { margin-bottom: 1; }
.form Button { margin-top: 1; width: 100%; }
.error { color: $error; height: auto; }
.hint { color: $text-muted; height: auto; margin-bottom: 1; }

#dashboard { width: 100%; height: 100%; }
#sidebar { width: 26; border-right: solid $primary; }
#content { width: 1fr; padding: 1 2; }
.panel-actions { height: auto; margin-top: 1; }
.panel-actions Button { margin-right: 1; }
.msg { height: auto; margin-top: 1; color: $text-muted; }
#support-footer { height: 1; dock: bottom; color: $text-muted; padding: 0 2; }

ModalScreen { align: center middle; }
#modal-box { width: 56; border: round $warning; padding: 1 2; background: $surface; }
#modal-box Input { margin-bottom: 1; }
#modal-box Button { margin-top: 1; }
"""


def _date(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class TopBar(Horizontal):
    def __init__(self, who: str = "") -> None:
        super().__init__(id="topbar")
        self._who = who

    def compose(self) -> ComposeResult:
        yield Static(BRAND, id="brand")
        yield Static(self._who, id="whoami")


class ConfirmModal(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "dismiss(False)", "Cancel")]

    def __init__(self, question: str) -> None:
        super().__init__()
        self._question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label(self._question)
            with Horizontal():
                yield Button("Yes, remove", id="yes", variant="error")
                yield Button("Cancel", id="no")

    @on(Button.Pressed, "#yes")
    def _yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#no")
    def _no(self) -> None:
        self.dismiss(False)


class ResetPassphraseModal(ModalScreen[str | None]):
    """Returns the new passphrase on success, or None if cancelled or it failed (the error is shown here first)."""
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, person_label: str, min_length: int) -> None:
        super().__init__()
        self._label, self._min = person_label, min_length

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label(f"New passphrase for {self._label}")
            yield Label(f"At least {self._min} characters. Nothing you type here will be shown.", classes="hint")
            yield Input(password=True, placeholder="New passphrase", id="p1")
            yield Input(password=True, placeholder="Type it again", id="p2")
            yield Label("", id="err", classes="error")
            with Horizontal():
                yield Button("Set passphrase", id="go", variant="primary")
                yield Button("Cancel", id="cancel")

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    @on(Button.Pressed, "#go")
    def _go(self) -> None:
        p1, p2 = self.query_one("#p1", Input).value, self.query_one("#p2", Input).value
        if p1 != p2:
            self.query_one("#err", Label).update("The two passphrases are not the same.")
            return
        self.dismiss(p1)


class NewInviteModal(ModalScreen[tuple[int, int] | None]):
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label("New invite link")
            yield Input(value="7", placeholder="Valid for how many days", id="days")
            yield Input(value="25", placeholder="How many people may join with it", id="uses")
            yield Label("", id="err", classes="error")
            with Horizontal():
                yield Button("Create", id="go", variant="primary")
                yield Button("Cancel", id="cancel")

    @on(Button.Pressed, "#cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    @on(Button.Pressed, "#go")
    def _go(self) -> None:
        days, uses = self.query_one("#days", Input).value.strip(), self.query_one("#uses", Input).value.strip()
        if not days.isdigit() or not uses.isdigit():
            self.query_one("#err", Label).update("Both must be numbers.")
            return
        self.dismiss((int(days), int(uses)))


class CreateAdminScreen(Screen):
    """Shown instead of signing in when nobody is an admin yet (a fresh instance, or `memserv admin` run directly)."""

    def compose(self) -> ComposeResult:
        yield TopBar()
        with Vertical(classes="form"):
            yield Label("No admin exists yet. Create the first one (usually the owner of the company).")
            yield Input(placeholder="Name", id="name")
            yield Input(placeholder="Email", id="email")
            yield Input(password=True, placeholder="Passphrase (12+ characters)", id="p1")
            yield Input(password=True, placeholder="Type it again", id="p2")
            yield Label("", id="err", classes="error")
            yield Button("Create admin", id="go", variant="primary")
        yield Footer()

    @on(Input.Submitted)
    @on(Button.Pressed, "#go")
    def _go(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        name, email = self.query_one("#name", Input).value.strip(), self.query_one("#email", Input).value.strip()
        p1, p2 = self.query_one("#p1", Input).value, self.query_one("#p2", Input).value
        err = self.query_one("#err", Label)
        if p1 != p2:
            err.update("The two passphrases are not the same.")
            return
        bad = svc.tokens.add_person(name, email, p1, "admin", ("**",), ("**",), "private")
        if bad:
            err.update(bad)
            return
        person = svc.tokens.find_person(email)["name"]
        self.app.who = person  # type: ignore[attr-defined]
        self.app.push_screen(DashboardScreen())


class LoginScreen(Screen):
    def compose(self) -> ComposeResult:
        yield TopBar()
        with Vertical(classes="form"):
            yield Label("Sign in as an admin.")
            yield Input(placeholder="Email", id="email")
            yield Input(password=True, placeholder="Passphrase", id="p")
            yield Label("", id="err", classes="error")
            yield Button("Sign in", id="go", variant="primary")
        yield Footer()

    @on(Input.Submitted)
    @on(Button.Pressed, "#go")
    def _go(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        email, phrase = self.query_one("#email", Input).value.strip(), self.query_one("#p", Input).value
        name = svc.tokens.verify_login(email, phrase)
        if not name or svc.tokens.role_of(name) != "admin":
            self.query_one("#err", Label).update("That email or passphrase was not recognised, or the person is not an admin.")
            return
        self.app.who = name  # type: ignore[attr-defined]
        self.app.push_screen(DashboardScreen())


class PeoplePanel(Vertical):
    def compose(self) -> ComposeResult:
        yield DataTable(id="people-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("Toggle admin/user", id="role")
            yield Button("Reset passphrase", id="reset")
            yield Button("Remove", id="remove", variant="error")
        yield Label("", id="people-msg", classes="msg")

    def on_mount(self) -> None:
        t = self.query_one("#people-table", DataTable)
        t.add_columns("Name", "Email", "Role", "Sign-in")
        self.reload()

    def reload(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#people-table", DataTable)
        kept = self._current_key()
        t.clear()
        for p in (p for p in svc.tokens.list() if p.get("email")):
            t.add_row(p["name"], p["email"], p["role"], "can sign in" if p["has_passphrase"] else "no passphrase",
                      key=p["name"])
        self._restore_key(kept)

    def _current_key(self) -> str | None:
        t = self.query_one("#people-table", DataTable)
        if t.row_count == 0:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    def _restore_key(self, key: str | None) -> None:
        t = self.query_one("#people-table", DataTable)
        if key is None or t.row_count == 0:
            return
        try:
            t.cursor_coordinate = Coordinate(row=t.get_row_index(key), column=0)
        except Exception:
            pass

    def _selected(self) -> dict | None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        name = self._current_key()
        return svc.tokens.find_person(name) if name else None

    @on(Button.Pressed, "#role")
    def _role(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        msg = self.query_one("#people-msg", Label)
        target = self._selected()
        if target is None:
            return
        new = "user" if target["role"] == "admin" else "admin"
        err = svc.tokens.set_role(target["name"], new)
        msg.update(err or f"{target['name']} is now {new}.")
        self.reload()

    @on(Button.Pressed, "#remove")
    @work
    async def _remove(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        msg = self.query_one("#people-msg", Label)
        target = self._selected()
        if target is None:
            return
        if target["name"] == self.app.who:  # type: ignore[attr-defined]
            msg.update("You cannot remove yourself.")
            return
        if target["role"] == "admin" and svc.tokens.admin_count() <= 1:
            msg.update("There must be at least one admin.")
            return
        ok = await self.app.push_screen_wait(ConfirmModal(f"Remove {target['name']} and end their connected assistants?"))
        if not ok:
            return
        svc.sessions.revoke_person(target["name"])
        svc.oauth.revoke(target["name"])
        svc.tokens.revoke(target["name"])
        svc.writer.audit(CONFIRM_PAGE, "remove_person", None, "ok", f"{self.app.who} removed {target['name']}")  # type: ignore[attr-defined]
        msg.update(f"Removed {target['name']}.")
        self.reload()

    @on(Button.Pressed, "#reset")
    @work
    async def _reset(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        msg = self.query_one("#people-msg", Label)
        target = self._selected()
        if target is None:
            return
        phrase = await self.app.push_screen_wait(
            ResetPassphraseModal(f"{target['name']} <{target['email']}>", svc.tokens.MIN_PASSPHRASE))
        if phrase is None:
            return
        err = svc.tokens.set_passphrase(target["name"], phrase)
        if err:
            msg.update(err)
            return
        svc.sessions.revoke_person(target["name"])
        svc.oauth.revoke(target["name"])
        svc.writer.audit(CONFIRM_PAGE, "reset_passphrase", None, "ok", f"{self.app.who} reset {target['name']}")  # type: ignore[attr-defined]
        msg.update(f"Done. {target['name']}'s old sessions and connected assistants were ended.")
        self.reload()


class InvitesPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield DataTable(id="invites-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("New invite link", id="new", variant="primary")
            yield Button("End selected", id="end", variant="error")
        yield Label("", id="invites-msg", classes="msg")

    def on_mount(self) -> None:
        self.query_one("#invites-table", DataTable).add_columns("ID", "By", "Uses", "Expires", "Status")
        self.reload()

    def reload(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#invites-table", DataTable)
        kept = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value if t.row_count else None
        t.clear()
        for r in svc.invites.list():
            state = "active" if r["live"] else ("ended" if r["revoked"] else "expired/full")
            t.add_row(r["id"], r["by"], f"{r['uses']}/{r['max_uses']}", _date(r["expires"]), state, key=r["id"])
        if kept is not None and t.row_count:
            try:
                t.cursor_coordinate = Coordinate(row=t.get_row_index(kept), column=0)
            except Exception:
                pass

    @on(Button.Pressed, "#new")
    @work
    async def _new(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        result = await self.app.push_screen_wait(NewInviteModal())
        if result is None:
            return
        days, uses = result
        link, _ = svc.make_invite(self.app.who, days, uses)  # type: ignore[attr-defined]
        self.query_one("#invites-msg", Label).update(f"Send this link to your colleague: {link}")
        self.reload()

    @on(Button.Pressed, "#end")
    def _end(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#invites-table", DataTable)
        msg = self.query_one("#invites-msg", Label)
        if t.row_count == 0:
            return
        iid = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
        msg.update("Ended." if svc.invites.revoke(iid) else "That link was already ended.")
        self.reload()


class ConnectorsPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield DataTable(id="connectors-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("End all of the selected person's connections", id="revoke", variant="error")
        yield Label("", id="connectors-msg", classes="msg")

    def on_mount(self) -> None:
        self.query_one("#connectors-table", DataTable).add_columns("Person", "Assistant", "Status")
        self.reload()

    def reload(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#connectors-table", DataTable)
        kept = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value if t.row_count else None
        t.clear()
        rows = svc.oauth.list()
        for i, r in enumerate(rows):
            t.add_row(r["name"], r["client"], "ended" if r["revoked"] else "active", key=str(i))
        if not rows:
            self.query_one("#connectors-msg", Label).update("No assistant is connected yet.")
        elif kept is not None:
            try:
                t.cursor_coordinate = Coordinate(row=t.get_row_index(kept), column=0)
            except Exception:
                pass

    @on(Button.Pressed, "#revoke")
    def _revoke(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#connectors-table", DataTable)
        msg = self.query_one("#connectors-msg", Label)
        if t.row_count == 0:
            return
        rows = svc.oauth.list()
        idx = int(t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value)
        person = rows[idx]["name"]
        svc.oauth.revoke(person)
        msg.update(f"Ended {person}'s connected assistants.")
        self.reload()


class StatusPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Static(id="status-text")

    def on_mount(self) -> None:
        self.reload()

    def reload(self) -> None:
        import os
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        st = svc.index.stats(LOCAL_ADMIN)
        people = len([t for t in svc.tokens.list() if t.get("email")])
        text = f"address: {svc.base_url()}\npeople: {people}\nnotes: {st.get('notes', '?')}\nedges: {st.get('edges', '?')}"
        if os.environ.get("MEMSERV_MANAGED_INTEREST", "").strip().lower() == "yes":
            text += "\nmanaged service: interest noted at setup (no signup exists yet)"
        self.query_one("#status-text", Static).update(text)


class RetiredNotesPanel(Vertical):
    """Notes an agent has flagged by retiring them: the candidates for a human's hard-delete review."""

    def compose(self) -> ComposeResult:
        yield DataTable(id="retired-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("Permanently delete", id="hard-delete", variant="error")
        yield Label("", id="retired-msg", classes="msg")

    def on_mount(self) -> None:
        self.query_one("#retired-table", DataTable).add_columns("Path", "Business", "Status", "Date")
        self.reload()

    def reload(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#retired-table", DataTable)
        kept = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value if t.row_count else None
        t.clear()
        rows = svc.retired_notes(LOCAL_ADMIN)
        for r in rows:
            t.add_row(r["path"], r["business"], r["status"], r["date"], key=r["path"])
        msg = self.query_one("#retired-msg", Label)
        if not rows:
            msg.update("No retired notes.")
        elif kept is not None:
            try:
                t.cursor_coordinate = Coordinate(row=t.get_row_index(kept), column=0)
            except Exception:
                pass

    @on(Button.Pressed, "#hard-delete")
    @work
    async def _hard_delete(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#retired-table", DataTable)
        msg = self.query_one("#retired-msg", Label)
        if t.row_count == 0:
            return
        path = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
        ok = await self.app.push_screen_wait(
            ConfirmModal(f"Permanently delete {path!r}? It stays in the store's git history, but no agent or "
                         "search will ever see it again."))
        if not ok:
            return
        res = svc.remove_note(LOCAL_ADMIN, path, self.app.who)  # type: ignore[attr-defined]
        msg.update(f"Deleted {path!r} (committed: {res['committed']}).")
        self.reload()


class UpdatePanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Static(id="update-text")
        with Horizontal(classes="panel-actions"):
            yield Button("Check for updates", id="check")
            yield Button("Pull and reinstall", id="apply", variant="primary")
        yield Label("", id="update-msg", classes="msg")

    def on_mount(self) -> None:
        self.reload()

    def reload(self) -> None:
        self.query_one("#update-text", Static).update("Press \"Check for updates\" to compare against origin/main.")

    @on(Button.Pressed, "#check")
    def _check(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        res = svc.check_update(LOCAL_ADMIN)
        text = self.query_one("#update-text", Static)
        if not res.get("checked"):
            text.update(f"Could not check for updates: {res.get('reason', 'unknown reason')}")
        elif res["behind"] == 0:
            text.update(f"Up to date ({res['source']}).")
        else:
            text.update(f"{res['behind']} commit(s) behind origin/main ({res['source']}).")

    @on(Button.Pressed, "#apply")
    @work
    async def _apply(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        msg = self.query_one("#update-msg", Label)
        ok = await self.app.push_screen_wait(ConfirmModal("Pull the latest commit and reinstall memserv now?"))
        if not ok:
            return
        res = svc.apply_update(LOCAL_ADMIN)
        if res.get("updated"):
            note = res.get("restart_hint") or ("Restart requested automatically; check Status in a few seconds "
                                               "to confirm it came back up." if res.get("restart_requested") else "")
            msg.update("Updated. " + note)
        else:
            msg.update(f"Update failed: {res.get('reason', 'unknown reason')}")


class SessionsPanel(Vertical):
    """Undo the notes a past session wrote: pick a session, review what it touched, revert all or some of it."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._session_path: str | None = None
        self._skip: set[str] = set()

    def compose(self) -> ComposeResult:
        yield DataTable(id="sessions-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("Review", id="review-session")
        yield Label("Notes this session wrote:", classes="hint")
        yield DataTable(id="session-notes-table", cursor_type="row")
        with Horizontal(classes="panel-actions"):
            yield Button("Toggle skip", id="toggle-skip")
            yield Button("Revert", id="revert-session", variant="error")
        yield Label("", id="sessions-msg", classes="msg")

    def on_mount(self) -> None:
        self.query_one("#sessions-table", DataTable).add_columns("Session", "Business")
        self.query_one("#session-notes-table", DataTable).add_columns("Note", "Skip?")
        self.reload()

    def reload(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#sessions-table", DataTable)
        t.clear()
        rows = sorted(svc.list_notes(LOCAL_ADMIN, prefix="00 OS/04 Sessions/", type="log"),
                     key=lambda r: r["path"], reverse=True)
        for r in rows[:50]:
            t.add_row(r["title"], r["business"], key=r["path"])
        self._session_path, self._skip = None, set()
        self._reload_notes([])

    def _reload_notes(self, content: list[dict]) -> None:
        nt = self.query_one("#session-notes-table", DataTable)
        nt.clear()
        for c in content:
            nt.add_row(c["path"], "yes" if c["path"] in self._skip else "", key=c["path"])

    @on(Button.Pressed, "#review-session")
    def _pick_session(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        t = self.query_one("#sessions-table", DataTable)
        msg = self.query_one("#sessions-msg", Label)
        if t.row_count == 0:
            return
        self._session_path = t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
        self._skip = set()
        try:
            info = svc.session_commits(LOCAL_ADMIN, self._session_path)
        except WriteError as e:
            msg.update(str(e))
            self._reload_notes([])
            return
        self._content = info["content"]
        self._reload_notes(self._content)
        msg.update("Nothing to revert for this session." if not self._content else "")

    @on(Button.Pressed, "#toggle-skip")
    def _toggle_skip(self) -> None:
        nt = self.query_one("#session-notes-table", DataTable)
        if nt.row_count == 0:
            return
        path = nt.coordinate_to_cell_key(nt.cursor_coordinate).row_key.value
        self._skip ^= {path}
        self._reload_notes(getattr(self, "_content", []))

    @on(Button.Pressed, "#revert-session")
    @work
    async def _revert(self) -> None:
        svc: MemoryService = self.app.svc  # type: ignore[attr-defined]
        msg = self.query_one("#sessions-msg", Label)
        if not self._session_path or not getattr(self, "_content", []):
            return
        n = len(self._content) - len(self._skip)
        ok = await self.app.push_screen_wait(ConfirmModal(f"Revert {n} note(s) from this session?"))
        if not ok:
            return
        res = svc.revert_session(LOCAL_ADMIN, self._session_path, self.app.who, self._skip)  # type: ignore[attr-defined]
        if res.get("reverted"):
            msg.update(f"Reverted {len(res['reverted'])} note(s). Session log retired: {res['retired_log']}.")
        else:
            msg.update(f"Nothing was changed: {res.get('reason', 'unknown reason')}")
        self.reload()


NAV = (("people", "People", PeoplePanel), ("invites", "Invite links", InvitesPanel),
       ("connectors", "Connected assistants", ConnectorsPanel), ("status", "Status", StatusPanel),
       ("retired", "Retired notes", RetiredNotesPanel), ("updates", "Updates", UpdatePanel),
       ("sessions", "Sessions", SessionsPanel))


class DashboardScreen(Screen):
    BINDINGS = [Binding("q", "quit_app", "Quit"),
                *[Binding(str(i + 1), f"show('{key}')", label, show=False) for i, (key, label, _) in enumerate(NAV)]]

    def compose(self) -> ComposeResult:
        yield TopBar(who=getattr(self.app, "who", ""))
        with Horizontal(id="dashboard"):
            yield ListView(*(ListItem(Label(label), id=f"nav-{key}") for key, label, _ in NAV), id="sidebar")
            with ContentSwitcher(initial=NAV[0][0], id="content"):
                for key, _, cls in NAV:
                    yield cls(id=key)
        yield Static(f"Questions or issues: {SUPPORT_EMAIL}", id="support-footer")
        yield Footer()

    def action_show(self, key: str) -> None:
        self.query_one("#content", ContentSwitcher).current = key
        self.query_one(f"#{key}", Vertical).reload()  # type: ignore[attr-defined]

    @on(ListView.Selected, "#sidebar")
    def _nav(self, event: ListView.Selected) -> None:
        key = (event.item.id or "").removeprefix("nav-")
        if key:
            self.action_show(key)

    def action_quit_app(self) -> None:
        self.app.exit()


class MemservAdminApp(App):
    CSS = CSS
    TITLE = BRAND

    def __init__(self, svc: MemoryService) -> None:
        super().__init__()
        self.svc = svc
        self.who = ""

    def on_mount(self) -> None:
        self.push_screen(CreateAdminScreen() if self.svc.tokens.admin_count() == 0 else LoginScreen())


def run_tui(svc: MemoryService) -> int:
    MemservAdminApp(svc).run()
    return 0
