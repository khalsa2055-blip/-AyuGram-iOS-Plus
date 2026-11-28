#!/usr/bin/env python3
"""Verify the production Before capture path without changing delete or Manual Save."""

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


# The snapshot must be taken from the pre-edit Message before Telegram replaces it.
edit_start = state.find("case let .EditMessage(id, message):")
edit_end = state.find("transaction.updateMessage(id, update:", edit_start)
require(edit_start >= 0 and edit_end > edit_start, "pre-edit update handler boundaries")
edit_block = state[edit_start:edit_end]

for marker in (
    'pathExtension: "jpg"',
    "FileManager.default.fileExists(atPath: path)",
    "beforeFilePathExtension",
    'case "video/mp4":',
    'return "mp4"',
    'case "video/quicktime":',
    'return "mov"',
    "AyuGramCaptureService.captureEdited(",
    "message: previousMessage",
    "editDate: max(",
):
    require(marker in edit_block, f"pre-edit image/video capture marker {marker!r}")
require(edit_block.count("resources.append(AyuMediaResourceInfo(") == 2,
        "exactly one selected image and one selected video resource path")

# Confirm the archive uses the same MIME-to-extension mapping as Before.
extension_start = archive.find("private static func pathExtension(for mimeType: String?)")
require(extension_start >= 0, "media archive extension helper")
extension_helper = archive[extension_start:]
for marker in (
    'case "image/jpeg":\n            return "jpg"',
    'case "video/mp4":\n            return "mp4"',
    'case "video/quicktime":\n            return "mov"',
):
    require(marker in extension_helper, f"archive extension mapping {marker!r}")

# Edited snapshots must be persisted with a unique media directory and be retrievable
# newest-first. The UI deliberately skips rows whose archived file is absent.
edited_capture_start = capture.find("public static func captureEdited(")
require(edited_capture_start >= 0, "captureEdited implementation")
edited_capture = capture[edited_capture_start:]
for marker in (
    'revisionKey: "edit-\\(editDate)-\\(UUID().uuidString)"',
    "AyuGramPostboxHistoryStore.appendEdited(transaction: transaction, messages: [snapshot])",
):
    require(marker in capture, f"edited snapshot persistence marker {marker!r}")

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

# Both message-menu and media-gallery Before actions must select an existing archive.
require(menu.count('ContextMenuActionItem(text: "Before"') == 2,
        "exactly two guarded Before entry points")
for marker in (
    "savedRevisions.first(where: { revision in",
    "values.first(where: { revision in",
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramOriginalMediaPreviewController(url: URL(fileURLWithPath: path))",
    "limit: 500",
):
    require(marker in menu, f"Before UI selection marker {marker!r}")
require(menu.count("limit: 500") >= 2, "both Before entry points inspect sufficient revision history")

# Regression guards: this script must not wire Before into deletion or Manual Save.
require("beforeFilePathExtension" not in delete, "Before-only video selector leaked into DeleteMessages")
require("_internal_captureDeletedMessages(" in delete, "deleted-message capture route remains")
require("public static func captureDeleted" in capture, "deleted-message capture service remains")
require('AyuGramMediaArchive.saveToSaved(message: savedSnapshot, folderName: "king")' in capture,
        "Manual Save remains routed to saved/king")

print("PASS: Before captures the pre-edit image/video using the archive's exact MediaBox extensions.")
print("PASS: edited revisions are stored independently and selected newest-first only when the file exists.")
print("PASS: both Before entry points resolve the same persisted pre-edit media.")
print("PASS: deleted-message capture and Manual Save saved/king routes remain intact.")
