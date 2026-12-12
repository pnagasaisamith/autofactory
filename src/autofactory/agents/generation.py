"""Automation generation: render the chosen template into the project workspace and hash every file."""

from __future__ import annotations

import hashlib
import shutil

from .. import templates
from ..models import GeneratedBy, GeneratedFile, GenerationManifest
from . import AgentContext, HandlerResult, PermanentError, Usage

GEN = GeneratedBy(method="template", provider="template", model=None)


def package_dir(ctx: AgentContext):
    return ctx.workspace / "package"


def hash_tree(root) -> list[GeneratedFile]:
    out = []
    for f in sorted(root.rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts and not f.name.startswith(".stdout") and ".sandbox_tmp" not in f.parts:
            data = f.read_bytes()
            out.append(GeneratedFile(path=f.relative_to(root).as_posix(), sha256=hashlib.sha256(data).hexdigest(), bytes=len(data)))
    return out


def run_generation(ctx: AgentContext) -> HandlerResult:
    design = ctx.prior["design"]
    tpl = templates.REGISTRY.get(design["template_id"])
    if tpl is None:
        raise PermanentError(f"template '{design['template_id']}' is not registered")
    fault = ctx.settings.demo_inject_fault or None
    dest = package_dir(ctx)
    if dest.exists():
        shutil.rmtree(dest)  # regeneration is idempotent: always start from an empty package directory
    dest.mkdir(parents=True)
    tpl.render(dest, fault)
    manifest = GenerationManifest(
        generated_by=GEN,
        template_id=tpl.id,
        template_version=tpl.version,
        workspace=str(dest),
        files=hash_tree(dest),
        fault_injected=fault,
    )
    return HandlerResult(manifest, Usage(provider="heuristic", usd=0.0, estimated=False))
