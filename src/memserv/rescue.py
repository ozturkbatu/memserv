"""`memserv rescue`: break-glass recovery when a client's admin(s) are locked out and ask for help.

This needs shell access to the machine running the instance (the same access that already lets anyone read or edit
its files directly) — there is no network-reachable way to call it, and it asks no passphrase of its own. It creates,
or resets, one ordinary admin account. That account is not special: it shows up in `memserv admin`'s people list and
in the token file exactly like any other admin, and the client can remove it once the recovery is done. Every use is
written to the instance's own audit log with the local machine user and host that ran it, so the client can see when
and by whom it was used if they look."""
from __future__ import annotations

import getpass
import socket
import time
from typing import Callable

from .auth import random_passphrase
from .service import CONFIRM_PAGE, MemoryService

def run(svc: MemoryService, email: str, name: str = "Marketitive Support",
        ask: Callable[[str], str] = input, say=print) -> int:
    rec = svc.tokens.find_person(email)
    who = f"{getpass.getuser()}@{socket.gethostname()}"
    say(f"This creates or resets one admin account ({email}) on this instance, to rescue a locked-out client.")
    say(f"It will be recorded in the instance's audit log as done by {who}, and will appear in `memserv admin` like any other admin.")
    if ask("Type yes to continue: ").strip().lower() != "yes":
        say("Stopped; nothing was changed.")
        return 1
    phrase = random_passphrase()
    if rec is None:
        err = svc.tokens.add_person(name, email, phrase, "admin", ("**",), ("**",), "private")
        action = "rescue_create"
    else:
        err = svc.tokens.set_passphrase(rec["name"], phrase)
        if err is None:
            svc.tokens.update(rec["name"], role="admin")
            svc.sessions.revoke_person(rec["name"])
            svc.oauth.revoke(rec["name"])
        action = "rescue_reset"
    if err:
        say(err)
        return 1
    person = svc.tokens.find_person(email)["name"]
    svc.writer.audit(CONFIRM_PAGE, action, None, "ok", f"{who} ran memserv rescue for {person} <{email}>")
    say(f"\nDone. Sign in at {svc.base_url()}/ui/company.html or in `memserv admin` as:")
    say(f"  email: {email}")
    say(f"  passphrase: {phrase}")
    say("\nThis passphrase is shown once and not stored anywhere by memserv. Use it, then either keep this account for")
    say("future rescues or remove it from `memserv admin` once the client is back in. Tell the client what you did.")
    return 0
