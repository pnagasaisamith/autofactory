"""Runtime configuration. Everything comes from FACTORY_* environment variables; no secrets are stored here."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    home: Path
    host: str = "127.0.0.1"
    port: int = 8765
    workers: int = 2
    lease_seconds: float = 10.0
    poll_interval: float = 0.5
    max_running_jobs: int = 4
    backoff_base: float = 2.0
    backoff_cap: float = 60.0
    llm_provider: str = "heuristic"
    anthropic_model: str = ""
    monthly_budget_usd: float = 0.0
    project_budget_usd: float = 1.0
    price_in_per_mtok: float = 0.0
    price_out_per_mtok: float = 0.0
    # Simulated slow work, only for restart/timeout demos. Always logged when non-zero.
    demo_stage_delay: float = 0.0
    # Demo switch: make the generator emit a known bug so the test/repair loop can be seen working. Always recorded.
    demo_inject_fault: str = ""
    max_repairs: int = 2
    # ---- release / publishing (Phases 3 and 5). Tokens come only from the environment. ----
    github_owner: str = ""
    github_api_url: str = "https://api.github.com"
    github_git_base: str = "https://github.com"
    release_remote_dir: str = ""  # local bare-remote directory used instead of GitHub (dev/test mirror)
    auto_approve_first_public_release: bool = False
    owner_contact: str = ""  # shown in READMEs and CTAs; the factory never invents one
    license_confirmed: bool = False  # the owner has confirmed the default licence is acceptable
    instagram_user_id: str = ""
    instagram_graph_url: str = "https://graph.facebook.com/v21.0"
    instagram_poll_interval: float = 60.0  # Meta advises polling container status about once a minute
    public_media_base_url: str = ""  # where rendered videos are reachable by Instagram; none by default
    tts_provider: str = "sapi"  # sapi (offline Windows voice) | edge (online, free) | owner_voice (not configured)
    github_token: str = field(default="", repr=False)
    instagram_token: str = field(default="", repr=False)
    anthropic_api_key: str = field(default="", repr=False)

    @property
    def db_path(self) -> Path:
        return self.home / "factory.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.home / "artifacts"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def token_path(self) -> Path:
        return self.home / "admin_token"

    def ensure_dirs(self) -> None:
        for d in (self.home, self.artifacts_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    def admin_token(self) -> str:
        """Per-install API token, created on first use and kept in the data dir (never in the repo)."""
        self.ensure_dirs()
        if not self.token_path.exists():
            self.token_path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        return self.token_path.read_text(encoding="utf-8").strip()

    @classmethod
    def from_env(cls, **overrides) -> Settings:
        env = os.environ
        values = dict(
            home=Path(env.get("FACTORY_HOME", "data")).resolve(),
            host="127.0.0.1",
            port=_i("FACTORY_PORT", 8765),
            workers=_i("FACTORY_WORKERS", 2),
            lease_seconds=_f("FACTORY_LEASE_SECONDS", 10.0),
            poll_interval=_f("FACTORY_POLL_INTERVAL", 0.5),
            max_running_jobs=_i("FACTORY_MAX_RUNNING_JOBS", 4),
            backoff_base=_f("FACTORY_BACKOFF_BASE", 2.0),
            backoff_cap=_f("FACTORY_BACKOFF_CAP", 60.0),
            llm_provider=env.get("FACTORY_LLM_PROVIDER", "heuristic").lower(),
            anthropic_model=env.get("FACTORY_ANTHROPIC_MODEL", ""),
            monthly_budget_usd=_f("FACTORY_MONTHLY_BUDGET_USD", 0.0),
            project_budget_usd=_f("FACTORY_PROJECT_BUDGET_USD", 1.0),
            price_in_per_mtok=_f("FACTORY_PRICE_IN_PER_MTOK", 0.0),
            price_out_per_mtok=_f("FACTORY_PRICE_OUT_PER_MTOK", 0.0),
            demo_stage_delay=_f("FACTORY_DEMO_STAGE_DELAY", 0.0),
            demo_inject_fault=env.get("FACTORY_DEMO_INJECT_FAULT", ""),
            max_repairs=_i("FACTORY_MAX_REPAIRS", 2),
            github_owner=env.get("FACTORY_GITHUB_OWNER", ""),
            github_api_url=env.get("FACTORY_GITHUB_API_URL", "https://api.github.com"),
            github_git_base=env.get("FACTORY_GITHUB_GIT_BASE", "https://github.com"),
            release_remote_dir=env.get("FACTORY_RELEASE_REMOTE_DIR", ""),
            auto_approve_first_public_release=env.get("FACTORY_AUTO_APPROVE_FIRST_PUBLIC_RELEASE", "0") == "1",
            owner_contact=env.get("FACTORY_OWNER_CONTACT", ""),
            license_confirmed=env.get("FACTORY_LICENSE_CONFIRMED", "0") == "1",
            instagram_user_id=env.get("FACTORY_IG_USER_ID", ""),
            instagram_graph_url=env.get("FACTORY_IG_GRAPH_URL", "https://graph.facebook.com/v21.0"),
            public_media_base_url=env.get("FACTORY_PUBLIC_MEDIA_BASE_URL", ""),
            instagram_poll_interval=_f("FACTORY_IG_POLL_INTERVAL", 60.0),
            tts_provider=env.get("FACTORY_TTS", "sapi"),
            github_token=env.get("FACTORY_GITHUB_TOKEN", ""),
            instagram_token=env.get("FACTORY_IG_TOKEN", ""),
            anthropic_api_key=env.get("FACTORY_ANTHROPIC_API_KEY", ""),
        )
        values.update(overrides)
        return cls(**values)
