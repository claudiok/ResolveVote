"""Strict fake Resolve objects used by connector and CLI tests."""

from __future__ import annotations

from typing import Any, Callable


MISSING = object()


class FakeClip:
    def __init__(
        self,
        *,
        name: str = "clip.mov",
        media_id: str = "media-1",
        rating: object = MISSING,
        set_result: object = True,
        apply_write: bool = True,
        write_transform: Callable[[str], object] | None = None,
    ) -> None:
        self.name = name
        self.media_id = media_id
        self.metadata: dict[str, object] = {}
        if rating is not MISSING:
            self.metadata["Rating"] = rating
        self.set_result = set_result
        self.apply_write = apply_write
        self.write_transform = write_transform
        self.set_calls: list[tuple[str, str]] = []

    def GetName(self) -> str:
        return self.name

    def GetMediaId(self) -> str:
        return self.media_id

    def GetMetadata(self, key: str | None = None) -> object:
        if key is None:
            return dict(self.metadata)
        return self.metadata.get(key, "")

    def SetMetadata(self, key: str, value: str) -> object:
        self.set_calls.append((key, value))
        if self.set_result is True and self.apply_write:
            stored = self.write_transform(value) if self.write_transform else value
            self.metadata[key] = stored
        return self.set_result


class FakeMediaPool:
    def __init__(self, selected: object = None) -> None:
        self.selected = [] if selected is None else selected
        self.selection_calls = 0

    def GetSelectedClips(self) -> object:
        self.selection_calls += 1
        return self.selected


class FakeProject:
    def __init__(self, media_pool: FakeMediaPool | None = None) -> None:
        self.media_pool = media_pool or FakeMediaPool()

    def GetMediaPool(self) -> FakeMediaPool:
        return self.media_pool


class FakeProjectManager:
    def __init__(self, project: FakeProject | None) -> None:
        self.project = project
        self.save_calls = 0

    def GetCurrentProject(self) -> FakeProject | None:
        return self.project

    def SaveProject(self) -> bool:
        self.save_calls += 1
        raise AssertionError("The connector must never save the Resolve project")


class FakeResolve:
    def __init__(
        self,
        *,
        product: str = "DaVinci Resolve Studio",
        version: str = "21.0.4.5",
        page: str | None = "media",
        project: FakeProject | None | object = MISSING,
    ) -> None:
        if project is MISSING:
            project = FakeProject(FakeMediaPool([FakeClip()]))
        self.product = product
        self.version = version
        self.page = page
        self.project_manager = FakeProjectManager(project)  # type: ignore[arg-type]
        self.open_page_calls: list[str] = []

    def GetProductName(self) -> str:
        return self.product

    def GetVersionString(self) -> str:
        return self.version

    def GetCurrentPage(self) -> str | None:
        return self.page

    def GetProjectManager(self) -> FakeProjectManager:
        return self.project_manager

    def OpenPage(self, page: str) -> bool:
        self.open_page_calls.append(page)
        raise AssertionError("The connector must never change Resolve pages")


class FakeScriptModule:
    def __init__(self, resolve: FakeResolve | None, error: Exception | None = None) -> None:
        self.resolve = resolve
        self.error = error
        self.calls: list[str] = []

    def scriptapp(self, name: str) -> FakeResolve | None:
        self.calls.append(name)
        if self.error is not None:
            raise self.error
        return self.resolve


def graph(
    *,
    clips: object = MISSING,
    page: str | None = "media",
    project_open: bool = True,
    product: str = "DaVinci Resolve Studio",
    version: str = "21.0.4.5",
) -> tuple[FakeResolve, FakeProjectManager, FakeMediaPool]:
    if clips is MISSING:
        clips = [FakeClip()]
    pool = FakeMediaPool(clips)
    project = FakeProject(pool) if project_open else None
    resolve = FakeResolve(
        product=product,
        version=version,
        page=page,
        project=project,
    )
    return resolve, resolve.project_manager, pool

