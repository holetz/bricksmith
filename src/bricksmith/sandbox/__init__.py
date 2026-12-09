"""Developer sandbox: owner tags on writes to the sandbox target, and a sweep of expired objects there."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.sandbox.config import SandboxConfig, load_sandbox
    from bricksmith.sandbox.tag import SandboxTag, sandbox_tag

__all__ = ["SandboxConfig", "SandboxTag", "load_sandbox", "sandbox_tag"]

__getattr__, __dir__ = lazy_exports(
    __name__, {"SandboxConfig": ".config", "SandboxTag": ".tag", "load_sandbox": ".config", "sandbox_tag": ".tag"}
)
