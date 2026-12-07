"""Report Generator orchestrator. See docs/architecture.md §6.7."""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path

from verdict.core.models import EvidenceRef, TimelineEvent
from verdict.evidence.privacy import private_dir, private_file
from verdict.reporting.base import report_renderer_registry
from verdict.scenario_engine.runner import ScenarioResult

DEFAULT_FORMATS = ("json", "markdown", "html")
_SEEN_EXTENSIONS: dict[str, str] = {"json": "json", "markdown": "md", "html": "html"}


def _remove_entry(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        with suppress(OSError):
            path.chmod(0o700)
        for root, dirs, _ in os.walk(path, followlinks=False):
            for d in dirs:
                if not (sub := Path(root) / d).is_symlink():
                    with suppress(OSError):
                        sub.chmod(0o700)
        shutil.rmtree(path, ignore_errors=True)


class ReportGenerator:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir

    def _resolve_source(self, path: Path) -> Path | None:
        if not path.is_absolute():
            lexical_assets = Path(os.path.normpath(self.output_dir / "assets"))
            lexical_candidate = Path(os.path.normpath(self.output_dir / path))
            if (
                lexical_candidate != lexical_assets
                and lexical_candidate.is_relative_to(lexical_assets)
            ):
                candidate_in_output = self.output_dir / path
                if candidate_in_output.is_file():
                    return candidate_in_output.resolve()
        if path.is_file():
            return path.resolve()
        return None

    def _plan_bundle(
        self, result: ScenarioResult
    ) -> tuple[ScenarioResult, list[tuple[Path, Path]]]:
        resolved_sources = [
            self._resolve_source(ref.path)
            for event in result.timeline.events
            for ref in (
                *event.evidence_refs,
                *(r for ar in event.assertion_results for r in ar.evidence_refs),
            )
        ]

        assets_dir = self.output_dir / "assets"
        was_symlink_dir = assets_dir.is_symlink()
        local_assets_dir = (
            self.output_dir.resolve() / "assets" if self.output_dir.exists() else None
        )

        assigned: dict[Path, Path] = {}
        copy_plan: list[tuple[Path, Path]] = []
        reserved_names: set[str] = set()

        if not was_symlink_dir and local_assets_dir is not None:
            for resolved_src in resolved_sources:
                if resolved_src is not None and resolved_src.is_relative_to(local_assets_dir):
                    rel_inside = resolved_src.relative_to(local_assets_dir)
                    if resolved_src not in assigned:
                        assigned[resolved_src] = Path("assets") / rel_inside
                        copy_plan.append((resolved_src, rel_inside))
                        reserved_names.add(rel_inside.parts[0])

        next_index = 0
        resolved_iter = iter(resolved_sources)

        def plan_ref(ref: EvidenceRef) -> EvidenceRef:
            nonlocal next_index
            resolved_src = next(resolved_iter)
            if resolved_src is None:
                return ref
            if resolved_src in assigned:
                return ref.model_copy(update={"path": assigned[resolved_src]})
            candidate = f"{next_index}-{ref.path.name}"
            next_index += 1
            while candidate in reserved_names:
                candidate = f"{next_index}-{ref.path.name}"
                next_index += 1
            reserved_names.add(candidate)
            dest_rel, rel_path = Path(candidate), Path("assets") / candidate
            assigned[resolved_src] = rel_path
            copy_plan.append((resolved_src, dest_rel))
            return ref.model_copy(update={"path": rel_path})

        events: list[TimelineEvent] = [
            e.model_copy(
                update={
                    "evidence_refs": [plan_ref(r) for r in e.evidence_refs],
                    "assertion_results": [
                        ar.model_copy(update={"evidence_refs": [plan_ref(r) for r in ar.evidence_refs]})
                        for ar in e.assertion_results
                    ],
                }
            )
            for e in result.timeline.events
        ]
        return result.model_copy(update={"timeline": result.timeline.model_copy(update={"events": events})}), copy_plan

    def generate(
        self, result: ScenarioResult, formats: tuple[str, ...] = DEFAULT_FORMATS
    ) -> dict[str, Path]:
        if not formats:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            return {}
        renderers = [(name, report_renderer_registry.get(name)) for name in formats]
        for name, renderer in renderers:
            _SEEN_EXTENSIONS[name] = renderer.extension
        portable_result, copy_plan = self._plan_bundle(result)
        rendered = [
            (name, renderer.extension, renderer.render(portable_result))
            for name, renderer in renderers
        ]

        self.output_dir.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(tempfile.mkdtemp(prefix=".verdict-stage-", dir=self.output_dir))
        try:
            staged_assets = staging_dir / "assets"
            for resolved_src, dest_rel in copy_plan:
                target = staged_assets / dest_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(resolved_src, target)
                private_file(target)
            if staged_assets.exists():
                for root, dirs, _ in os.walk(staged_assets):
                    for directory in dirs:
                        private_dir(Path(root) / directory)
                private_dir(staged_assets)
            for idx, (_name, extension, content) in enumerate(rendered):
                (staging_dir / f"{idx}-report.{extension}").write_text(content)

            backups: list[tuple[Path | None, Path]] = []
            assets_dir = self.output_dir / "assets"

            def stash(live: Path, slot: str) -> None:
                if live.is_symlink() or live.exists():
                    if not live.is_symlink() and live.is_dir():
                        with suppress(OSError):
                            live.chmod(0o700)
                    bak = staging_dir / slot
                    live.replace(bak)
                    backups.append((bak, live))
                else:
                    backups.append((None, live))

            try:
                stash(assets_dir, "old-assets")
                if copy_plan:
                    staged_assets.replace(assets_dir)
                paths: dict[str, Path] = {}
                for idx, (name, extension, _content) in enumerate(rendered):
                    dest_report = self.output_dir / f"report.{extension}"
                    stash(dest_report, f"old-report-{idx}")
                    (staging_dir / f"{idx}-report.{extension}").replace(dest_report)
                    paths[name] = dest_report
            except BaseException:
                for bak, live in reversed(backups):
                    _remove_entry(live)
                    if bak is not None and (bak.is_symlink() or bak.exists()):
                        bak.replace(live)
                raise

            factories = report_renderer_registry._factories
            known_exts = (
                {"json", "md", "html"}
                | {e for k, e in _SEEN_EXTENSIONS.items() if k in factories}
                | {e for f in factories.values() if isinstance(e := getattr(f, "extension", None), str)}
            )
            for ext in known_exts - {ext for _n, ext, _c in rendered}:
                stale = self.output_dir / f"report.{ext}"
                if stale.is_symlink() or stale.is_file():
                    stale.unlink(missing_ok=True)
            return paths
        finally:
            _remove_entry(staging_dir)
