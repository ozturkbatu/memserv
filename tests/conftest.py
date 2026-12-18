import subprocess
from pathlib import Path

import pytest

from memserv.service import MemoryService, Settings

NOTES = {
    "CLAUDE.md": "# Vault rules\n\nAlways search first.\n",
    "00 OS/MOC - Vault Index.md": "---\nbusiness: shared\ntype: moc\nstatus: active\ndate: 2026-12-01\n---\n# Vault Index\n\nSee [[01 Marketitive/MOC - Marketitive]] and [[98 Administrative/01 Projects/Watchdog Agent]].\n",
    "01 Marketitive/MOC - Marketitive.md": "---\nbusiness: marketitive\ntype: moc\nstatus: active\ndate: 2026-11-15\n---\n# Marketitive\n\nHamburg AI consultancy. Client: [[01 Marketitive/03 Clients/Fixit/Fixit]].\n",
    "01 Marketitive/03 Clients/Fixit/Fixit.md": "---\nbusiness: marketitive\ntype: client\nstatus: active\ndate: 2026-11-20\nstage: delivery\nindustry: retail\ncontact: Ansprechpartner\n---\n# Fixit\n\nFirst client. AI-Integration Gruppe 1 und 3. Entscheidung: Fahrplan im Dezember.\n",
    "98 Administrative/01 Projects/Watchdog Agent.md": "---\nbusiness: administrative\ntype: project\nstatus: active\ndate: 2026-11-22\nproject: \"[[98 Administrative/01 Projects/Memory Service]]\"\n---\n# Watchdog Agent\n\nRuns on serverbox in a Docker sandbox. Vault is mounted read-only.\n",
    "98 Administrative/01 Projects/Memory Service.md": "---\nbusiness: administrative\ntype: project\nstatus: draft\ndate: 2026-12-16\n---\n# Memory Service\n\nHarness-agnostic memory over MCP. Replaces the Obsidian vault. Uses Tailscale only.\n",
    "98 Administrative/01 Projects/Old Plan.md": "---\nbusiness: administrative\ntype: project\nstatus: superseded\ndate: 2026-09-01\nsuperseded_by: \"[[98 Administrative/01 Projects/Memory Service]]\"\n---\n# Old Plan\n\nThe old plan used GitHub sync for memory. Retired.\n",
    "97 Personal/Private Thing.md": "---\nbusiness: personal\ntype: resource\nstatus: active\ndate: 2026-12-02\nvisibility: private\n---\n# Private Thing\n\nThe quarterly anniversary surprise plan.\n",
    "00 OS/04 Sessions/2026-12-01 - shared - noisy log [abcd1234].md": "---\nbusiness: shared\ntype: log\nstatus: done\ndate: 2026-12-01\n---\n# noisy log\n\nWatchdog Docker sandbox memory service discussion mentioned many times: Watchdog Watchdog Watchdog.\n",
    "Notes/Türkçe Not.md": "---\nbusiness: personal\ntype: resource\nstatus: active\ndate: 2026-12-03\n---\n# Türkçe Not\n\nİstanbul'daki toplantı kararı: şirket kuruluşu ertelendi.\n",
    ".obsidian/hidden.md": "# hidden\n",
}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    for rel, text in NOTES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], check=True)
    return root


@pytest.fixture
def svc(vault: Path, tmp_path: Path) -> MemoryService:
    s = MemoryService(Settings(vault=vault, state=tmp_path / "state"))
    s.index.sync(force=True)
    return s
