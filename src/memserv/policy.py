"""Policy: visibility defaults, ranking, protected paths. Loaded from policy.toml in the state dir."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

VISIBILITY_ORDER = {"public": 0, "internal": 1, "private": 2}

RETIRED_WORDS = (
    "superseded", "retired", "archived", "deprecated", "obsolete", "replaced",
    "arşiv", "eski", "emekli", "geçersiz",
)


@lru_cache(maxsize=512)
def _glob_re(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def match_glob(path: str, pattern: str) -> bool:
    return bool(_glob_re(pattern).match(path))


def match_any(path: str, patterns) -> bool:
    return any(match_glob(path, p) for p in patterns)


@dataclass
class Policy:
    default_visibility: str = "internal"
    visibility_rules: list[tuple[str, str]] = field(default_factory=list)
    exclude_dirs: tuple[str, ...] = (".git", ".obsidian", ".trash", "node_modules", ".agents")
    downrank: list[tuple[str, float]] = field(default_factory=lambda: [
        ("00 OS/04 Sessions/**", 0.4),
        ("99 Archive/**", 0.3),
    ])
    protected_write: list[str] = field(default_factory=lambda: [
        "CLAUDE.md", "AGENTS.md", "00 OS/02 Agent/**", "00 OS/06 Scripts/**",
    ])
    # Canonical notes outrank history logs. Applied to the search score by frontmatter type.
    type_factors: dict = field(default_factory=lambda: {
        "project": 1.15, "moc": 1.15, "client": 1.15, "decision": 1.15, "context": 1.1, "log": 0.8,
        "ontology": 1.15,
    })
    # Folder grouping for notes without a `business` in frontmatter: (path prefix, depth below the prefix).
    group_rules: list[tuple[str, int]] = field(default_factory=list)
    # Businesses besides the built-in ones that notes may be written for (clients, other companies).
    extra_businesses: tuple[str, ...] = ()
    # What people get by role. Admins read and write everywhere (protected paths excepted); users read everything and write
    # only where the instance allows. Set [roles.user] in policy.toml to change it.
    role_user_read: tuple[str, ...] = ("**",)
    role_user_write: tuple[str, ...] = ("Agent Output/**", "Decisions/**", "00 OS/04 Sessions/**")
    pii_guard: bool = False   # refuse IBANs, card numbers and tax ids in notes; warn about emails and phone numbers
    title_match_boost: float = 1.6
    git_commit: bool = True
    max_note_bytes: int = 200_000

    def visibility_for(self, path: str, frontmatter_value: str | None) -> str:
        v = (frontmatter_value or "").strip().lower()
        if v in VISIBILITY_ORDER:
            return v
        for glob, vis in self.visibility_rules:
            if match_glob(path, glob):
                return vis
        return self.default_visibility

    def group_for(self, path: str, frontmatter_value: str | None) -> str | None:
        """Business/group: frontmatter wins; otherwise the folder `depth` levels below a configured prefix."""
        if frontmatter_value:
            return frontmatter_value
        for prefix, depth in self.group_rules:
            pre = prefix.strip("/")
            rest = path[len(pre) + 1:] if pre and path.startswith(pre + "/") else (path if not pre else None)
            if rest is None:
                continue
            parts = rest.split("/")
            if len(parts) > depth:
                return parts[depth - 1].lower().replace(" ", "-")
        return None

    def rank_factor(self, path: str) -> float:
        for glob, factor in self.downrank:
            if match_glob(path, glob):
                return factor
        return 1.0

    def is_protected(self, path: str) -> bool:
        return match_any(path, self.protected_write)


def load_policy(state_dir: Path) -> Policy:
    p = Policy()
    f = state_dir / "policy.toml"
    if not f.exists():
        return p
    data = tomllib.loads(f.read_text(encoding="utf-8"))
    if "default_visibility" in data:
        p.default_visibility = data["default_visibility"]
    p.visibility_rules = [(r["glob"], r["visibility"]) for r in data.get("visibility_rules", [])]
    if "downrank" in data:
        p.downrank = [(r["glob"], float(r["factor"])) for r in data["downrank"]]
    if "protected_write" in data:
        p.protected_write = list(data["protected_write"])
    p.group_rules = [(r.get("prefix", ""), int(r.get("depth", 1))) for r in data.get("groups", [])]
    p.extra_businesses = tuple(str(b) for b in data.get("businesses", []))
    user = (data.get("roles") or {}).get("user") or {}
    if "read" in user:
        p.role_user_read = tuple(user["read"])
    if "write" in user:
        p.role_user_write = tuple(user["write"])
    p.pii_guard = bool(data.get("pii_guard", p.pii_guard))
    p.git_commit = bool(data.get("git_commit", p.git_commit))
    p.max_note_bytes = int(data.get("max_note_bytes", p.max_note_bytes))
    for v in [p.default_visibility] + [v for _, v in p.visibility_rules]:
        if v not in VISIBILITY_ORDER:
            raise ValueError(f"policy.toml: unknown visibility {v!r}")
    return p
