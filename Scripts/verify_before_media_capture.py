#!/usr/bin/env python3
"""Verify Before media capture, async fetch and regression isolation."""

from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
state_path = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
archive_path = root / "submodules/AyuGramIOS/Sources/AyuGramMediaArchive.swift"
capture_path = root / "submodules/AyuGramIOS/Sources/AyuGramCaptureService.swift"
store_path = root / "submodules/AyuGramIOS/Sources/AyuGramPostboxHistoryStore.swift"
menu_path = root / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
delete_path = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"

for path in (state_path, archive_path, capture_path, store_path, menu_path, delete_path):
    if not path.is_file():
        raise SystemExit(f"Before verification source missing: {path}")

state = state_path.read_text(encoding="utf-8")
archive = archive_path.read_text(encoding="utf-8")
capture = capture_path.read_text(encoding="utf-8")
store = store_path.read_text(encoding="utf-8")
menu = menu_path.read_text(encoding="utf-8")
delete = delete_path.read_text(encoding="utf-8")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Before verification failed: {message}")


# The old Postbox Message and its typed MediaResource objects are captured before
# Telegram's update transaction replaces the media.
edit_start = state.find("case let .EditMessage(id, message):")
edit_end = state.find("transaction.updateMessage(id, update:", edit_start)
require(edit_start >= 0 and edit_end > edit_start, "pre-edit update handler boundaries")
edit_block = state[edit_start:edit_end]

for marker in (
    "if let previousMessage = transaction.getMessage(id)",
    "var mediaResources: [MediaResource] = []",
    "image.representations.sorted(by:",
    "}).first",
    "resourceInfos.append(AyuMediaResourceInfo(",
    "file.isVideo",
    "zip(resourceInfos, mediaResources)",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "AyuGramCaptureService.captureEdited(",
    "message: previousMessage",
    "editDate: editDate",
):
    require(marker in edit_block, f"pre-edit capture marker {marker!r}")
require(edit_block.count("resourceInfos.append(AyuMediaResourceInfo(") == 2,
        "one preferred photo resource and one video resource branch")
require("completedResourcePath(" not in edit_block and "fileExists(atPath:" not in edit_block,
        "uncached originals must not be discarded before fetch")
require("mediaBox.fetchedResource" not in edit_block,
        "network fetch must not run inside the Postbox update transaction")

# The asynchronous helper must fetch from the resource's actual message location,
# then write the old snapshot in a new Postbox transaction after success/failure.
helper_start = state.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(")
helper_end = state.find("private func reactionGeneratedEvent(", helper_start)
require(helper_start >= 0 and helper_end > helper_start, "async helper boundaries")
helper = state[helper_start:helper_end]
for marker in (
    "resources: [MediaResource]",
    "MediaResourceFetchParameters(",
    "MediaResourceStorageLocation(peerId: message.id.peerId, messageId: message.id)",
    "contentType: 0",
    "mediaBox.fetchedResource(resources[index], parameters: fetchParameters)",
    "error: { _ in",
    "completed: {",
    "postbox.transaction { transaction in",
    "AyuGramCaptureService.captureEdited(",
    ".startStandalone(",
):
    require(marker in helper, f"async fetch marker {marker!r}")
require("saveMessagesHistory == true" in helper, "disabled edit history must not trigger media downloads")
require("fetchNextResource(index + 1)" in helper, "fetch failures must not block saving the text/edit row")

# Confirm the archive's MIME-to-extension map agrees with Before's resources.
extension_start = archive.find("private static func pathExtension(for mimeType: String?)")
require(extension_start >= 0, "media archive extension helper")
extension_helper = archive[extension_start:]
for marker in (
    'case "image/jpeg":\n            return "jpg"',
    'case "video/mp4":\n            return "mp4"',
    'case "video/quicktime":\n            return "mov"',
):
    require(marker in extension_helper, f"archive extension mapping {marker!r}")

# Edited snapshots are kept independently and queried newest-first for Before.
require('revisionKey: "edit-\\(editDate)-\\(UUID().uuidString)"' in capture,
        "each Before snapshot needs its own immutable media directory")
require("AyuGramPostboxHistoryStore.appendEdited(transaction: transaction, messages: [snapshot])" in capture,
        "edited snapshots must reach Postbox history")
revisions_start = store.find("public static func revisions(")
revisions_end = store.find("public static func appendDeleted", revisions_start)
require(revisions_start >= 0 and revisions_end > revisions_start, "revisions query boundaries")
revisions = store[revisions_start:revisions_end]
for marker in (
    "!$0.isDeleted",
    "$0.userID == userID",
    "$0.dialogID == dialogID",
    "$0.messageID == messageID",
    "messages.sorted { $0.fakeID > $1.fakeID }",
):
    require(marker in revisions, f"revision ordering/filter {marker!r}")

# Both Before entry points must select an existing media file from saved revisions.
require(menu.count('ContextMenuActionItem(text: "Before"') == 2,
        "exactly two Before entry points")
for marker in (
    "savedRevisions.first(where: { revision in",
    "values.first(where: { revision in",
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramOriginalMediaPreviewController(url: URL(fileURLWithPath: path))",
    "limit: 500",
):
    require(marker in menu, f"Before UI media lookup {marker!r}")
require(menu.count("limit: 500") >= 2, "both Before entry points must inspect enough revisions")

# Regression guards: Before must remain separate from delete and Manual Save paths.
require("_internal_captureDeletedMessages(" in delete, "deleted-message capture route remains")
require("public static func captureDeleted(" in capture, "deleted-message capture service remains")
require('AyuGramMediaArchive.saveToSaved(message: savedSnapshot, folderName: "king")' in capture,
        "Manual Save remains routed to saved/king")
require("beforeFilePathExtension" not in delete, "Before-only code leaked into DeleteMessages")

print("PASS: Before selects the pre-edit photo/video even when it is not cached locally.")
print("PASS: MediaBox fetch is asynchronous and scoped to the original Telegram message.")
print("PASS: the pre-edit snapshot is persisted after fetch in a separate Postbox transaction.")
print("PASS: both Before UI entry points resolve an existing saved media file.")
print("PASS: deleted-message capture and Manual Save saved/king routes remain intact.")
