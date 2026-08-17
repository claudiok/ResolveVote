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
        unique_id: str = "item-1",
        rating: object = MISSING,
        comments: object = MISSING,
        set_result: object = True,
        apply_write: bool = True,
        write_transform: Callable[[str], object] | None = None,
        set_exception: Exception | None = None,
        apply_before_set_exception: bool = False,
        apply_on_rejection: bool = False,
        read_error_after_set: bool = False,
        metadata_exception: Exception | None = None,
        metadata_failures: int = 0,
        read_failures_after_set: int = 0,
    ) -> None:
        self.name = name
        self.media_id = media_id
        self.unique_id = unique_id
        self.available = True
        self.metadata: dict[str, object] = {}
        if rating is not MISSING:
            self.metadata["Rating"] = rating
        if comments is not MISSING:
            self.metadata["Comments"] = comments
        self.set_result = set_result
        self.apply_write = apply_write
        self.write_transform = write_transform
        self.set_exception = set_exception
        self.apply_before_set_exception = apply_before_set_exception
        self.apply_on_rejection = apply_on_rejection
        self.read_error_after_set = read_error_after_set
        self.metadata_exception = metadata_exception
        self.metadata_failures = metadata_failures
        self.read_failures_after_set = read_failures_after_set
        self.set_calls: list[tuple[str, str]] = []
        self.batch_set_calls: list[dict[str, str]] = []

    def GetName(self) -> str:
        self._require_available()
        return self.name

    def GetMediaId(self) -> str:
        self._require_available()
        return self.media_id

    def GetUniqueId(self) -> str:
        self._require_available()
        return self.unique_id

    def GetMetadata(self, key: str | None = None) -> object:
        self._require_available()
        if self.metadata_exception is not None:
            raise self.metadata_exception
        if self.metadata_failures:
            self.metadata_failures -= 1
            raise RuntimeError("transient Media Pool item metadata failure")
        if self.read_error_after_set and self.set_calls:
            raise RuntimeError("stale Media Pool item read-back")
        if self.set_calls and self.read_failures_after_set:
            self.read_failures_after_set -= 1
            raise RuntimeError("transient Media Pool item read-back failure")
        if key is None:
            return dict(self.metadata)
        return self.metadata.get(key, "")

    def SetMetadata(
        self,
        key: str | dict[str, str],
        value: str | None = None,
    ) -> object:
        self._require_available()
        if isinstance(key, dict):
            payload = dict(key)
            self.batch_set_calls.append(payload)
            self.set_calls.extend(payload.items())
        else:
            assert value is not None
            payload = {key: value}
            self.set_calls.append((key, value))
        if self.set_exception is not None:
            if self.apply_before_set_exception:
                for metadata_key, metadata_value in payload.items():
                    stored = (
                        self.write_transform(metadata_value)
                        if self.write_transform
                        else metadata_value
                    )
                    self.metadata[metadata_key] = stored
            raise self.set_exception
        if self.apply_write and (self.set_result is True or self.apply_on_rejection):
            for metadata_key, metadata_value in payload.items():
                stored = (
                    self.write_transform(metadata_value)
                    if self.write_transform
                    else metadata_value
                )
                self.metadata[metadata_key] = stored
        return self.set_result

    def _require_available(self) -> None:
        if not self.available:
            raise RuntimeError("stale Media Pool item handle")


class FakeFolder:
    def __init__(
        self,
        clips: object = None,
        subfolders: object = None,
        *,
        unique_id: str = "folder-root",
    ) -> None:
        self.clips = [] if clips is None else clips
        self.subfolders = [] if subfolders is None else subfolders
        self.unique_id = unique_id

    def GetUniqueId(self) -> str:
        return self.unique_id

    def GetClipList(self) -> object:
        return self.clips

    def GetSubFolderList(self) -> object:
        return self.subfolders


class FakeMediaPool:
    def __init__(self, selected: object = None, root_folder: FakeFolder | None = None) -> None:
        self.selected = [] if selected is None else selected
        if root_folder is None:
            if isinstance(self.selected, dict):
                root_clips = list(self.selected.values())
            elif self.selected is False:
                root_clips = []
            else:
                root_clips = list(self.selected)
            root_folder = FakeFolder(root_clips)
        self.root_folder = root_folder
        self.selection_calls = 0

    def GetSelectedClips(self) -> object:
        self.selection_calls += 1
        return self.selected

    def GetRootFolder(self) -> FakeFolder:
        return self.root_folder


class FakeProject:
    def __init__(
        self,
        media_pool: FakeMediaPool | None = None,
        *,
        unique_id: str = "project-1",
    ) -> None:
        self.media_pool = media_pool or FakeMediaPool()
        self.unique_id = unique_id

    def GetMediaPool(self) -> FakeMediaPool:
        return self.media_pool

    def GetUniqueId(self) -> str:
        return self.unique_id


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
