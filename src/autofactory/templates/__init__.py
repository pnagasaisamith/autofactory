"""Generation templates: versioned, tested starting points the factory renders into a workspace.

Adding a project type = adding a Template here (files + keyword match + a test-to-source map for repair).
There is no free-form (LLM-authored) code generation yet; an idea with no matching template is BLOCKED honestly.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Template:
    id: str
    version: str
    title: str
    root: Path  # contains files/ and optionally faults/<name>/
    required_any: tuple[str, ...]  # at least one must appear in the idea text for the template to apply
    keywords: tuple[str, ...] = ()  # extra words that raise the score
    test_to_source: dict[str, tuple[str, ...]] = field(default_factory=dict)  # test module -> implicated source files
    faults: tuple[str, ...] = ()
    design: dict = field(default_factory=dict)  # facts for the design agent

    def score(self, text: str) -> int:
        if not any(k in text for k in self.required_any):
            return 0
        return 1 + sum(1 for k in self.keywords if k in text)

    def _copy(self, src: Path, dest: Path, only: set[str] | None = None) -> list[str]:
        written = []
        for f in sorted(src.rglob("*")):
            if f.is_dir() or "__pycache__" in f.parts or f.suffix == ".pyc":
                continue
            rel = f.relative_to(src).as_posix()
            if only is not None and rel not in only:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, target)
            written.append(rel)
        return written

    def render(self, dest: Path, fault: str | None = None) -> list[str]:
        """Write the template into `dest` (optionally with a demo fault overlaid). Returns relative paths."""
        if fault is not None and fault not in self.faults:
            raise ValueError(f"unknown fault '{fault}' for template {self.id}")
        written = self._copy(self.root / "files", dest)
        if fault:
            written += self._copy(self.root / "faults" / fault, dest)
        return sorted(set(written))

    def clean_copy_of(self, rel_paths: list[str], dest: Path) -> list[str]:
        """Restore the given files from the clean template. Returns the paths whose content actually changed."""
        changed = []
        for rel in rel_paths:
            src = self.root / "files" / rel
            target = dest / rel
            if src.is_file() and (not target.exists() or target.read_bytes() != src.read_bytes()):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
                changed.append(rel)
        return changed


REGISTRY: dict[str, Template] = {}


def register(t: Template) -> Template:
    REGISTRY[t.id] = t
    return t


def find(text: str) -> Template | None:
    """Best-scoring template for the lower-cased idea text, or None."""
    scored = [(t.score(text), t.id) for t in REGISTRY.values()]
    scored = [s for s in scored if s[0] > 0]
    return REGISTRY[max(scored)[1]] if scored else None


from . import lead_enquiry  # noqa: E402,F401  (registers itself)
