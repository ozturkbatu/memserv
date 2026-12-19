"""`memserv init`: guided setup of one instance on this machine (a VPS, a Mac mini, any always-on computer).

It creates the store and settings, the first admin, and (optionally) hands a Cloudflare tunnel token to cloudflared
so the instance gets its public address. It touches nothing outside the data folder except the tunnel service,
and only after the person says yes."""
from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .admin import create_first_admin
from .auth import random_passphrase
from .service import SUPPORT_EMAIL, SUPPORT_NAME

HOST_RE = re.compile(r"^(?=.{4,100}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-=.]{40,2000}$")


def env_text(data: Path, port: int, host: str, source: Path | None = None) -> str:
    hosts = [f"127.0.0.1:{port}", f"localhost:{port}"] + ([host] if host else [])
    lines = [f"MEMSERV_VAULT={data}/store", f"MEMSERV_STATE={data}/state", "MEMSERV_BIND=127.0.0.1", f"MEMSERV_PORT={port}",
             f"MEMSERV_ALLOWED_HOSTS={','.join(hosts)}"]
    if host:
        lines.append(f"MEMSERV_PUBLIC_URL=https://{host}")
    if source:
        lines.append(f"MEMSERV_SOURCE={source}")
        lines.append(f"MEMSERV_PYTHON={sys.executable}")
    return "\n".join(lines) + "\n"


def _detect_source_checkout() -> Path | None:
    """Best-effort: `memserv init` is usually run from the git clone (`git clone ... && cd memserv && ... &&
    memserv init`), so the self-update feature records that directory now, while it is known, rather than
    guessing later from the installed package's own location (which, once installed, no longer points back
    at the checkout it came from)."""
    cwd = Path.cwd()
    if (cwd / ".git").is_dir() and (cwd / "pyproject.toml").is_file():
        try:
            if 'name = "memserv"' in (cwd / "pyproject.toml").read_text(encoding="utf-8"):
                return cwd
        except OSError:
            return None
    return None


POLICY = """# Settings for this company's memory. Safe defaults for a business that works through ChatGPT or Claude.
pii_guard = true            # refuse IBANs, card numbers and tax ids in notes; no personal data belongs here

[roles.user]                # what a normal team member may write (admins may write everywhere)
read = ["**"]
write = ["Agent Output/**", "Decisions/**", "00 OS/04 Sessions/**"]
"""

SYSTEMD = """[Unit]
Description=memserv company memory
After=network-online.target

[Service]
EnvironmentFile={data}/memserv.env
ExecStart={exe} serve
Restart=on-failure
User={user}

[Install]
WantedBy=multi-user.target
"""

TUNNEL_SYSTEMD = """[Unit]
Description=memserv tunnel for {host}
After=network-online.target

[Service]
EnvironmentFile={envfile}
ExecStart=cloudflared --no-autoupdate tunnel run
Restart=on-failure
User={user}

[Install]
WantedBy=multi-user.target
"""

LAUNCHD = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.memserv.server</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string><string>set -a; . {data}/memserv.env; exec {exe} serve</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>
"""


def install_tunnel(token: str, host: str, slug: str, data: Path, say, run_cmd) -> None:
    """Make `host` reachable. Tries cloudflared's single shared service first; if this machine already
    runs one for something else, installs a second, separately named service instead, so the other
    tunnel is never touched."""
    r = run_cmd(["cloudflared", "service", "install", token], check=False, capture_output=True, text=True)
    if getattr(r, "returncode", 1) == 0:
        say("Tunnel service installed.")
        return
    say(getattr(r, "stderr", "") or "cloudflared reported a problem.")
    if sys.platform == "darwin" or "already installed" not in (getattr(r, "stderr", "") or ""):
        say("`cloudflared service install <token>` can be run by hand once the problem above is fixed.")
        return
    say(f"\nA cloudflared service already runs on this machine for something else, so {host} gets its own,")
    say("separately named one instead; the other tunnel is left exactly as it was.")
    envfile = data / "cloudflared.env"
    envfile.write_text(f"TUNNEL_TOKEN={token}\n")
    os.chmod(envfile, 0o600)
    unit_name = f"cloudflared-{slug}.service"
    unit = data / unit_name
    unit.write_text(TUNNEL_SYSTEMD.format(host=host, envfile=envfile, user=getpass.getuser()))
    installed = run_cmd(["cp", str(unit), f"/etc/systemd/system/{unit_name}"], check=False)
    if getattr(installed, "returncode", 1) == 0:
        run_cmd(["systemctl", "daemon-reload"], check=False)
        r2 = run_cmd(["systemctl", "enable", "--now", unit_name], check=False)
        say("Tunnel service installed." if getattr(r2, "returncode", 1) == 0 else
            f"Could not enable it automatically; run: sudo systemctl enable --now {unit_name}")
    else:
        say(f"Could not install it automatically; run: sudo cp {unit} /etc/systemd/system/ && "
            f"sudo systemctl enable --now {unit_name}")


def grant_restart_sudo(user: str, say, run_cmd) -> bool:
    """Let the service user run exactly `systemctl restart memserv` without a password, nothing else,
    so an approved automatic update can finish without anyone typing a sudo password. Linux only;
    validates with `visudo` before touching the live sudoers config, and never guesses past a failure."""
    if not sys.platform.startswith("linux"):
        say("Automatic restart after an update isn't available on this platform yet; you'll restart it by hand.")
        return False
    systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
    if not shutil.which("visudo"):
        say("`visudo` isn't available, so this can't be set up safely automatically. To grant it yourself, add a "
            f"file to /etc/sudoers.d/ containing:\n  {user} ALL=(root) NOPASSWD: {systemctl} restart memserv")
        return False
    line = f"{user} ALL=(root) NOPASSWD: {systemctl} restart memserv\n"
    tmp = Path(f"/tmp/.memserv-sudoers-{os.getpid()}")
    tmp.write_text(line)
    os.chmod(tmp, 0o440)
    valid = run_cmd(["visudo", "-c", "-f", str(tmp)], capture_output=True, text=True, check=False)
    if getattr(valid, "returncode", 1) != 0:
        tmp.unlink(missing_ok=True)
        say("That permission line failed validation, so nothing was changed. You can add it yourself to "
            f"/etc/sudoers.d/:\n  {line.strip()}")
        return False
    moved = run_cmd(["cp", str(tmp), "/etc/sudoers.d/memserv-update"], check=False)
    tmp.unlink(missing_ok=True)
    if getattr(moved, "returncode", 1) != 0:
        say("Could not write it automatically (this needs root). Add it yourself to /etc/sudoers.d/:\n"
            f"  {line.strip()}")
        return False
    run_cmd(["chmod", "440", "/etc/sudoers.d/memserv-update"], check=False)
    say("Granted: this account may restart the memserv service, and nothing else, without a password.")
    return True


def run(ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass, say=print,
        data_dir: str | None = None, run_cmd=subprocess.run) -> int:
    say("memserv setup. It takes about five minutes and you can stop at any time.\n")
    data = Path(data_dir or ask("Where should the company memory live? [~/memserv-data] ").strip() or "~/memserv-data").expanduser().resolve()
    resuming = (data / "memserv.env").exists()
    if resuming:
        os.environ.update({"MEMSERV_VAULT": str(data / "store"), "MEMSERV_STATE": str(data / "state")})
        from .service import MemoryService, Settings
        probe = MemoryService(Settings.from_env())
        if probe.tokens.admin_count() > 0:
            say(f"{data} is already set up. Use `memserv admin` to manage it.")
            return 1
        say(f"\n{data} was started before but has no admin yet. Picking up where that left off.\n")
    OWN_FILES = {"store", "state", "memserv.env", "memserv.service", "com.memserv.server.plist"}
    if data.exists() and any(p.name not in OWN_FILES and not p.name.startswith(".") for p in data.iterdir()):
        say(f"\n{data} already has files in it that are not memserv's. To keep memserv's files separate from yours,")
        say("pick an empty or new folder instead, for example ~/memserv-data, and run `memserv init` again.")
        return 1
    company = ask("Company name (for example Acme GmbH): ").strip()
    slug = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")
    if not slug:
        say("Please enter the company name.")
        return 1
    port_s = ask("Local port [47600] ").strip() or "47600"
    if not port_s.isdigit() or not 1024 <= int(port_s) <= 65535:
        say("The port must be a number between 1024 and 65535.")
        return 1
    port = int(port_s)

    say("\nPublic address: ChatGPT and Claude reach your memory through a Cloudflare tunnel.")
    say("In Cloudflare (Zero Trust > Networks > Tunnels) create a tunnel, add a public hostname such as memory.yourcompany.com")
    say(f"pointing to http://localhost:{port}, and copy the tunnel token. Leave this empty to set it up later.")
    host = ask("Public hostname (for example memory.yourcompany.com) [skip] ").strip().lower()
    if host and not HOST_RE.match(host):
        say("That does not look like a hostname. Run init again with something like memory.yourcompany.com.")
        return 1
    tunnel_token = ""
    if host:
        tunnel_token = secret("Tunnel token (hidden, not stored in the memory) [skip] ").strip()
        if tunnel_token and not TOKEN_RE.match(tunnel_token):
            say("That does not look like a Cloudflare tunnel token. Skipping the tunnel; nothing was made public.")
            tunnel_token = ""

    for sub in ("store", "state"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    os.chmod(data, 0o700)
    (data / "store").joinpath(".gitignore").write_text("")
    if shutil.which("git") and not (data / "store" / ".git").exists():
        run_cmd(["git", "-C", str(data / "store"), "init", "-q"], check=False)
    (data / "memserv.env").write_text(env_text(data, port, host, _detect_source_checkout()))
    os.chmod(data / "memserv.env", 0o600)
    (data / "state" / "policy.toml").write_text(f'businesses = ["{slug}"]\n' + POLICY)

    os.environ.update({"MEMSERV_VAULT": str(data / "store"), "MEMSERV_STATE": str(data / "state"), "MEMSERV_PORT": str(port)})
    from .service import MemoryService, Settings
    svc = MemoryService(Settings.from_env())
    if create_first_admin(svc, ask, secret, say) is None:
        say("Setup stopped before the admin was created. Run `memserv init` again.")
        return 1

    say(f"\nOptional: a {SUPPORT_NAME} account lets you get help from us if setup or anything else goes wrong.")
    say("We get no access unless you choose to share its passphrase with us yourself, and you can reset that")
    say("passphrase or remove the account at any time in `memserv admin`.")
    if ask("Add it now? Type yes, or press enter to skip: ").strip().lower() == "yes":
        phrase = random_passphrase()
        err = svc.tokens.add_person(SUPPORT_NAME, SUPPORT_EMAIL, phrase, "admin", ("**",), ("**",), "private")
        if err:
            say(err)
        else:
            say(f"\nCreated. If you ever want our help, email {SUPPORT_EMAIL} and share this passphrase when we ask for it:")
            say(f"  {phrase}")
            say("We do not store it anywhere ourselves at this step; keep it until you need it.")

    say("\nOptional: Marketitive is building a managed service where we handle this for you "
        "(no SSH access to your server; opt-in, paid). It would include automatic updates and up to two "
        "managed session-reverts a month handled by us. There is no signup yet.")
    if ask("Interested when it's ready? Type yes to note it, or press enter to skip: ").strip().lower() == "yes":
        with open(data / "memserv.env", "a", encoding="utf-8") as f:
            f.write("MEMSERV_MANAGED_INTEREST=yes\n")
        say("Noted (visible to you in `memserv admin` any time). We'll reach out when it's ready.")
        say(f"\nFor automatic updates to actually finish without anyone typing a password, this account "
            f"({getpass.getuser()}) would need one narrow, specific permission: restart the memserv service, "
            "and nothing else. Without it, an update still applies but waits for someone to restart it by hand.")
        if ask("Grant exactly that permission now? Type yes, or press enter to skip: ").strip().lower() == "yes":
            grant_restart_sudo(getpass.getuser(), say, run_cmd)

    exe = shutil.which("memserv") or f"{sys.executable} -m memserv.cli"
    unit = (data / ("com.memserv.server.plist" if sys.platform == "darwin" else "memserv.service"))
    unit.write_text((LAUNCHD if sys.platform == "darwin" else SYSTEMD).format(data=data, exe=exe, user=getpass.getuser()))

    say("\nTo keep memserv running (so it survives restarts):")
    if sys.platform == "darwin":
        say(f"  cp {unit} ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/{unit.name}")
    else:
        say(f"  sudo cp {unit} /etc/systemd/system/ && sudo systemctl enable --now memserv")
    if data == Path("~/memserv-data").expanduser():
        say(f"To try it now:  {exe} serve")
    else:
        say(f"To try it now:  MEMSERV_HOME={data} {exe} serve")

    if tunnel_token:
        if not shutil.which("cloudflared"):
            say("\ncloudflared is not installed. Install it first (https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/),")
            say("then run: cloudflared service install <your tunnel token>")
        elif ask(f"\nInstall the tunnel service now? This makes https://{host} reachable from the internet. Type yes: ").strip().lower() == "yes":
            install_tunnel(tunnel_token, host, slug, data, say, run_cmd)
        else:
            say("Tunnel not installed. Nothing is public yet.")
    elif host:
        say(f"\nNo tunnel token given, so https://{host} will not work until the tunnel is installed.")

    base = f"https://{host}" if host else f"http://127.0.0.1:{port}"
    say(f"\nDone. Connector address for ChatGPT or Claude: {base}/mcp")
    say("Next: start memserv, then open ChatGPT or Claude and add the connector with that address.")
    say("Manage people and invite links any time with: memserv admin")
    say(f"\nQuestions or issues: {SUPPORT_EMAIL}")
    return 0
