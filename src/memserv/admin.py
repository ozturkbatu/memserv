"""Terminal control panel for admins: `memserv admin`. Sign in with your email and passphrase; no browser needed."""
from __future__ import annotations

import getpass
import time
from typing import Callable

from .auth import LOCAL_ADMIN
from .service import CONFIRM_PAGE, SUPPORT_EMAIL, MemoryService
from .write import WriteError


def _date(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def create_first_admin(svc: MemoryService, ask: Callable[[str], str], secret: Callable[[str], str], say=print,
                        tries: int = 3) -> str | None:
    """Create the first admin from the terminal. Returns the new person's name, or None when cancelled."""
    say("No admin exists yet. Let's create the first one (this is usually the owner of the company).")
    name = ask("Name: ").strip()
    email = ask("Email: ").strip()
    say("Nothing you type for the passphrase will appear on screen (no dots, nothing) — that is normal. "
        "Type it, then press enter.")
    for attempt in range(1, tries + 1):
        p1 = secret(f"Passphrase (at least {svc.tokens.MIN_PASSPHRASE} characters, a short sentence works well): ")
        p2 = secret("Type it once more: ")
        if not p1:
            say("Nothing came through. Make sure this terminal has focus, then type a passphrase and press enter.")
        elif p1 != p2:
            say("The two did not match.")
        else:
            err = svc.tokens.add_person(name, email, p1, "admin", ("**",), ("**",), "private")
            if err is None:
                person = svc.tokens.find_person(email)["name"]
                say(f"Admin {person} created. Remember the passphrase: it cannot be shown again.")
                return person
            say(err)
        if attempt < tries:
            say(f"Let's try again ({tries - attempt} attempt{'s' if tries - attempt != 1 else ''} left).")
    say("Stopped after a few tries. Nothing was created. Run this again when ready.")
    return None


def run(svc: MemoryService, ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass, say=print,
        reset_passphrase_for: str | None = None) -> int:
    if svc.tokens.admin_count() == 0:
        if create_first_admin(svc, ask, secret, say) is None:
            return 1
    for attempt in range(3):
        who = svc.tokens.verify_login(ask("Admin email: ").strip(), secret("Passphrase: "))
        if who and svc.tokens.role_of(who) == "admin":
            break
        say("That email or passphrase was not recognised, or the person is not an admin.")
        time.sleep(1)
    else:
        return 1
    say(f"\nSigned in as {who}.")
    if reset_passphrase_for:
        return 0 if _reset_passphrase(svc, who, reset_passphrase_for, ask, secret, say) else 1
    while True:
        say("\n  1  People        2  Invite links        3  Connected assistants        4  Status        "
            "5  Reset a passphrase        6  Retired notes        7  Check for updates        8  Sessions        q  Quit")
        say(f"  Questions or issues: {SUPPORT_EMAIL}")
        choice = ask("> ").strip().lower()
        if choice in ("q", "quit", ""):
            return 0
        if choice == "1":
            _people(svc, who, ask, say)
        elif choice == "2":
            _invites(svc, who, ask, say)
        elif choice == "3":
            _connectors(svc, ask, say)
        elif choice == "4":
            _status(svc, say)
        elif choice == "5":
            target = ask("Email of the person whose passphrase you are resetting: ").strip()
            _reset_passphrase(svc, who, target, ask, secret, say)
        elif choice == "6":
            _retired_notes(svc, who, ask, say)
        elif choice == "7":
            _updates(svc, ask, say)
        elif choice == "8":
            _sessions(svc, who, ask, say)


def _people(svc, me, ask, say):
    people = [t for t in svc.tokens.list() if t.get("email")]
    if not people:
        say("Nobody has joined yet.")
    for i, t in enumerate(people, 1):
        say(f"  {i}. {t['name']}  <{t['email']}>  {t['role']}  {'can sign in' if t['has_passphrase'] else 'no passphrase'}")
    say("  r <n or email>: make admin/user   x <n or email>: remove access   enter: back")
    cmd = ask("> ").split(maxsplit=1)
    if not cmd:
        return
    if len(cmd) != 2 or cmd[0] not in ("r", "x"):
        say("Type r or x, then the number shown or the person's email, for example: x 2")
        return
    ref = cmd[1].strip().strip("<>").lower()
    if ref.isdigit() and 1 <= int(ref) <= len(people):
        target = people[int(ref) - 1]
    else:
        target = next((t for t in people if t["email"].lower() == ref or t["name"].lower() == ref), None)
    if target is None:
        say(f"No person matches {cmd[1]!r}. Use the number shown on the left, or the exact email.")
        return
    if cmd[0] == "r":
        new = "user" if target["role"] == "admin" else "admin"
        err = svc.tokens.set_role(target["name"], new)
        say(err or f"{target['name']} is now {new}.")
    elif cmd[0] == "x":
        if target["name"] == me:
            say("You cannot remove yourself.")
            return
        if target["role"] == "admin" and svc.tokens.admin_count() <= 1:
            say("There must be at least one admin.")
            return
        if ask(f"Remove {target['name']} and end all their connected assistants? Type yes: ").strip().lower() != "yes":
            return
        svc.sessions.revoke_person(target["name"])
        svc.oauth.revoke(target["name"])
        svc.tokens.revoke(target["name"])
        svc.writer.audit(CONFIRM_PAGE, "remove_person", None, "ok", f"{me} removed {target['name']}")
        say("Removed.")


def _invites(svc, me, ask, say):
    rows = svc.invites.list()
    for r in rows:
        state = "active" if r["live"] else ("ended" if r["revoked"] else "expired/full")
        say(f"  {r['id']}  by {r['by']}  {r['uses']}/{r['max_uses']} used  until {_date(r['expires'])}  {state}")
    if not rows:
        say("No invite links yet.")
    say("  n: new link   e <id>: end a link   enter: back")
    cmd = ask("> ").split()
    if cmd[:1] == ["n"]:
        days = ask("Valid for how many days? [7] ").strip() or "7"
        uses = ask("How many people may join with it? [25] ").strip() or "25"
        link, _ = svc.make_invite(me, int(days) if days.isdigit() else 7, int(uses) if uses.isdigit() else 25)
        say(f"\nSend this link to your colleagues:\n  {link}")
    elif cmd[:1] == ["e"] and len(cmd) == 2:
        say("Ended." if svc.invites.revoke(cmd[1]) else "No such active link.")


def _connectors(svc, ask, say):
    rows = svc.oauth.list()
    if not rows:
        say("No assistant is connected yet.")
    for r in rows:
        say(f"  {r['name']}  via {r['client']}  {'ended' if r['revoked'] else 'active'}")
    cmd = ask("end all of a person's connections: name (enter: back) > ").strip()
    if cmd:
        svc.oauth.revoke(cmd)
        say("Done.")


def _status(svc, say):
    import os
    say(f"  address: {svc.base_url()}")
    st = svc.index.stats(LOCAL_ADMIN)
    say(f"  people: {len([t for t in svc.tokens.list() if t.get('email')])}   notes: {st.get('notes', st.get('total', '?'))}")
    if os.environ.get("MEMSERV_MANAGED_INTEREST", "").strip().lower() == "yes":
        say("  managed service: interest noted at setup (no signup exists yet)")


def _retired_notes(svc, me, ask, say):
    """Review notes an agent has flagged by retiring them, and permanently remove one if it truly should go."""
    rows = svc.retired_notes(LOCAL_ADMIN)
    if not rows:
        say("No retired notes.")
        return
    for i, r in enumerate(rows, 1):
        say(f"  {i}. {r['path']}  ({r['business']}, {r['status']}, {r['date']})")
    say("  d <n>: permanently delete   enter: back")
    cmd = ask("> ").split(maxsplit=1)
    if cmd[:1] != ["d"] or len(cmd) != 2 or not cmd[1].isdigit() or not (1 <= int(cmd[1]) <= len(rows)):
        return
    target = rows[int(cmd[1]) - 1]
    say(f"This permanently deletes {target['path']!r} from the live store. It stays in the store's git history, "
        "but no agent or search will ever see it again.")
    if ask("Type yes to delete it: ").strip().lower() != "yes":
        return
    res = svc.remove_note(LOCAL_ADMIN, target["path"], me)
    say(f"Deleted. (committed: {res['committed']})")


def _updates(svc, ask, say):
    res = svc.check_update(LOCAL_ADMIN)
    if not res.get("checked"):
        say(f"Could not check for updates: {res.get('reason', 'unknown reason')}")
        return
    if res["behind"] == 0:
        say("Up to date.")
        return
    say(f"{res['behind']} commit(s) behind origin/main ({res['source']}).")
    if ask("Pull and reinstall now? Type yes: ").strip().lower() != "yes":
        return
    out = svc.apply_update(LOCAL_ADMIN)
    if out.get("updated"):
        note = out.get("restart_hint") or ("Restart requested automatically; check `memserv admin` status in a "
                                           "few seconds to confirm it came back up." if out.get("restart_requested")
                                           else "")
        say("Updated. " + note)
    else:
        say(f"Update failed: {out.get('reason', 'unknown reason')}")


def _sessions(svc, me, ask, say):
    """Undo the notes a past session wrote, a whole session or just specific notes within it."""
    rows = sorted(svc.list_notes(LOCAL_ADMIN, prefix="00 OS/04 Sessions/", type="log"),
                  key=lambda n: n["path"], reverse=True)
    if not rows:
        say("No sessions.")
        return
    for i, r in enumerate(rows[:30], 1):
        say(f"  {i}. {r['title']}  ({r['business']})")
    say("  enter a number to review it, or press enter to go back")
    cmd = ask("> ").strip()
    if not cmd.isdigit() or not (1 <= int(cmd) <= len(rows[:30])):
        return
    session = rows[int(cmd) - 1]
    try:
        info = svc.session_commits(LOCAL_ADMIN, session["path"])
    except WriteError as e:
        say(str(e))
        return
    if not info["content"]:
        say("This session's commit history has nothing identifiable to revert (too old, or not found).")
        return
    for i, c in enumerate(info["content"], 1):
        say(f"  {i}. {c['path']}")
    say(f"  This would undo {len(info['content'])} note(s) above and retire the session log.")
    say("  Type numbers to leave OUT of the revert (space separated), or press enter to revert all of them: ")
    exclude = ask("> ").split()
    if any(not x.isdigit() or not (1 <= int(x) <= len(info["content"])) for x in exclude):
        say("Numbers only, matching what's shown above. Nothing changed.")
        return
    skip = {info["content"][int(x) - 1]["path"] for x in exclude}
    if ask(f"Revert {len(info['content']) - len(skip)} note(s)? Type yes: ").strip().lower() != "yes":
        return
    res = svc.revert_session(LOCAL_ADMIN, session["path"], me, skip_paths=skip)
    if res.get("reverted"):
        say(f"Reverted: {', '.join(res['reverted'])}. Session log retired: {res['retired_log']}.")
    else:
        say(f"Nothing was changed: {res.get('reason', 'unknown reason')}")


def _reset_passphrase(svc: MemoryService, me: str, identifier: str, ask, secret, say) -> bool:
    """An admin sets a new passphrase for someone who lost theirs. Ends their signed-in browser sessions and
    connected assistants, since those were approved with the old one."""
    rec = svc.tokens.find_person(identifier)
    if rec is None:
        say(f"No person found for {identifier!r}.")
        return False
    if ask(f"Set a new passphrase for {rec['name']} <{rec.get('email', '')}>? Type yes: ").strip().lower() != "yes":
        return False
    p1 = secret(f"New passphrase for {rec['name']} (at least {svc.tokens.MIN_PASSPHRASE} characters): ")
    p2 = secret("Type it once more: ")
    if p1 != p2:
        say("The two passphrases are not the same. Nothing was changed.")
        return False
    err = svc.tokens.set_passphrase(rec["name"], p1)
    if err:
        say(err)
        return False
    svc.sessions.revoke_person(rec["name"])
    svc.oauth.revoke(rec["name"])
    svc.writer.audit(CONFIRM_PAGE, "reset_passphrase", None, "ok", f"{me} reset the passphrase for {rec['name']}")
    say(f"Done. {rec['name']} signs in with the new passphrase; their old browser sessions and connected assistants were ended.")
    return True
